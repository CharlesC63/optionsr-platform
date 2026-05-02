"""Overview aggregator — composes positions, sleeves, broker health, modal depth."""

from datetime import datetime, timezone

from cockpit.config import get_settings
from cockpit.models import Overview
from cockpit.services import health, hypothesis, positions, sleeves


def build_overview() -> Overview:
    pos = positions.list_positions()
    sleeve_list = sleeves.list_sleeves()
    hbs = health.heartbeats()
    last_run = hypothesis.latest_hypothesis_run()

    exec_hb = next((h for h in hbs if h.agent == "execution"), None)
    broker_connected = bool(exec_hb and exec_hb.healthy)

    nav = sum(p.mark_price * p.qty for p in pos)
    daily_pnl = sum(s.pnl_today for s in sleeve_list)
    pct = (daily_pnl / nav * 100) if nav else 0.0

    return Overview(
        nav=round(nav, 2),
        daily_pnl=round(daily_pnl, 2),
        daily_pnl_pct=round(pct, 4),
        sleeves=sleeve_list,
        open_position_count=len(pos),
        broker_connected=broker_connected,
        broker_last_heartbeat=exec_hb.last_seen if exec_hb else None,
        modal_queue_depth=health.modal_queue_depth(),
        last_hypothesis_run_at=last_run.started_at if last_run else None,
        feature_flag_writes=get_settings().feature_flag_writes,
    )


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
