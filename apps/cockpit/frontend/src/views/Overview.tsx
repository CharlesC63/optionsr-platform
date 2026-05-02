import { Link } from "react-router-dom";
import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { StatusPill } from "@/components/StatusPill";
import { useOverview } from "@/hooks/queries";
import { fmtNum, fmtPct, fmtUsd, pnlColor, timeSince } from "@/lib/format";

export function OverviewView() {
  const q = useOverview();
  return (
    <QueryState query={q}>
      {(o) => (
        <div className="grid grid-cols-12 gap-4">
          <div className="col-span-3">
            <Card title="NAV">
              <div className="text-3xl">{fmtUsd(o.nav)}</div>
            </Card>
          </div>
          <div className="col-span-3">
            <Card title="Daily PnL">
              <div className={`text-3xl ${pnlColor(o.daily_pnl)}`}>{fmtUsd(o.daily_pnl)}</div>
              <div className={`text-xs ${pnlColor(o.daily_pnl)}`}>{fmtPct(o.daily_pnl_pct, 3)}</div>
            </Card>
          </div>
          <div className="col-span-3">
            <Card title="Open Positions">
              <div className="text-3xl">{o.open_position_count}</div>
            </Card>
          </div>
          <div className="col-span-3">
            <Card title="Broker">
              <div className={o.broker_connected ? "text-accent" : "text-crit"}>
                {o.broker_connected ? "CONNECTED" : "DISCONNECTED"}
              </div>
              <div className="text-xs text-slate-500">{timeSince(o.broker_last_heartbeat)}</div>
            </Card>
          </div>

          <div className="col-span-12">
            <Card
              title="Sleeves"
              right={<span className="text-xs text-slate-500">{o.sleeves.length} sleeves</span>}
            >
              <table className="w-full text-sm">
                <thead className="text-slate-500 text-left">
                  <tr>
                    <th className="py-1">ID</th>
                    <th>Status</th>
                    <th className="text-right">PnL Today</th>
                    <th className="text-right">PnL 30d</th>
                    <th className="text-right">Open</th>
                    <th className="text-right">Last Signal</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {o.sleeves.map((s) => (
                    <tr key={s.sleeve_id} className="border-t border-line">
                      <td className="py-1.5 font-semibold">{s.sleeve_id}</td>
                      <td>
                        <StatusPill status={s.status} />
                      </td>
                      <td className={`text-right ${pnlColor(s.pnl_today)}`}>
                        {fmtUsd(s.pnl_today)}
                      </td>
                      <td className={`text-right ${pnlColor(s.pnl_30d)}`}>{fmtUsd(s.pnl_30d)}</td>
                      <td className="text-right">{fmtNum(s.open_positions, 0)}</td>
                      <td className="text-right text-slate-400">{timeSince(s.last_signal_at)}</td>
                      <td className="text-right">
                        <Link to={`/sleeves/${s.sleeve_id}`} className="text-accent hover:underline">
                          detail
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>

          <div className="col-span-4">
            <Card title="Modal Queue Depth">
              <div className="text-2xl">{o.modal_queue_depth}</div>
            </Card>
          </div>
          <div className="col-span-4">
            <Card title="Last Hypothesis Run">
              <div className="text-sm">{timeSince(o.last_hypothesis_run_at)}</div>
            </Card>
          </div>
          <div className="col-span-4">
            <Card title="Write Actions">
              <div className={o.feature_flag_writes ? "text-warn" : "text-slate-500"}>
                {o.feature_flag_writes ? "ENABLED" : "DISABLED · Phase 4"}
              </div>
            </Card>
          </div>
        </div>
      )}
    </QueryState>
  );
}
