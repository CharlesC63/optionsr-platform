import { Link } from "react-router-dom";
import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { StatusPill } from "@/components/StatusPill";
import { useSleeves } from "@/hooks/queries";
import { fmtUsd, pnlColor, timeSince } from "@/lib/format";

export function SleevesIndexView() {
  const q = useSleeves();
  return (
    <QueryState query={q}>
      {(sleeves) => (
        <Card title="Sleeves">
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
              {sleeves.map((s) => (
                <tr key={s.sleeve_id} className="border-t border-line">
                  <td className="py-1.5 font-semibold">{s.sleeve_id}</td>
                  <td>
                    <StatusPill status={s.status} />
                  </td>
                  <td className={`text-right ${pnlColor(s.pnl_today)}`}>
                    {fmtUsd(s.pnl_today)}
                  </td>
                  <td className={`text-right ${pnlColor(s.pnl_30d)}`}>{fmtUsd(s.pnl_30d)}</td>
                  <td className="text-right">{s.open_positions}</td>
                  <td className="text-right text-slate-400">{timeSince(s.last_signal_at)}</td>
                  <td className="text-right">
                    <Link
                      to={`/sleeves/${s.sleeve_id}`}
                      className="text-accent hover:underline"
                    >
                      detail
                    </Link>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </QueryState>
  );
}
