# ruff: noqa: N803, N815
"""Tests for ``optionsr_data.adapters.ibkr_adapter``.

The unit tests inject a mock ``ib_async`` module so they run without an actual
Gateway / TWS process. The ``@pytest.mark.live`` integration tests skip unless
``IBKR_GATEWAY_HOST`` is set; they are intentionally minimal and only verify
the connection lifecycle against a real paper account.

The ``# ruff: noqa: N803, N815`` directive permits mixedCase identifiers in
fake IBKR API objects, mirroring the upstream ``ib_async`` schema.
"""

from __future__ import annotations

import asyncio
import os
import types
from dataclasses import dataclass
from typing import Any

import pandas as pd
import pytest
from optionsr_data.adapters import ibkr_setup
from optionsr_data.adapters.ibkr_adapter import (
    DEFAULT_CONNECT_TIMEOUT_S,
    DEFAULT_HEARTBEAT_S,
    DEFAULT_RECONNECT_BASE_S,
    DEFAULT_RECONNECT_CAP_S,
    DEFAULT_RECONNECT_MAX_ATTEMPTS,
    IBKRAdapter,
    IBKRConnectionConfig,
    _coerce_bool,
)


@dataclass
class _FakeAccountValue:
    account: str
    tag: str
    value: str
    currency: str = "USD"


@dataclass
class _FakeContract:
    symbol: str
    secType: str = "STK"
    exchange: str = "SMART"
    currency: str = "USD"
    conId: int = 0


@dataclass
class _FakePosition:
    account: str
    contract: _FakeContract
    position: float
    avgCost: float


@dataclass
class _FakeOrder:
    orderId: int
    permId: int
    action: str
    totalQuantity: float
    orderType: str
    account: str = ""


@dataclass
class _FakeOrderStatus:
    status: str


@dataclass
class _FakeTrade:
    order: _FakeOrder
    contract: _FakeContract
    orderStatus: _FakeOrderStatus


class _FakeIB:
    def __init__(self) -> None:
        self._connected = False
        self.connect_calls: list[dict[str, Any]] = []
        self.disconnect_calls = 0
        self.qualify_calls: list[Any] = []
        self.account_summary_rows: list[_FakeAccountValue] = []
        self.position_rows: list[_FakePosition] = []
        self.open_order_rows: list[_FakeTrade] = []
        self.connect_should_fail: bool = False
        self.connect_fail_count: int = 0
        self._connect_attempts: int = 0

    def isConnected(self) -> bool:
        return self._connected

    async def connectAsync(self, host: str, port: int, clientId: int) -> None:
        self._connect_attempts += 1
        self.connect_calls.append({"host": host, "port": port, "clientId": clientId})
        if self.connect_should_fail or self._connect_attempts <= self.connect_fail_count:
            raise OSError("simulated connect failure")
        self._connected = True

    def disconnect(self) -> None:
        self.disconnect_calls += 1
        self._connected = False

    async def accountSummaryAsync(self, account: str) -> list[_FakeAccountValue]:
        return list(self.account_summary_rows)

    async def reqPositionsAsync(self) -> list[_FakePosition]:
        return list(self.position_rows)

    async def reqOpenOrdersAsync(self) -> list[_FakeTrade]:
        return list(self.open_order_rows)

    async def qualifyContractsAsync(self, *contracts: Any) -> list[_FakeContract]:
        self.qualify_calls.extend(contracts)
        out: list[_FakeContract] = []
        for c in contracts:
            qualified = _FakeContract(
                symbol=c.symbol,
                secType=c.secType,
                exchange=c.exchange,
                currency=c.currency,
                conId=42,
            )
            out.append(qualified)
        return out


def _make_module(ib: _FakeIB) -> types.SimpleNamespace:
    return types.SimpleNamespace(IB=lambda: ib, Contract=_FakeContract)


def _make_adapter(
    *,
    ib: _FakeIB | None = None,
    config: IBKRConnectionConfig | None = None,
) -> tuple[IBKRAdapter, _FakeIB]:
    fake = ib if ib is not None else _FakeIB()
    module = _make_module(fake)
    cfg = (
        config
        if config is not None
        else IBKRConnectionConfig(
            host="127.0.0.1",
            port=4002,
            client_id=1,
            heartbeat_s=0.05,
            reconnect_base_s=0.001,
            reconnect_cap_s=0.01,
            reconnect_max_attempts=5,
            timeout_s=1.0,
        )
    )
    adapter = IBKRAdapter(cfg, ib_module=module)
    return adapter, fake


# Config tests
def test_config_defaults() -> None:
    cfg = IBKRConnectionConfig()
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 4002
    assert cfg.client_id == 1
    assert cfg.is_paper is True
    assert cfg.timeout_s == DEFAULT_CONNECT_TIMEOUT_S
    assert cfg.heartbeat_s == DEFAULT_HEARTBEAT_S
    assert cfg.reconnect_max_attempts == DEFAULT_RECONNECT_MAX_ATTEMPTS
    assert cfg.reconnect_base_s == DEFAULT_RECONNECT_BASE_S
    assert cfg.reconnect_cap_s == DEFAULT_RECONNECT_CAP_S


def test_config_known_paper_ports() -> None:
    assert IBKRConnectionConfig(port=4002).is_known_paper_port()
    assert IBKRConnectionConfig(port=7497).is_known_paper_port()
    assert not IBKRConnectionConfig(port=4001).is_known_paper_port()


def test_config_known_live_ports() -> None:
    assert IBKRConnectionConfig(port=4001).is_known_live_port()
    assert IBKRConnectionConfig(port=7496).is_known_live_port()
    assert not IBKRConnectionConfig(port=4002).is_known_live_port()


def test_config_describe_includes_port_metadata() -> None:
    cfg = IBKRConnectionConfig(port=7497, is_paper=True)
    described = cfg.describe()
    assert described["port"] == 7497
    assert described["known_paper_port"] is True
    assert described["known_live_port"] is False
    assert described["is_paper"] is True


def test_config_from_env_full() -> None:
    env = {
        "IBKR_HOST": "10.0.0.5",
        "IBKR_PORT": "7497",
        "IBKR_CLIENT_ID": "9",
        "IBKR_ACCOUNT": "DU1234567",
        "IBKR_PAPER": "true",
    }
    cfg = IBKRConnectionConfig.from_env(env=env)
    assert cfg.host == "10.0.0.5"
    assert cfg.port == 7497
    assert cfg.client_id == 9
    assert cfg.account == "DU1234567"
    assert cfg.is_paper is True


def test_config_from_env_defaults_to_paper() -> None:
    cfg = IBKRConnectionConfig.from_env(env={})
    assert cfg.is_paper is True
    assert cfg.host == "127.0.0.1"
    assert cfg.port == 4002


def test_config_from_env_missing_account_is_none() -> None:
    cfg = IBKRConnectionConfig.from_env(env={"IBKR_ACCOUNT": ""})
    assert cfg.account is None


def test_config_from_env_paper_off_explicitly() -> None:
    cfg = IBKRConnectionConfig.from_env(env={"IBKR_PAPER": "false"})
    assert cfg.is_paper is False


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("true", True),
        ("True", True),
        ("1", True),
        ("yes", True),
        ("on", True),
        ("false", False),
        ("0", False),
        ("no", False),
        ("", False),
    ],
)
def test_coerce_bool(raw: str, expected: bool) -> None:
    assert _coerce_bool(raw, default=False) is expected


def test_coerce_bool_default_when_none() -> None:
    assert _coerce_bool(None, default=True) is True
    assert _coerce_bool(None, default=False) is False


# Adapter construction
def test_adapter_default_construction_uses_paper_port() -> None:
    fake = _FakeIB()
    adapter = IBKRAdapter(ib_module=_make_module(fake))
    assert adapter.config.port == 4002
    assert adapter.is_paper is True
    assert adapter.is_connected is False


def test_adapter_construction_with_explicit_kwargs() -> None:
    fake = _FakeIB()
    adapter = IBKRAdapter(host="10.1.2.3", port=7497, client_id=5, ib_module=_make_module(fake))
    assert adapter.config.host == "10.1.2.3"
    assert adapter.config.port == 7497
    assert adapter.config.client_id == 5


def test_adapter_construction_with_config_overrides_kwargs() -> None:
    fake = _FakeIB()
    cfg = IBKRConnectionConfig(host="cfg-host", port=4001, client_id=7, is_paper=False)
    adapter = IBKRAdapter(cfg, host="ignored", port=9999, ib_module=_make_module(fake))
    assert adapter.config.host == "cfg-host"
    assert adapter.config.port == 4001
    assert adapter.is_paper is False


# Lifecycle
@pytest.mark.asyncio
async def test_connect_success_starts_background_tasks() -> None:
    adapter, fake = _make_adapter()
    await adapter.connect()
    try:
        assert adapter.is_connected is True
        assert len(fake.connect_calls) == 1
        assert fake.connect_calls[0]["port"] == 4002
        assert adapter._heartbeat_task is not None
        assert adapter._watchdog_task is not None
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_connect_is_idempotent() -> None:
    adapter, fake = _make_adapter()
    await adapter.connect()
    await adapter.connect()
    try:
        assert len(fake.connect_calls) == 1
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_connect_failure_raises_connection_error() -> None:
    fake = _FakeIB()
    fake.connect_should_fail = True
    cfg = IBKRConnectionConfig(timeout_s=0.5, heartbeat_s=0.05)
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    with pytest.raises(ConnectionError):
        await adapter.connect()


@pytest.mark.asyncio
async def test_disconnect_idempotent_when_not_connected() -> None:
    adapter, fake = _make_adapter()
    await adapter.disconnect()
    assert fake.disconnect_calls == 0


@pytest.mark.asyncio
async def test_disconnect_cancels_background_tasks() -> None:
    adapter, fake = _make_adapter()
    await adapter.connect()
    heartbeat_before = adapter._heartbeat_task
    watchdog_before = adapter._watchdog_task
    assert heartbeat_before is not None
    assert watchdog_before is not None
    await adapter.disconnect()
    assert fake.disconnect_calls == 1
    assert adapter._heartbeat_task is None
    assert adapter._watchdog_task is None
    assert heartbeat_before.done()
    assert watchdog_before.done()


# Heartbeat / watchdog
class _CapturingLogger:
    def __init__(self) -> None:
        self.captured: list[tuple[str, dict[str, Any]]] = []

    def info(self, event: str, **kw: Any) -> None:
        self.captured.append((event, kw))

    def warning(self, event: str, **kw: Any) -> None:
        self.captured.append((event, kw))

    def error(self, event: str, **kw: Any) -> None:
        self.captured.append((event, kw))


@pytest.mark.asyncio
async def test_heartbeat_emits_periodic_logs() -> None:
    cfg = IBKRConnectionConfig(heartbeat_s=0.02, reconnect_base_s=0.001, timeout_s=1.0)
    adapter, _ = _make_adapter(config=cfg)
    log = _CapturingLogger()
    adapter._log = log  # type: ignore[assignment]
    await adapter.connect()
    try:
        await asyncio.sleep(0.08)
    finally:
        await adapter.disconnect()
    heartbeats = [evt for evt, _ in log.captured if evt == "ibkr_heartbeat"]
    assert len(heartbeats) >= 1


@pytest.mark.asyncio
async def test_watchdog_reconnects_after_drop() -> None:
    fake = _FakeIB()
    cfg = IBKRConnectionConfig(
        heartbeat_s=0.02,
        reconnect_base_s=0.001,
        reconnect_cap_s=0.01,
        reconnect_max_attempts=5,
        timeout_s=1.0,
    )
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        fake._connected = False
        for _ in range(20):
            await asyncio.sleep(0.02)
            if fake._connected:
                break
        assert fake._connected is True
        assert len(fake.connect_calls) >= 2
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_reconnect_gives_up_after_max_attempts() -> None:
    fake = _FakeIB()
    fake.connect_fail_count = 3
    cfg = IBKRConnectionConfig(
        heartbeat_s=0.02,
        reconnect_base_s=0.001,
        reconnect_cap_s=0.005,
        reconnect_max_attempts=2,
        timeout_s=1.0,
    )
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    fake._connected = False
    await adapter._reconnect_with_backoff()
    assert adapter._reconnect_state.attempts == 2
    assert fake._connected is False


@pytest.mark.asyncio
async def test_reconnect_backoff_grows_exponentially() -> None:
    fake = _FakeIB()
    fake.connect_fail_count = 4
    cfg = IBKRConnectionConfig(
        heartbeat_s=0.02,
        reconnect_base_s=0.001,
        reconnect_cap_s=0.01,
        reconnect_max_attempts=4,
        timeout_s=1.0,
    )
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter._reconnect_with_backoff()
    backoffs = adapter._reconnect_state.backoffs
    assert len(backoffs) == 4
    assert backoffs[0] == pytest.approx(0.001)
    assert backoffs[1] == pytest.approx(0.002)
    assert backoffs[2] == pytest.approx(0.004)
    assert backoffs[3] <= cfg.reconnect_cap_s


@pytest.mark.asyncio
async def test_watchdog_resets_attempts_when_connected() -> None:
    fake = _FakeIB()
    cfg = IBKRConnectionConfig(heartbeat_s=0.02, timeout_s=1.0)
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    adapter._reconnect_state.attempts = 3
    adapter._reconnect_state.backoffs = [1.0, 2.0]
    await adapter.connect()
    try:
        await asyncio.sleep(0.05)
        assert adapter._reconnect_state.attempts == 0
        assert adapter._reconnect_state.backoffs == []
    finally:
        await adapter.disconnect()


# Snapshots
@pytest.mark.asyncio
async def test_get_account_summary_when_disconnected_raises() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(ConnectionError):
        await adapter.get_account_summary()


@pytest.mark.asyncio
async def test_get_account_summary_returns_dataframe() -> None:
    fake = _FakeIB()
    fake.account_summary_rows = [
        _FakeAccountValue(account="DU1", tag="NetLiquidation", value="100000.0"),
        _FakeAccountValue(account="DU1", tag="BuyingPower", value="200000.0"),
    ]
    cfg = IBKRConnectionConfig(account="DU1", heartbeat_s=10.0, timeout_s=1.0)
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        df = await adapter.get_account_summary()
        assert list(df.columns) == ["account", "tag", "value", "currency"]
        assert len(df) == 2
        assert set(df["tag"]) == {"NetLiquidation", "BuyingPower"}
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_get_account_summary_empty_returns_empty_dataframe() -> None:
    adapter, _ = _make_adapter()
    await adapter.connect()
    try:
        df = await adapter.get_account_summary()
        assert df.empty
        assert list(df.columns) == ["account", "tag", "value", "currency"]
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_get_positions_returns_dataframe() -> None:
    fake = _FakeIB()
    fake.position_rows = [
        _FakePosition(
            account="DU1",
            contract=_FakeContract(symbol="SPY", conId=756733),
            position=10.0,
            avgCost=420.5,
        ),
        _FakePosition(
            account="DU1",
            contract=_FakeContract(symbol="QQQ", conId=320227),
            position=-5.0,
            avgCost=355.25,
        ),
    ]
    cfg = IBKRConnectionConfig(heartbeat_s=10.0, timeout_s=1.0)
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        df = await adapter.get_positions()
        assert set(df.columns) == {
            "account",
            "symbol",
            "sec_type",
            "position",
            "avg_cost",
            "currency",
            "con_id",
        }
        assert len(df) == 2
        assert df.iloc[0]["symbol"] == "SPY"
        assert df.iloc[0]["position"] == 10.0
        assert df.iloc[1]["position"] == -5.0
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_get_positions_when_disconnected_raises() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(ConnectionError):
        await adapter.get_positions()


@pytest.mark.asyncio
async def test_get_open_orders_returns_dataframe() -> None:
    fake = _FakeIB()
    fake.open_order_rows = [
        _FakeTrade(
            order=_FakeOrder(
                orderId=11,
                permId=99001,
                action="BUY",
                totalQuantity=100,
                orderType="LMT",
                account="DU1",
            ),
            contract=_FakeContract(symbol="SPY"),
            orderStatus=_FakeOrderStatus(status="Submitted"),
        )
    ]
    cfg = IBKRConnectionConfig(heartbeat_s=10.0, timeout_s=1.0)
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        df = await adapter.get_open_orders()
        assert df.iloc[0]["order_id"] == 11
        assert df.iloc[0]["status"] == "Submitted"
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_get_open_orders_when_disconnected_raises() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(ConnectionError):
        await adapter.get_open_orders()


@pytest.mark.asyncio
async def test_get_open_orders_empty_returns_empty_dataframe() -> None:
    adapter, _ = _make_adapter()
    await adapter.connect()
    try:
        df = await adapter.get_open_orders()
        assert df.empty
    finally:
        await adapter.disconnect()


# Qualification
@pytest.mark.asyncio
async def test_qualify_contract_returns_qualified() -> None:
    cfg = IBKRConnectionConfig(heartbeat_s=10.0, timeout_s=1.0)
    fake = _FakeIB()
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        contract = await adapter.qualify_contract("SPY")
        assert contract.symbol == "SPY"
        assert contract.secType == "STK"
        assert contract.exchange == "SMART"
        assert contract.currency == "USD"
        assert contract.conId == 42
        assert len(fake.qualify_calls) == 1
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_qualify_contract_passes_through_options_kwargs() -> None:
    cfg = IBKRConnectionConfig(heartbeat_s=10.0, timeout_s=1.0)
    fake = _FakeIB()
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        contract = await adapter.qualify_contract(
            "SPY", sec_type="OPT", exchange="CBOE", currency="USD"
        )
        assert contract.secType == "OPT"
        assert contract.exchange == "CBOE"
    finally:
        await adapter.disconnect()


@pytest.mark.asyncio
async def test_qualify_contract_when_disconnected_raises() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(ConnectionError):
        await adapter.qualify_contract("SPY")


@pytest.mark.asyncio
async def test_qualify_contract_returns_lookup_error_on_empty() -> None:
    cfg = IBKRConnectionConfig(heartbeat_s=10.0, timeout_s=1.0)
    fake = _FakeIB()

    async def empty_qualify(*contracts: Any) -> list[Any]:
        return []

    fake.qualifyContractsAsync = empty_qualify  # type: ignore[method-assign]
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    await adapter.connect()
    try:
        with pytest.raises(LookupError):
            await adapter.qualify_contract("BOGUS")
    finally:
        await adapter.disconnect()


# Paper-mode safety
@pytest.mark.asyncio
async def test_submit_order_raises_not_implemented() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(NotImplementedError):
        await adapter.submit_order({"symbol": "SPY"})


@pytest.mark.asyncio
async def test_cancel_all_raises_not_implemented() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(NotImplementedError):
        await adapter.cancel_all()


@pytest.mark.asyncio
async def test_flatten_all_positions_raises_not_implemented() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(NotImplementedError):
        await adapter.flatten_all_positions()


def test_get_bars_raises_not_implemented() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(NotImplementedError):
        adapter.get_bars("SPY", pd.Timestamp("2024-01-01"), pd.Timestamp("2024-01-02"), "1 day")


def test_get_chain_raises_not_implemented() -> None:
    adapter, _ = _make_adapter()
    with pytest.raises(NotImplementedError):
        adapter.get_chain("SPY", pd.Timestamp("2024-01-01"))


@pytest.mark.asyncio
async def test_paper_mode_logs_refusal_on_order_helpers() -> None:
    cfg = IBKRConnectionConfig(is_paper=True, heartbeat_s=10.0, timeout_s=1.0)
    fake = _FakeIB()
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    log = _CapturingLogger()
    adapter._log = log  # type: ignore[assignment]
    with pytest.raises(NotImplementedError):
        await adapter.submit_order({})
    refusals = [e for e, _ in log.captured if e == "ibkr_paper_mode_order_refused"]
    assert refusals


@pytest.mark.asyncio
async def test_live_mode_does_not_log_paper_refusal() -> None:
    cfg = IBKRConnectionConfig(is_paper=False, heartbeat_s=10.0, timeout_s=1.0)
    fake = _FakeIB()
    adapter = IBKRAdapter(cfg, ib_module=_make_module(fake))
    log = _CapturingLogger()
    adapter._log = log  # type: ignore[assignment]
    with pytest.raises(NotImplementedError):
        await adapter.cancel_all()
    refusals = [e for e, _ in log.captured if e == "ibkr_paper_mode_order_refused"]
    assert refusals == []


# ibkr_setup
def test_ibkr_setup_env_status() -> None:
    env = {"IBKR_HOST": "1.2.3.4", "IBKR_PORT": "4002"}
    status = ibkr_setup.env_status(env=env)
    assert status["IBKR_HOST"] == "1.2.3.4"
    assert status["IBKR_PORT"] == "4002"
    assert status["IBKR_CLIENT_ID"] is None
    assert status["IBKR_ACCOUNT"] is None


def test_ibkr_setup_preflight_summary_full() -> None:
    env = {
        "IBKR_HOST": "127.0.0.1",
        "IBKR_PORT": "7497",
        "IBKR_CLIENT_ID": "3",
        "IBKR_ACCOUNT": "DU777",
        "IBKR_PAPER": "true",
    }
    summary = ibkr_setup.preflight_summary(env=env)
    assert summary["config"]["port"] == 7497
    assert summary["config"]["is_paper"] is True
    assert summary["missing_required_env"] == []
    assert 4002 in summary["paper_ports"]
    assert 4001 in summary["live_ports"]
    assert summary["docs"].endswith("ibkr_setup.md")


def test_ibkr_setup_preflight_summary_missing_env_flagged() -> None:
    summary = ibkr_setup.preflight_summary(env={})
    missing = set(summary["missing_required_env"])
    assert {"IBKR_HOST", "IBKR_PORT", "IBKR_CLIENT_ID"} == missing


def test_ibkr_setup_quickstart_text_mentions_docs() -> None:
    text = ibkr_setup.quickstart_text()
    assert "ibkr_setup.md" in text
    assert "IBKR_HOST" in text


# Live integration (skipped unless IBKR_GATEWAY_HOST is set)
@pytest.mark.live
@pytest.mark.asyncio
async def test_live_connect_disconnect() -> None:
    if not os.environ.get("IBKR_GATEWAY_HOST"):
        pytest.skip("IBKR_GATEWAY_HOST not set; skipping live integration test")
    cfg_env = IBKRConnectionConfig.from_env()
    cfg = IBKRConnectionConfig(
        host=os.environ["IBKR_GATEWAY_HOST"],
        port=cfg_env.port,
        client_id=cfg_env.client_id,
        account=cfg_env.account,
        is_paper=cfg_env.is_paper,
    )
    adapter = IBKRAdapter(cfg)
    await adapter.connect()
    try:
        assert adapter.is_connected is True
        summary = await adapter.get_account_summary()
        assert isinstance(summary, pd.DataFrame)
    finally:
        await adapter.disconnect()


@pytest.mark.live
@pytest.mark.asyncio
async def test_live_qualify_spy() -> None:
    if not os.environ.get("IBKR_GATEWAY_HOST"):
        pytest.skip("IBKR_GATEWAY_HOST not set; skipping live integration test")
    cfg_env = IBKRConnectionConfig.from_env()
    cfg = IBKRConnectionConfig(
        host=os.environ["IBKR_GATEWAY_HOST"],
        port=cfg_env.port,
        client_id=cfg_env.client_id,
        is_paper=cfg_env.is_paper,
    )
    adapter = IBKRAdapter(cfg)
    await adapter.connect()
    try:
        contract = await adapter.qualify_contract("SPY")
        assert contract.symbol == "SPY"
        assert getattr(contract, "conId", 0) > 0
    finally:
        await adapter.disconnect()
