import { AppHeader } from "@/app/_components/AppHeader";
import { SourceBanner } from "@/app/_components/SourceBanner";
import { getRecentDecisions, getSleeves } from "@/lib/db/queries";
import type { DecisionRecord, SleeveState } from "@/lib/live-types";

export const dynamic = "force-dynamic";

const STATUS_TONE: Record<SleeveState["status"], string> = {
  armed: "border-success/40 bg-success/10 text-success",
  paused: "border-warning/40 bg-warning/10 text-warning",
  decayed: "border-error/40 bg-error/10 text-error",
  disabled: "border-border bg-surface-alt text-text-muted",
};

const ACTION_TONE: Record<DecisionRecord["action"], string> = {
  ENTER_LONG: "text-success",
  ENTER_SHORT: "text-error",
  EXIT: "text-warning",
  SKIP_NO_SIGNAL: "text-text-muted",
  SKIP_BLOCKED: "text-warning",
  NO_OP: "text-text-muted",
};

function fmt(n: number | null, digits = 2): string {
  if (n == null) return "—";
  return n.toFixed(digits);
}

export default async function SleevesPage() {
  const [sleeveResp, decResp] = await Promise.all([
    getSleeves(),
    getRecentDecisions(50),
  ]);

  const decisionsBySleeve: Record<string, DecisionRecord[]> = {};
  for (const d of decResp.data) {
    (decisionsBySleeve[d.sleeve_id] ??= []).push(d);
  }

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <AppHeader active="sleeves" />
      <main className="flex-1 space-y-3 p-3">
        <h1 className="flex items-center gap-2 text-lg font-semibold text-text">
          Sleeves
          <SourceBanner meta={sleeveResp.meta} />
        </h1>

        <section className="overflow-x-auto rounded-md border border-border bg-surface p-3">
          <header className="mb-2 flex items-center gap-2">
            <h2 className="text-sm font-semibold text-text">
              Sleeve state &amp; decay
            </h2>
            <span className="ml-auto">
              <SourceBanner meta={sleeveResp.meta} />
            </span>
          </header>
          <table className="mono w-full text-xs">
            <thead className="text-text-muted">
              <tr>
                <th className="px-2 py-1 text-left font-normal">Sleeve</th>
                <th className="px-2 py-1 text-left font-normal">Label</th>
                <th className="px-2 py-1 text-left font-normal">Status</th>
                <th className="px-2 py-1 text-right font-normal">PF</th>
                <th className="px-2 py-1 text-right font-normal">t-stat</th>
                <th className="px-2 py-1 text-right font-normal">Decay</th>
                <th className="px-2 py-1 text-left font-normal">Last eval</th>
              </tr>
            </thead>
            <tbody>
              {sleeveResp.data.map((s) => (
                <tr key={s.sleeve_id} className="border-t border-border">
                  <td className="px-2 py-1 font-semibold">{s.sleeve_id}</td>
                  <td className="px-2 py-1">{s.label}</td>
                  <td className="px-2 py-1">
                    <span
                      className={`rounded border px-1.5 py-0.5 text-xs ${STATUS_TONE[s.status]}`}
                    >
                      {s.status}
                    </span>
                  </td>
                  <td className="px-2 py-1 text-right">
                    {fmt(s.profit_factor)}
                  </td>
                  <td className="px-2 py-1 text-right">{fmt(s.t_stat)}</td>
                  <td className="px-2 py-1 text-right">{fmt(s.decay)}</td>
                  <td className="px-2 py-1 text-text-muted">
                    {s.last_evaluated_at ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>

        <section className="space-y-3">
          <header className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-text">
              Recent decisions per sleeve
            </h2>
            <span className="ml-auto">
              <SourceBanner meta={decResp.meta} />
            </span>
          </header>

          {sleeveResp.data.map((s) => {
            const list = decisionsBySleeve[s.sleeve_id] ?? [];
            return (
              <details
                key={s.sleeve_id}
                className="rounded-md border border-border bg-surface p-3"
                open={list.length > 0}
              >
                <summary className="cursor-pointer text-sm">
                  <span className="font-semibold">{s.sleeve_id}</span>{" "}
                  <span className="text-text-muted">{s.label}</span>{" "}
                  <span className="text-text-faint">
                    ({list.length} recent decision
                    {list.length === 1 ? "" : "s"})
                  </span>
                </summary>
                {list.length === 0 ? (
                  <p className="pt-2 text-xs text-text-muted">
                    No recent decisions.
                  </p>
                ) : (
                  <table className="mono mt-2 w-full text-xs">
                    <thead className="text-text-muted">
                      <tr>
                        <th className="px-2 py-1 text-left font-normal">
                          Time
                        </th>
                        <th className="px-2 py-1 text-left font-normal">
                          Symbol
                        </th>
                        <th className="px-2 py-1 text-left font-normal">
                          Action
                        </th>
                        <th className="px-2 py-1 text-right font-normal">
                          Conf
                        </th>
                        <th className="px-2 py-1 text-right font-normal">
                          EV
                        </th>
                        <th className="px-2 py-1 text-left font-normal">
                          Reason
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {list.map((d) => (
                        <tr key={d.id} className="border-t border-border">
                          <td className="px-2 py-1 text-text-muted">
                            {d.decided_at}
                          </td>
                          <td className="px-2 py-1">{d.symbol}</td>
                          <td
                            className={`px-2 py-1 ${ACTION_TONE[d.action]}`}
                          >
                            {d.action}
                          </td>
                          <td className="px-2 py-1 text-right">
                            {d.confidence == null
                              ? "—"
                              : (d.confidence * 100).toFixed(0) + "%"}
                          </td>
                          <td className="px-2 py-1 text-right">
                            {d.ev_haircut == null
                              ? "—"
                              : d.ev_haircut.toFixed(0)}
                          </td>
                          <td className="px-2 py-1 text-text-muted">
                            {d.reason}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </details>
            );
          })}
        </section>
      </main>
    </div>
  );
}
