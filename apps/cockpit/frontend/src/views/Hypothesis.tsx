import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { useHypothesisRuns } from "@/hooks/queries";
import { fmtDateTime } from "@/lib/format";

const verdictColor: Record<string, string> = {
  PASS: "text-accent",
  FAIL: "text-crit",
  PENDING: "text-amber-300",
};

export function HypothesisView() {
  const q = useHypothesisRuns();
  return (
    <QueryState query={q}>
      {(runs) => (
        <Card title="Hypothesis Runs" right={<span className="text-xs">{runs.length} runs</span>}>
          <table className="w-full text-sm">
            <thead className="text-slate-500 text-left">
              <tr>
                <th className="py-1">Run</th>
                <th>Started</th>
                <th>Status</th>
                <th>Verdict</th>
                <th>Sleeves</th>
                <th>Params Δ</th>
                <th>PR</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.run_id} className="border-t border-line align-top">
                  <td className="py-1.5 font-mono text-xs">{r.run_id}</td>
                  <td className="text-slate-400 text-xs">{fmtDateTime(r.started_at)}</td>
                  <td>{r.status}</td>
                  <td className={verdictColor[r.gate_verdict] ?? ""}>{r.gate_verdict}</td>
                  <td className="text-xs">{r.sleeves_touched.join(", ")}</td>
                  <td className="text-xs text-slate-400 font-mono whitespace-pre">
                    {Object.entries(r.params_changed)
                      .map(
                        ([sleeve, kv]) =>
                          `${sleeve}: ${Object.entries(kv)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(", ")}`,
                      )
                      .join("\n")}
                  </td>
                  <td>
                    {r.pr_url ? (
                      <a className="text-accent hover:underline" href={r.pr_url} target="_blank" rel="noreferrer">
                        view
                      </a>
                    ) : (
                      "—"
                    )}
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
