import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { useHealth } from "@/hooks/queries";
import { fmtDateTime, timeSince } from "@/lib/format";

const alarmColor: Record<string, string> = {
  OK: "text-accent",
  ALARM: "text-crit",
  INSUFFICIENT_DATA: "text-amber-300",
};

export function HealthView() {
  const q = useHealth();
  return (
    <QueryState query={q}>
      {(h) => (
        <div className="grid grid-cols-12 gap-4">
          <div className="col-span-6">
            <Card title="Agent Heartbeats">
              <table className="w-full text-sm">
                <thead className="text-slate-500 text-left">
                  <tr>
                    <th className="py-1">Agent</th>
                    <th>Health</th>
                    <th className="text-right">Errors 1h</th>
                    <th className="text-right">Last Seen</th>
                  </tr>
                </thead>
                <tbody>
                  {h.agents.map((a) => (
                    <tr key={a.agent} className="border-t border-line">
                      <td className="py-1.5">{a.agent}</td>
                      <td className={a.healthy ? "text-accent" : "text-crit"}>
                        {a.healthy ? "OK" : "STALE"}
                      </td>
                      <td className="text-right">{a.error_count_1h}</td>
                      <td className="text-right text-slate-400">{timeSince(a.last_seen)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          </div>

          <div className="col-span-6">
            <Card title="CloudWatch Alarms">
              {h.alarms.length === 0 ? (
                <div className="text-slate-500 text-sm">no alarms tracked</div>
              ) : (
                <table className="w-full text-sm">
                  <thead className="text-slate-500 text-left">
                    <tr>
                      <th className="py-1">Name</th>
                      <th>State</th>
                      <th className="text-right">Updated</th>
                    </tr>
                  </thead>
                  <tbody>
                    {h.alarms.map((a) => (
                      <tr key={a.name} className="border-t border-line">
                        <td className="py-1.5 font-mono text-xs">{a.name}</td>
                        <td className={alarmColor[a.state]}>{a.state}</td>
                        <td className="text-right text-slate-500">{fmtDateTime(a.updated_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </Card>
          </div>

          <div className="col-span-6">
            <Card title="Broker Disconnects (24h)">
              <div className="text-3xl">{h.broker_disconnects_24h}</div>
            </Card>
          </div>
          <div className="col-span-6">
            <Card title="Modal Queue Depth">
              <div className="text-3xl">{h.modal_queue_depth}</div>
            </Card>
          </div>
        </div>
      )}
    </QueryState>
  );
}
