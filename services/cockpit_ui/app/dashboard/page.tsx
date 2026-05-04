import { AppHeader } from "@/app/_components/AppHeader";
import { SourceBanner } from "@/app/_components/SourceBanner";
import {
  getKillSwitchState,
  getPositions,
  getRegimeContext,
  getSleeves,
} from "@/lib/db/queries";
import type { Position } from "@/lib/types";
import type { SleeveState } from "@/lib/live-types";

export const dynamic = "force-dynamic";

function fmtCurrency(n: number): string {
  const sign = n < 0 ? "-" : "";
  const abs = Math.abs(n);
  return `${sign}$${abs.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function pnlColor(n: number): string {
  if (n > 0) return "text-success";
  if (n < 0) return "text-error";
  return "text-text";
}

function totals(positions: Position[]) {
  let unrealized = 0;
  let realized = 0;
  let delta = 0;
  let theta = 0;
  for (const p of positions) {
    unrealized += p.unrealized_pnl;
    realized += p.realized_pnl;
    delta += p.delta;
    theta += p.theta;
  }
  return { unrealized, realized, delta, theta, total: unrealized + realized };
}

function sleeveHealthCounts(sleeves: SleeveState[]) {
  const out: Record<SleeveState["status"], number> = {
    armed: 0,
    paused: 0,
    decayed: 0,
    disabled: 0,
  };
  for (const s of sleeves) out[s.status] = (out[s.status] ?? 0) + 1;
  return out;
}

export default async function DashboardPage() {
  const [posResp, regResp, sleeveResp, killResp] = await Promise.all([
    getPositions(),
    getRegimeContext(),
    getSleeves(),
    getKillSwitchState(),
  ]);

  const t = totals(posResp.data);
  const counts = sleeveHealthCounts(sleeveResp.data);
  const regime = regResp.data;
  const kill = killResp.data;

  return (
    <div className="flex min-h-screen flex-col bg-background">
      <AppHeader active="dashboard" />
      <main className="flex-1 space-y-3 p-3">
        <h1 className="flex items-center gap-2 text-lg font-semibold text-text">
          Dashboard
          <SourceBanner meta={posResp.meta} />
        </h1>

        <section className="grid gap-3 lg:grid-cols-3">
          <Card title="Open P&L" badge={<SourceBanner meta={posResp.meta} />}>
            <div className="space-y-1 text-sm">
              <Row label="Unrealized">
                <span className={`mono ${pnlColor(t.unrealized)}`}>
                  {fmtCurrency(t.unrealized)}
                </span>
              </Row>
              <Row label="Realized (today)">
                <span className={`mono ${pnlColor(t.realized)}`}>
                  {fmtCurrency(t.realized)}
                </span>
              </Row>
              <Row label="Net">
                <span className={`mono font-semibold ${pnlColor(t.total)}`}>
                  {fmtCurrency(t.total)}
                </span>
              </Row>
              <hr className="my-2 border-border" />
              <Row label="Aggregate Δ">
                <span className="mono">{t.delta.toFixed(0)}</span>
              </Row>
              <Row label="Aggregate Θ / day">
                <span className="mono">{t.theta.toFixed(2)}</span>
              </Row>
              <Row label="Open positions">
                <span className="mono">{posResp.data.length}</span>
              </Row>
            </div>
          </Card>

          <Card title="Regime" badge={<SourceBanner meta={regResp.meta} />}>
            <dl className="space-y-1 text-sm">
              <Row label="Regime">
                <span className="mono uppercase">{regime.regime}</span>
              </Row>
              <Row label="GEX state">
                <span className="mono">{regime.gex_state}</span>
              </Row>
              {regime.confidence != null && (
                <Row label="Confidence">
                  <span className="mono">
                    {(regime.confidence * 100).toFixed(0)}%
                  </span>
                </Row>
              )}
              <Row label="Generated">
                <span className="mono text-xs text-text-muted">
                  {regime.generated_at}
                </span>
              </Row>
              {regime.note && (
                <p className="pt-1 text-xs text-text-muted">{regime.note}</p>
              )}
            </dl>
          </Card>

          <Card
            title="Kill switch"
            badge={<SourceBanner meta={killResp.meta} />}
          >
            <div
              className={`mb-2 rounded border px-2 py-1 text-sm ${
                kill.active
                  ? "border-error/60 bg-error/15 text-error"
                  : "border-success/60 bg-success/10 text-success"
              }`}
            >
              {kill.active ? "HALTED" : "ACTIVE — TRADING ALLOWED"}
            </div>
            <dl className="space-y-1 text-sm">
              <Row label="Last change">
                <span className="mono text-xs">{kill.changed_at}</span>
              </Row>
              <Row label="Source">
                <span className="mono">{kill.source}</span>
              </Row>
              <Row label="Reason">
                <span className="text-xs text-text-muted">{kill.reason}</span>
              </Row>
            </dl>
          </Card>
        </section>

        <section className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,2fr)]">
          <Card
            title="Sleeve health"
            badge={<SourceBanner meta={sleeveResp.meta} />}
          >
            <div className="grid grid-cols-2 gap-2 text-sm">
              <HealthCell label="Armed" value={counts.armed} good />
              <HealthCell label="Paused" value={counts.paused} />
              <HealthCell label="Decayed" value={counts.decayed} bad />
              <HealthCell label="Disabled" value={counts.disabled} />
            </div>
          </Card>

          <Card
            title="Open positions"
            badge={<SourceBanner meta={posResp.meta} />}
          >
            {posResp.data.length === 0 ? (
              <p className="text-sm text-text-muted">No open positions.</p>
            ) : (
              <div className="overflow-x-auto">
                <table className="mono w-full text-xs">
                  <thead className="text-text-muted">
                    <tr>
                      <Th>Symbol</Th>
                      <Th>Structure</Th>
                      <Th align="right">Contracts</Th>
                      <Th align="right">Strike</Th>
                      <Th align="right">DTE</Th>
                      <Th align="right">Entry</Th>
                      <Th align="right">Mark</Th>
                      <Th align="right">Unrealized</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {posResp.data.map((p) => (
                      <tr key={p.id} className="border-t border-border">
                        <Td>{p.symbol}</Td>
                        <Td>{p.structure}</Td>
                        <Td align="right">{p.contracts}</Td>
                        <Td align="right">
                          {p.strike}
                          {p.strike_2 ? `/${p.strike_2}` : ""}
                        </Td>
                        <Td align="right">{p.dte}</Td>
                        <Td align="right">{p.entry_price.toFixed(2)}</Td>
                        <Td align="right">{p.current_price.toFixed(2)}</Td>
                        <Td align="right">
                          <span className={pnlColor(p.unrealized_pnl)}>
                            {fmtCurrency(p.unrealized_pnl)}
                          </span>
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Card>
        </section>
      </main>
    </div>
  );
}

function Card({
  title,
  badge,
  children,
}: {
  title: string;
  badge?: React.ReactNode;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-md border border-border bg-surface p-3">
      <header className="mb-2 flex items-center gap-2">
        <h2 className="text-sm font-semibold text-text">{title}</h2>
        <span className="ml-auto">{badge}</span>
      </header>
      {children}
    </section>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-baseline justify-between gap-2">
      <span className="text-text-muted">{label}</span>
      <span>{children}</span>
    </div>
  );
}

function HealthCell({
  label,
  value,
  good,
  bad,
}: {
  label: string;
  value: number;
  good?: boolean;
  bad?: boolean;
}) {
  const tone = good
    ? "border-success/40 bg-success/10 text-success"
    : bad
      ? "border-error/40 bg-error/10 text-error"
      : "border-border bg-surface-alt text-text";
  return (
    <div className={`rounded border px-2 py-2 ${tone}`}>
      <div className="text-xs uppercase tracking-wide opacity-70">{label}</div>
      <div className="mono text-lg font-semibold">{value}</div>
    </div>
  );
}

function Th({
  children,
  align = "left",
}: {
  children: React.ReactNode;
  align?: "left" | "right";
}) {
  return (
    <th
      className={`px-2 py-1 font-normal ${
        align === "right" ? "text-right" : "text-left"
      }`}
    >
      {children}
    </th>
  );
}

function Td({
  children,
  align = "left",
}: {
  children: React.ReactNode;
  align?: "left" | "right";
}) {
  return (
    <td
      className={`px-2 py-1 ${align === "right" ? "text-right" : "text-left"}`}
    >
      {children}
    </td>
  );
}
