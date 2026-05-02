"""Cockpit response schemas."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

SleeveStatus = Literal["ACTIVE", "PAPER", "HOLD"]
OrderStatus = Literal["NEW", "FILLED", "CANCELLED", "REJECTED", "PARTIAL"]


class Position(BaseModel):
    position_id: str
    symbol: str
    sleeve: str
    qty: float
    entry_price: float
    mark_price: float
    unrealized_pnl: float
    days_held: int
    exit_trigger: str
    opened_at: datetime


class Order(BaseModel):
    order_id: str
    perm_id: str | None = None
    sleeve: str
    symbol: str
    action: Literal["BUY", "SELL"]
    qty: float
    status: OrderStatus
    decision_price: float | None = None
    fill_price: float | None = None
    slippage_bps: float | None = None
    submitted_at: datetime


class Sleeve(BaseModel):
    sleeve_id: str
    name: str
    status: SleeveStatus
    pnl_today: float
    pnl_30d: float
    open_positions: int
    last_signal_at: datetime | None = None


class SleevePnLPoint(BaseModel):
    date: str
    pnl: float
    cumulative: float


class SleeveDetail(Sleeve):
    pnl_30d_series: list[SleevePnLPoint]
    gate_pass_rate_30d: float
    locked_params: dict[str, float | int | str]
    last_walk_forward_report_key: str | None = None


class Overview(BaseModel):
    nav: float
    daily_pnl: float
    daily_pnl_pct: float
    sleeves: list[Sleeve]
    open_position_count: int
    broker_connected: bool
    broker_last_heartbeat: datetime | None = None
    modal_queue_depth: int
    last_hypothesis_run_at: datetime | None = None
    feature_flag_writes: bool


class HypothesisRun(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime | None = None
    status: Literal["RUNNING", "PASSED", "FAILED", "GATED_OUT"]
    sleeves_touched: list[str]
    params_changed: dict[str, dict[str, float | int | str]]
    gate_verdict: Literal["PASS", "FAIL", "PENDING"]
    pr_url: str | None = None


class AgentHeartbeat(BaseModel):
    agent: str
    last_seen: datetime
    healthy: bool
    error_count_1h: int


class CloudWatchAlarmState(BaseModel):
    name: str
    state: Literal["OK", "ALARM", "INSUFFICIENT_DATA"]
    reason: str | None = None
    updated_at: datetime


class HealthSummary(BaseModel):
    agents: list[AgentHeartbeat]
    alarms: list[CloudWatchAlarmState]
    broker_disconnects_24h: int
    modal_queue_depth: int


class ResearchArtifact(BaseModel):
    key: str
    sleeve: str | None = None
    size_bytes: int
    last_modified: datetime
    presigned_url: str = Field(..., description="time-limited download URL")
