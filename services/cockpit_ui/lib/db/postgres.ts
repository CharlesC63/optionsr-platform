// Postgres adapter — singleton pool, env-driven config.
//
// Connection variables:
//   POSTGRES_URL         full DSN (preferred). If unset, falls back to:
//   POSTGRES_HOST        default localhost
//   POSTGRES_PORT        default 5432
//   POSTGRES_DB          default optionsr
//   POSTGRES_USER        default optionsr
//   POSTGRES_PASSWORD    default ""
//
// The `pg` import is wrapped in a require() so the module loads cleanly
// when the dependency isn't installed — useful in mock mode and in CI
// containers without Postgres. Callers always go through `query()`,
// which throws a typed error rather than crashing the request.

import type { Pool, QueryResult, QueryResultRow } from "pg";

let pool: Pool | null = null;
let initFailed = false;

function buildConfig(): Record<string, unknown> {
  if (process.env.POSTGRES_URL) {
    return { connectionString: process.env.POSTGRES_URL, max: 5 };
  }
  return {
    host: process.env.POSTGRES_HOST ?? "localhost",
    port: Number(process.env.POSTGRES_PORT ?? 5432),
    database: process.env.POSTGRES_DB ?? "optionsr",
    user: process.env.POSTGRES_USER ?? "optionsr",
    password: process.env.POSTGRES_PASSWORD ?? "",
    max: 5,
  };
}

export function getPool(): Pool | null {
  if (pool || initFailed) return pool;
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const mod = require("pg") as { Pool: new (cfg: unknown) => Pool };
    pool = new mod.Pool(buildConfig());
    return pool;
  } catch (err) {
    initFailed = true;
    console.warn("[postgres] driver unavailable:", (err as Error).message);
    return null;
  }
}

export class PostgresUnavailableError extends Error {
  constructor(msg = "postgres unavailable") {
    super(msg);
    this.name = "PostgresUnavailableError";
  }
}

export async function query<T extends QueryResultRow = QueryResultRow>(
  text: string,
  params: readonly unknown[] = [],
): Promise<QueryResult<T>> {
  const p = getPool();
  if (!p) throw new PostgresUnavailableError();
  return p.query<T>(text, params as unknown[]);
}

export async function pingPostgres(): Promise<boolean> {
  try {
    const r = await query<{ ok: number }>("select 1 as ok");
    return r.rows[0]?.ok === 1;
  } catch {
    return false;
  }
}
