import { useParams } from "react-router-dom";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { StatusPill } from "@/components/StatusPill";
import { useSleeveDetail } from "@/hooks/queries";
import { api } from "@/lib/api";
import { fmtPct, fmtUsd, pnlColor, timeSince } from "@/lib/format";

export function SleeveDetailView() {
  const { id = "" } = useParams();
  const q = useSleeveDetail(id);

  const handleReport = async (key: string) => {
    const { url } = await api<{ url: string }>(
      `/api/research/presign?key=${encodeURIComponent(key)}`,
    );
    window.open(url, "_blank", "noopener");
  };

  return (
    <QueryState query={q}>
      {(s) => (
        <div className="space-y-4">
          <Card
            title={`Sleeve ${s.sleeve_id} · ${s.name}`}
            right={<StatusPill status={s.status} />}
          >
            <div className="grid grid-cols-4 gap-4 text-sm">
              <div>
                <div className="text-slate-500 text-xs">PnL Today</div>
                <div className={`text-lg ${pnlColor(s.pnl_today)}`}>{fmtUsd(s.pnl_today)}</div>
              </div>
              <div>
                <div className="text-slate-500 text-xs">PnL 30d</div>
                <div className={`text-lg ${pnlColor(s.pnl_30d)}`}>{fmtUsd(s.pnl_30d)}</div>
              </div>
              <div>
                <div className="text-slate-500 text-xs">Open Positions</div>
                <div className="text-lg">{s.open_positions}</div>
              </div>
              <div>
                <div className="text-slate-500 text-xs">Gate Pass Rate (30d)</div>
                <div className="text-lg">{fmtPct(s.gate_pass_rate_30d * 100, 1)}</div>
              </div>
            </div>
          </Card>

          <Card title="Rolling 30d PnL">
            <div style={{ width: "100%", height: 280 }}>
              <ResponsiveContainer>
                <LineChart data={s.pnl_30d_series}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#262a31" />
                  <XAxis dataKey="date" stroke="#64748b" fontSize={11} />
                  <YAxis stroke="#64748b" fontSize={11} />
                  <Tooltip
                    contentStyle={{ background: "#16191d", border: "1px solid #262a31" }}
                  />
                  <Line type="monotone" dataKey="cumulative" stroke="#6ee7b7" dot={false} />
                </LineChart>
              </ResponsiveContainer>
            </div>
          </Card>

          <div className="grid grid-cols-2 gap-4">
            <Card title="Locked Params">
              <table className="w-full text-sm">
                <tbody>
                  {Object.entries(s.locked_params).map(([k, v]) => (
                    <tr key={k} className="border-t border-line">
                      <td className="py-1 text-slate-400">{k}</td>
                      <td className="text-right font-mono">{String(v)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
            <Card title="Walk-Forward Report">
              {s.last_walk_forward_report_key ? (
                <button
                  className="text-accent hover:underline text-sm"
                  onClick={() => handleReport(s.last_walk_forward_report_key!)}
                >
                  open · {s.last_walk_forward_report_key}
                </button>
              ) : (
                <div className="text-slate-500 text-sm">no report yet</div>
              )}
              <div className="text-xs text-slate-500 mt-2">
                last signal: {timeSince(s.last_signal_at)}
              </div>
            </Card>
          </div>
        </div>
      )}
    </QueryState>
  );
}
