import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { usePositions } from "@/hooks/queries";
import { fmtNum, fmtUsd, pnlColor } from "@/lib/format";

export function PositionsView() {
  const q = usePositions();
  return (
    <QueryState query={q}>
      {(items) => (
        <Card title="Live Positions" right={<span className="text-xs">{items.length} open</span>}>
          <table className="w-full text-sm">
            <thead className="text-slate-500 text-left">
              <tr>
                <th className="py-1">Symbol</th>
                <th>Sleeve</th>
                <th className="text-right">Qty</th>
                <th className="text-right">Entry</th>
                <th className="text-right">Mark</th>
                <th className="text-right">U-PnL</th>
                <th className="text-right">Days</th>
                <th>Trigger</th>
              </tr>
            </thead>
            <tbody>
              {items.map((p) => (
                <tr key={p.position_id} className="border-t border-line">
                  <td className="py-1.5 font-semibold">{p.symbol}</td>
                  <td className="text-slate-400">{p.sleeve}</td>
                  <td className="text-right">{fmtNum(p.qty, 0)}</td>
                  <td className="text-right">{fmtUsd(p.entry_price)}</td>
                  <td className="text-right">{fmtUsd(p.mark_price)}</td>
                  <td className={`text-right ${pnlColor(p.unrealized_pnl)}`}>
                    {fmtUsd(p.unrealized_pnl)}
                  </td>
                  <td className="text-right">{p.days_held}</td>
                  <td className="text-slate-400">{p.exit_trigger}</td>
                </tr>
              ))}
              {items.length === 0 && (
                <tr>
                  <td colSpan={8} className="py-4 text-center text-slate-500">
                    no open positions
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </Card>
      )}
    </QueryState>
  );
}
