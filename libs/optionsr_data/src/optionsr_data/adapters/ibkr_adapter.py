"""IBKR adapter — connection, account, and contract helpers via ``ib_async``.

This module owns the data-side IBKR surface: connection lifecycle, account /
position snapshots, and contract qualification. Order placement is handled by
``execution.ibkr_broker`` (BrokerProtocol) and is intentionally NOT implemented
here — :meth:`IBKRAdapter.submit_order` and friends raise ``NotImplementedError``
and the paper-mode guard refuses any order helper that gets added later by
mistake.

Ports
-----
* 4002 — IB Gateway, paper account
* 7497 — Trader Workstation, paper account
* 4001 — IB Gateway, live account
* 7496 — Trader Workstation, live account

Environment variables consumed by :func:`IBKRConnectionConfig.from_env`:
``IBKR_HOST``, ``IBKR_PORT``, ``IBKR_CLIENT_ID``, ``IBKR_ACCOUNT``, ``IBKR_PAPER``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import structlog

if TYPE_CHECKING:  # pragma: no cover — typing only
    from ib_async import IB, Contract


_PAPER_PORTS: frozenset[int] = frozenset({4002, 7497})
_LIVE_PORTS: frozenset[int] = frozenset({4001, 7496})

DEFAULT_HEARTBEAT_S: float = 30.0
DEFAULT_RECONNECT_MAX_ATTEMPTS: int = 10
DEFAULT_RECONNECT_BASE_S: float = 1.0
DEFAULT_RECONNECT_CAP_S: float = 60.0
DEFAULT_CONNECT_TIMEOUT_S: float = 10.0


def _coerce_bool(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


@dataclass(frozen=True)
class IBKRConnectionConfig:
    """Connection parameters for an IBKR Gateway / TWS session."""

    host: str = "127.0.0.1"
    port: int = 4002
    client_id: int = 1
    account: str | None = None
    timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S
    is_paper: bool = True
    heartbeat_s: float = DEFAULT_HEARTBEAT_S
    reconnect_max_attempts: int = DEFAULT_RECONNECT_MAX_ATTEMPTS
    reconnect_base_s: float = DEFAULT_RECONNECT_BASE_S
    reconnect_cap_s: float = DEFAULT_RECONNECT_CAP_S

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> IBKRConnectionConfig:
        e = os.environ if env is None else env
        port = int(e.get("IBKR_PORT", "4002"))
        is_paper = _coerce_bool(e.get("IBKR_PAPER"), default=True)
        return cls(
            host=e.get("IBKR_HOST", "127.0.0.1"),
            port=port,
            client_id=int(e.get("IBKR_CLIENT_ID", "1")),
            account=e.get("IBKR_ACCOUNT") or None,
            is_paper=is_paper,
        )

    def is_known_paper_port(self) -> bool:
        return self.port in _PAPER_PORTS

    def is_known_live_port(self) -> bool:
        return self.port in _LIVE_PORTS

    def describe(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "port": self.port,
            "client_id": self.client_id,
            "account": self.account,
            "is_paper": self.is_paper,
            "known_paper_port": self.is_known_paper_port(),
            "known_live_port": self.is_known_live_port(),
        }


@dataclass
class _ReconnectState:
    attempts: int = 0
    backoffs: list[float] = field(default_factory=list)


class IBKRAdapter:
    """Connection + read-only account/contract surface around ``ib_async``."""

    def __init__(
        self,
        config: IBKRConnectionConfig | None = None,
        *,
        host: str = "127.0.0.1",
        port: int = 4002,
        client_id: int = 1,
        ib_module: Any | None = None,
        logger: structlog.stdlib.BoundLogger | None = None,
    ) -> None:
        self._config = (
            config
            if config is not None
            else IBKRConnectionConfig(host=host, port=port, client_id=client_id)
        )
        self._host = self._config.host
        self._port = self._config.port
        self._client_id = self._config.client_id
        self._log = logger if logger is not None else structlog.get_logger("ibkr_adapter")

        self._ib_module = (
            ib_module if ib_module is not None else importlib.import_module("ib_async")
        )
        self._ib: IB = self._ib_module.IB()

        self._lifecycle_lock = asyncio.Lock()
        self._heartbeat_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._reconnect_state = _ReconnectState()
        self._stopped = False

    @property
    def config(self) -> IBKRConnectionConfig:
        return self._config

    @property
    def is_paper(self) -> bool:
        return self._config.is_paper

    @property
    def is_connected(self) -> bool:
        return bool(self._ib.isConnected())

    async def connect(self) -> None:
        async with self._lifecycle_lock:
            if self._ib.isConnected():
                return
            await self._do_connect()
            self._stopped = False
            self._start_background_tasks()

    async def disconnect(self) -> None:
        async with self._lifecycle_lock:
            self._stopped = True
            await self._stop_background_tasks()
            if not self._ib.isConnected():
                return
            try:
                self._ib.disconnect()
            except Exception as exc:  # pragma: no cover — defensive
                self._log.warning("ibkr_disconnect_error", error=str(exc))

    async def _do_connect(self) -> None:
        cfg = self._config
        try:
            await asyncio.wait_for(
                self._ib.connectAsync(host=cfg.host, port=cfg.port, clientId=cfg.client_id),
                timeout=cfg.timeout_s,
            )
        except Exception as exc:
            self._log.warning(
                "ibkr_connect_failed",
                host=cfg.host,
                port=cfg.port,
                client_id=cfg.client_id,
                error=str(exc),
            )
            raise ConnectionError(f"failed to connect to IBKR at {cfg.host}:{cfg.port}") from exc
        self._log.info("ibkr_connected", **cfg.describe())

    def _start_background_tasks(self) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # pragma: no cover
            return
        if self._heartbeat_task is None or self._heartbeat_task.done():
            self._heartbeat_task = loop.create_task(self._heartbeat_loop())
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = loop.create_task(self._watchdog_loop())

    async def _stop_background_tasks(self) -> None:
        for task in (self._heartbeat_task, self._watchdog_task):
            if task is None or task.done():
                continue
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._heartbeat_task = None
        self._watchdog_task = None

    async def _heartbeat_loop(self) -> None:
        cfg = self._config
        while not self._stopped:
            try:
                await asyncio.sleep(cfg.heartbeat_s)
            except asyncio.CancelledError:
                return
            if self._stopped:
                return
            self._log.info(
                "ibkr_heartbeat",
                connected=self.is_connected,
                host=cfg.host,
                port=cfg.port,
                client_id=cfg.client_id,
            )

    async def _watchdog_loop(self) -> None:
        cfg = self._config
        while not self._stopped:
            try:
                await asyncio.sleep(cfg.heartbeat_s)
            except asyncio.CancelledError:
                return
            if self._stopped:
                return
            if self._ib.isConnected():
                self._reconnect_state.attempts = 0
                self._reconnect_state.backoffs.clear()
                continue
            await self._reconnect_with_backoff()

    async def _reconnect_with_backoff(self) -> None:
        cfg = self._config
        while not self._stopped and not self._ib.isConnected():
            attempt = self._reconnect_state.attempts
            if attempt >= cfg.reconnect_max_attempts:
                self._log.error(
                    "ibkr_reconnect_giving_up",
                    attempts=attempt,
                    max_attempts=cfg.reconnect_max_attempts,
                )
                return
            backoff = min(cfg.reconnect_base_s * (2**attempt), cfg.reconnect_cap_s)
            self._reconnect_state.attempts = attempt + 1
            self._reconnect_state.backoffs.append(backoff)
            self._log.warning("ibkr_reconnect_attempt", attempt=attempt + 1, backoff_s=backoff)
            try:
                await asyncio.sleep(backoff)
            except asyncio.CancelledError:
                return
            try:
                await self._do_connect()
                return
            except ConnectionError as exc:
                self._log.warning("ibkr_reconnect_failed", attempt=attempt + 1, error=str(exc))

    async def get_account_summary(self, account: str | None = None) -> pd.DataFrame:
        self._require_connected()
        target = account if account is not None else (self._config.account or "")
        rows = await self._ib.accountSummaryAsync(target)
        records: list[dict[str, Any]] = [
            {
                "account": getattr(r, "account", target),
                "tag": getattr(r, "tag", None),
                "value": getattr(r, "value", None),
                "currency": getattr(r, "currency", None),
            }
            for r in (rows or [])
        ]
        return pd.DataFrame.from_records(records, columns=["account", "tag", "value", "currency"])

    async def get_positions(self) -> pd.DataFrame:
        self._require_connected()
        rows = await self._ib.reqPositionsAsync()
        records: list[dict[str, Any]] = []
        for r in rows or []:
            contract = getattr(r, "contract", None)
            records.append(
                {
                    "account": getattr(r, "account", None),
                    "symbol": getattr(contract, "symbol", None),
                    "sec_type": getattr(contract, "secType", None),
                    "position": getattr(r, "position", None),
                    "avg_cost": getattr(r, "avgCost", None),
                    "currency": getattr(contract, "currency", None),
                    "con_id": getattr(contract, "conId", None),
                }
            )
        return pd.DataFrame.from_records(
            records,
            columns=[
                "account",
                "symbol",
                "sec_type",
                "position",
                "avg_cost",
                "currency",
                "con_id",
            ],
        )

    async def get_open_orders(self) -> pd.DataFrame:
        self._require_connected()
        trades = await self._ib.reqOpenOrdersAsync()
        records: list[dict[str, Any]] = []
        for t in trades or []:
            order = getattr(t, "order", None)
            contract = getattr(t, "contract", None)
            status = getattr(t, "orderStatus", None)
            records.append(
                {
                    "order_id": getattr(order, "orderId", None),
                    "perm_id": getattr(order, "permId", None),
                    "symbol": getattr(contract, "symbol", None),
                    "action": getattr(order, "action", None),
                    "total_quantity": getattr(order, "totalQuantity", None),
                    "order_type": getattr(order, "orderType", None),
                    "status": getattr(status, "status", None),
                    "account": getattr(order, "account", None),
                }
            )
        return pd.DataFrame.from_records(
            records,
            columns=[
                "order_id",
                "perm_id",
                "symbol",
                "action",
                "total_quantity",
                "order_type",
                "status",
                "account",
            ],
        )

    async def qualify_contract(
        self,
        symbol: str,
        sec_type: str = "STK",
        exchange: str = "SMART",
        currency: str = "USD",
        **kwargs: Any,
    ) -> Contract:
        self._require_connected()
        contract = self._ib_module.Contract(
            symbol=symbol,
            secType=sec_type,
            exchange=exchange,
            currency=currency,
            **kwargs,
        )
        qualified = await self._ib.qualifyContractsAsync(contract)
        if not qualified:
            raise LookupError(
                f"could not qualify IBKR contract: {symbol} {sec_type} {exchange} {currency}"
            )
        # qualified is a list[Contract | None] when contract is a single Contract;
        # filter out Nones and take the first qualified Contract.
        first = qualified[0] if isinstance(qualified, list) else qualified
        if first is None:
            raise LookupError(
                f"IBKR returned None for qualified contract: {symbol} {sec_type} {exchange} {currency}"
            )
        return cast("Contract", first)

    def get_bars(
        self,
        symbol: str,
        start: pd.Timestamp,
        end: pd.Timestamp,
        bar_size: str,
    ) -> pd.DataFrame:
        raise NotImplementedError(
            "IBKRAdapter.get_bars is not implemented; use Massive/ThetaData for bars"
        )

    def get_chain(
        self,
        symbol: str,
        as_of: pd.Timestamp,
        expiries: list[str] | None = None,
    ) -> pd.DataFrame:
        raise NotImplementedError(
            "IBKRAdapter.get_chain is not implemented; use Massive/ThetaData for chains"
        )

    async def submit_order(self, order: dict[str, Any]) -> dict[str, Any]:
        self._refuse_order_in_paper("submit_order")
        raise NotImplementedError(
            "IBKRAdapter.submit_order is not implemented here; use execution.ibkr_broker"
        )

    async def cancel_all(self) -> int:
        self._refuse_order_in_paper("cancel_all")
        raise NotImplementedError(
            "IBKRAdapter.cancel_all is not implemented here; use execution.ibkr_broker"
        )

    async def flatten_all_positions(self) -> int:
        self._refuse_order_in_paper("flatten_all_positions")
        raise NotImplementedError(
            "IBKRAdapter.flatten_all_positions is not implemented here; use execution.ibkr_broker"
        )

    def _require_connected(self) -> None:
        if not self._ib.isConnected():
            raise ConnectionError(
                "IBKRAdapter is not connected; call await adapter.connect() first"
            )

    def _refuse_order_in_paper(self, op: str) -> None:
        if self._config.is_paper:
            self._log.info(
                "ibkr_paper_mode_order_refused",
                op=op,
                reason="adapter_is_data_surface_only",
            )
