import { useState } from "react";
import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { useResearch } from "@/hooks/queries";
import { fmtDateTime, fmtNum } from "@/lib/format";

export function ResearchView() {
  const [prefix, setPrefix] = useState("");
  const q = useResearch(prefix);
  return (
    <Card
      title="Research Artifacts"
      right={
        <input
          value={prefix}
          onChange={(e) => setPrefix(e.target.value)}
          placeholder="prefix (e.g. sleeves/A/)"
          className="bg-ink border border-line px-2 py-0.5 text-xs rounded w-72"
        />
      }
    >
      <QueryState query={q}>
        {(items) => (
          <table className="w-full text-sm">
            <thead className="text-slate-500 text-left">
              <tr>
                <th className="py-1">Key</th>
                <th>Sleeve</th>
                <th className="text-right">Size (KB)</th>
                <th className="text-right">Modified</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {items.map((a) => (
                <tr key={a.key} className="border-t border-line">
                  <td className="py-1.5 font-mono text-xs">{a.key}</td>
                  <td className="text-slate-400">{a.sleeve ?? "—"}</td>
                  <td className="text-right">{fmtNum(a.size_bytes / 1024, 1)}</td>
                  <td className="text-right text-slate-500">{fmtDateTime(a.last_modified)}</td>
                  <td className="text-right">
                    <a
                      href={a.presigned_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-accent hover:underline"
                    >
                      open
                    </a>
                  </td>
                </tr>
              ))}
              {items.length === 0 && (
                <tr>
                  <td colSpan={5} className="py-4 text-center text-slate-500">
                    no artifacts
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        )}
      </QueryState>
    </Card>
  );
}
