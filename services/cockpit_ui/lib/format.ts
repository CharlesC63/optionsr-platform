// Formatting helpers for the cockpit UI.
// All financial outputs use tabular numerals via the `mono` / `tabular-nums`
// utility classes — this file just produces strings.

export function fmtUSD(n: number, opts?: { sign?: boolean }): string {
  const sign = opts?.sign && n > 0 ? "+" : "";
  return `${sign}${n.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    maximumFractionDigits: Math.abs(n) >= 100 ? 0 : 2,
    minimumFractionDigits: Math.abs(n) >= 100 ? 0 : 2,
  })}`;
}

export function fmtPrice(n: number): string {
  return n.toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
}

export function fmtPct(n: number, digits = 1): string {
  return `${n >= 0 ? "+" : ""}${n.toFixed(digits)}%`;
}

export function fmtConfidence(n: number): string {
  return n.toFixed(2);
}

export function fmtExpiry(iso: string): string {
  const d = new Date(iso + (iso.length === 10 ? "T00:00:00Z" : ""));
  return d.toLocaleDateString("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  });
}

export function dteFrom(iso: string): number {
  const d = new Date(iso + (iso.length === 10 ? "T00:00:00Z" : ""));
  return Math.max(
    0,
    Math.round((d.getTime() - Date.now()) / 86_400_000),
  );
}

export function timeUntil(iso: string): string {
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "expired";
  const m = Math.floor(ms / 60_000);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  const rm = m % 60;
  return rm > 0 ? `${h}h ${rm}m` : `${h}h`;
}

export function structureLabel(s: string): string {
  return (
    {
      long_call: "Long Call",
      long_put: "Long Put",
      vertical_call: "Bull Call Vertical",
      vertical_put: "Bear Put Vertical",
      iron_condor: "Iron Condor",
      calendar: "Calendar",
      diagonal: "Diagonal",
    }[s] ?? s
  );
}

/** Build the headline contract symbol e.g. "NVDA 28May $980 Call". */
export function contractLabel(args: {
  symbol: string;
  structure: string;
  strike: number;
  strike_2?: number;
  expiry: string;
}): string {
  const exp = fmtExpiry(args.expiry);
  if (args.structure === "long_call") {
    return `${args.symbol} ${exp} $${args.strike} Call`;
  }
  if (args.structure === "long_put") {
    return `${args.symbol} ${exp} $${args.strike} Put`;
  }
  if (args.structure === "vertical_call") {
    return `${args.symbol} ${exp} $${args.strike}/$${args.strike_2} Call Vertical`;
  }
  if (args.structure === "vertical_put") {
    return `${args.symbol} ${exp} $${args.strike}/$${args.strike_2} Put Vertical`;
  }
  if (args.structure === "iron_condor") {
    return `${args.symbol} ${exp} $${args.strike}/$${args.strike_2} Iron Condor`;
  }
  return `${args.symbol} ${exp} $${args.strike}`;
}
