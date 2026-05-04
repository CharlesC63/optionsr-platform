# OptionsR Cockpit UI

Next.js 14 / TypeScript / Tailwind front-end for the OptionsR trading
cockpit. Research + monitoring surface — **not** an order placement
surface. Discretionary construction and order routing live elsewhere.

## Modes

The UI runs in either **mock** or **live** mode. Each card on every page
renders a `LIVE` / `MOCK · <reason>` banner so you can see at a glance
which substrate it pulled from.

- **Mock mode** (default for local dev). Set `NEXT_PUBLIC_USE_MOCKS=true`
  to make client-side fetches short-circuit to fixtures. Set `USE_MOCKS=true`
  to make server adapters skip Postgres/Redis even when the drivers and
  env vars are present.
- **Live mode**. Unset both flags (or set them to `false`). Server
  components call the adapters in `lib/db/queries.ts`; if a driver is
  missing or a query throws the response automatically falls back to mock
  fixtures with `meta.reason = "no-driver"` or `"live-error"`.

## Run

```bash
cd services/cockpit_ui
npm install
npm run dev      # http://localhost:3000/dashboard
```

## Pages

- `/dashboard` — open P&L, regime context, kill-switch state, sleeve
  health, open positions table.
- `/sleeves` — per-sleeve state (armed / paused / decayed / disabled),
  profit factor, t-stat, decay, and recent decisions grouped by sleeve.
- `/cockpit` — legacy three-column research surface (recommendations /
  positions / discretionary builder). Recommendations remain mocked;
  positions are live.
- `/replay` — bot decision replay: candle chart + per-bar decision card.
  When `NEXT_PUBLIC_SHAP_OVERLAY=true` the decision card renders a SHAP
  overlay stub (B4's domain — wire pending).

## API routes

All routes return `{ <payload>, meta: { source: "live" | "mock", reason?: string } }`.

- `GET /api/positions` — open positions from Postgres (`positions` table,
  `status = 'open'`).
- `GET /api/regime/current` — current regime context from Redis key
  `regime:context:current`.
- `GET /api/sleeves` — sleeve state table from Postgres (`sleeves`).
- `GET /api/decisions/recent?limit=50` — recent sleeve decisions
  (`sleeve_decisions`). `limit` is clamped to `[1, 500]`.
- `GET /api/orders/open` — open orders (`orders` where `status` in
  `pending|working|partially_filled`).
- `GET /api/orders/recent?limit=50` — recent terminal orders
  (`filled|cancelled|rejected`).
- `GET /api/kill_switch/state` — kill-switch state from Redis key
  `kill_switch:state`.

## Environment

### Substrate

| Var                  | Default          | Notes                                |
| -------------------- | ---------------- | ------------------------------------ |
| `NEXT_PUBLIC_USE_MOCKS` | `false`       | Client-side mock short-circuit.      |
| `USE_MOCKS`          | `false`          | Server-side mock short-circuit.      |
| `POSTGRES_URL`       | (unset)          | Full DSN. Overrides individual vars. |
| `POSTGRES_HOST`      | `localhost`      |                                      |
| `POSTGRES_PORT`      | `5432`           |                                      |
| `POSTGRES_DB`        | `optionsr`       |                                      |
| `POSTGRES_USER`      | `optionsr`       |                                      |
| `POSTGRES_PASSWORD`  | (unset)          |                                      |
| `REDIS_URL`          | (unset)          | Full URI. Overrides individual vars. |
| `REDIS_HOST`         | `localhost`      |                                      |
| `REDIS_PORT`         | `6379`           |                                      |
| `REDIS_PASSWORD`     | (unset)          |                                      |
| `REDIS_DB`           | `0`              |                                      |

### Auth

The middleware gates every request behind HTTP Basic when both vars are
set. If either is unset, the gate is a no-op (intended for local dev).

| Var                  | Default | Notes                                       |
| -------------------- | ------- | ------------------------------------------- |
| `COCKPIT_AUTH_USER`  | (unset) | Username. Set this to enable the gate.      |
| `COCKPIT_AUTH_PASS`  | (unset) | Password. Set this to enable the gate.      |

### Feature flags

| Var                          | Default | Notes                                  |
| ---------------------------- | ------- | -------------------------------------- |
| `NEXT_PUBLIC_SHAP_OVERLAY`   | `false` | Renders SHAP overlay stub on decision card. |
| `OPTIONSR_RUN_MODE`          | `backtest` | `backtest`, `live_shadow`, `live`.  |

## Tests

```bash
npm run typecheck   # tsc --noEmit
npm test            # vitest
npm run build       # Next.js production build
```

## Design

Nexus dark-mode palette from `skills/design-foundations`: background
`#171614`, primary teal `#4F98A3`, success `#6DAA45`, error `#D163A7`,
warning `#BB653B`. Mono-spaced tabular numerals for every price, strike,
contract, and Greek.
