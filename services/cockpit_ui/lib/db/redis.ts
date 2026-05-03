// Redis adapter — singleton client, env-driven config.
//
// Connection variables:
//   REDIS_URL            full URL (preferred). If unset, falls back to:
//   REDIS_HOST           default localhost
//   REDIS_PORT           default 6379
//   REDIS_PASSWORD       optional
//   REDIS_DB             default 0
//
// `ioredis` is loaded lazily so the build doesn't fail when the
// dependency or the server is missing. Callers should treat all reads
// as best-effort: they get the value or `null`, never a thrown error.

type RedisLike = {
  get: (key: string) => Promise<string | null>;
  set: (key: string, value: string) => Promise<unknown>;
  ping: () => Promise<string>;
  on: (event: string, cb: (...args: unknown[]) => void) => unknown;
};

let client: RedisLike | null = null;
let initFailed = false;

function makeClient(): RedisLike | null {
  try {
    // eslint-disable-next-line @typescript-eslint/no-require-imports
    const mod = require("ioredis") as {
      default: new (...args: unknown[]) => RedisLike;
    };
    const Ctor = mod.default;
    if (process.env.REDIS_URL) {
      return new Ctor(process.env.REDIS_URL, { lazyConnect: false });
    }
    return new Ctor({
      host: process.env.REDIS_HOST ?? "localhost",
      port: Number(process.env.REDIS_PORT ?? 6379),
      password: process.env.REDIS_PASSWORD || undefined,
      db: Number(process.env.REDIS_DB ?? 0),
      lazyConnect: false,
      maxRetriesPerRequest: 1,
    });
  } catch (err) {
    initFailed = true;
    console.warn("[redis] driver unavailable:", (err as Error).message);
    return null;
  }
}

export function getRedis(): RedisLike | null {
  if (client || initFailed) return client;
  client = makeClient();
  if (client) {
    client.on("error", (e: unknown) => {
      console.warn("[redis] error:", (e as Error)?.message ?? e);
    });
  }
  return client;
}

export async function redisGet(key: string): Promise<string | null> {
  const c = getRedis();
  if (!c) return null;
  try {
    return await c.get(key);
  } catch {
    return null;
  }
}

export async function redisGetJSON<T>(key: string): Promise<T | null> {
  const raw = await redisGet(key);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as T;
  } catch {
    return null;
  }
}

export async function pingRedis(): Promise<boolean> {
  const c = getRedis();
  if (!c) return false;
  try {
    const r = await c.ping();
    return r === "PONG";
  } catch {
    return false;
  }
}
