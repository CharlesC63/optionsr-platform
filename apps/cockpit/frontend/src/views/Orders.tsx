import { Card } from "@/components/Card";
import { QueryState } from "@/components/QueryState";
import { useOrders } from "@/hooks/queries";
import { fmtDateTime, fmtNum, fmtUsd, pnlColor } from "@/lib/format";

const statusColor: Record<string, string> = {
  FILLED: "text-accent",
  NEW: "text-amber-300",
  CANCELLED: "text-slate-500",
  REJECTED: "text-crit",
  PARTIAL: "text-amber-300",
};

export function OrdersView() {
  const q = useOrders();
  return (
    <QueryState query={q}>
      {(orders) => (
        <Card title="Order History" right={<span className="text-xs">last {orders.length}</span>}>
          <table className="w-full text-sm">
            <thead className="text-slate-500 text-left">
              <tr>
                <th className="py-1">Order</th>
                <th>Perm</th>
                <th>Sleeve</th>
                <th>Sym</th>
                <th>Action</th>
                <th className="text-right">Qty</th>
                <th>Status</th>
                <th className="text-right">Decision</th>
                <th className="text-right">Fill</th>
                <th className="text-right">Slip (bps)</th>
                <th className="text-right">When</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o) => (
                <tr key={o.order_id} className="border-t border-line">
                  <td className="py-1.5 font-mono text-xs">{o.order_id}</td>
                  <td className="font-mono text-xs text-slate-500">{o.perm_id ?? "—"}</td>
                  <td>{o.sleeve}</td>
                  <td className="font-semibold">{o.symbol}</td>
                  <td>{o.action}</td>
                  <td className="text-right">{fmtNum(o.qty, 0)}</td>
                  <td className={statusColor[o.status] ?? "text-slate-400"}>{o.status}</td>
                  <td className="text-right">{o.decision_price ? fmtUsd(o.decision_price) : "—"}</td>
                  <td className="text-right">{o.fill_price ? fmtUsd(o.fill_price) : "—"}</td>
                  <td className={`text-right ${pnlColor(-(o.slippage_bps ?? 0))}`}>
                    {o.slippage_bps !== null ? fmtNum(o.slippage_bps, 1) : "—"}
                  </td>
                  <td className="text-right text-slate-500">{fmtDateTime(o.submitted_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </QueryState>
  );
}
