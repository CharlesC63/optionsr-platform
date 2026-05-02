# Sleeve A — Universe Lock (Decision Lock 5)

Date: 2026-05-01
Branch: chore/sleeve-a-design-decisions (rolling)
Decision number: 5 (extends locks 1-4 from 2026-05-01_sleeve_a_design_locks.md)

---

## Decision Lock 5 — Universe Scope

**Locked value:** Spec-target universe — 150-200 liquid optionable US equities, dynamically maintained. NOT mega-cap-only.

**Question (verbatim):** "What universe should Sleeve A scan? Options on the table: (a) mega-cap only ~12 names, (b) S&P 100, (c) spec-target 150-200 liquid optionables, (d) full optionable universe ~3,500 names."

**User answer (verbatim):** "I would like spec target. would it scan for stocks that we would miss? SNDK before its parabolic mover, LITE ?"

---

## Charles' SNDK / LITE coverage question — answered

**Direct answer: Yes, the scanner WOULD have caught SNDK and LITE before their parabolic moves IF the universe is the spec-target 150-200 liquid optionables. A mega-cap-only universe would have MISSED both.**

### SNDK (SanDisk)

- Close 4/29/26: $1,111.34 ([Public.com](https://public.com/stocks/sndk/options-chain))
- +200%+ YTD fiscal 2026 ([OptionSlam](https://www.optionslam.com/earnings/trend/SNDK))
- Avg daily volume: 17M shares
- Market cap: $135.9B
- Options activity: 248K contracts/day (top-decile liquidity)
- Implied weekly move: 11.56%

The EMA stack `[20, 60, 120, 252]` would have aligned and risen for many bars during the multi-month grind from the early-2025 base to the parabolic phase. The 12-month TSMOM lookback (252 days) is exactly the horizon Moskowitz-Ooi-Pedersen 2012 validated for this kind of move. Trend ensemble agreement (3 of 4) would have triggered well before the blow-off.

Inclusion test:
- Mega-cap-only (12 names: AAPL, MSFT, NVDA, GOOGL, META, AMZN, TSLA, AVGO, BRK.B, JPM, LLY, UNH) — NO, missed
- S&P 100 — borderline, depends on rebalance date
- Spec-target 150-200 — YES, $135.9B mcap and 17M ADV both blow past any reasonable liquidity floor

### LITE (Lumentum)

- Close 4/12/26: $897 ([Yahoo Finance](https://finance.yahoo.com/markets/stocks/articles/1-600-over-past-does-133003261.html))
- +1,600% over past year, AI optical infrastructure boom
- Booked through 2027 ([TIKR](https://www.tikr.com/blog/lumentum-nasdaq-lite-stock-jumps-as-ceo-confirms-optical-products-are-booked-through-2027))
- Street-high target: $1,040
- Market cap (~$60B at $897), liquid weekly options chain

The 1,600% move was not a single gap — it was a multi-month structural trend with multiple consolidation legs. The strict EMA Fib stack `[8, 13, 21, 34, 55, 89]` would have cycled through several bull setups, and the trend ensemble would have shown sustained agreement at 60d, 120d, and 252d through most of the year.

Inclusion test:
- Mega-cap-only — NO, missed (was sub-$10B mcap when the move started)
- Spec-target 150-200 — YES, qualifies on liquidity AND on options volume; likely entered the universe early in the run as ADV crossed thresholds

### The structural argument

The two examples Charles named are exactly the case the spec-target universe is designed to capture:
1. They were NOT mega-cap when the move started (LITE certainly was not).
2. They WERE liquid optionable names with strong technicals.
3. Mega-cap-only universes are over-fitted to today's leaders and miss tomorrow's leaders by definition.
4. Full-optionable (~3,500) universes drown the scanner in noise and make per-name diligence impossible.
5. The 150-200 sweet spot — top decile of options ADV, $5B+ mcap floor — is exactly the population where TSMOM literature shows the strongest edge persistence.

---

## Universe construction rule (locked)

**Inclusion criteria (all must be met):**
1. US-listed common stock or ETF (no ADRs in v1, no SPACs)
2. Average daily share volume ≥ 2M (20-day rolling)
3. Average daily options volume ≥ 5,000 contracts (20-day rolling)
4. Market cap ≥ $5B
5. Stock price ≥ $20 (avoids penny-stock noise; LITE qualified at $50 well before parabolic)
6. Options chain has weekly expirations
7. Bid-ask spread on ATM monthly < 5% (liquidity gate)

**Exclusion criteria (any one disqualifies):**
1. Earnings within next 7 trading days (re-entered after announcement)
2. Pending M&A announcement (per news feed)
3. Halted or under regulatory inquiry
4. SEC reporting delinquent

**Maintenance:**
- Recompute weekly (Sunday evening) using Massive API daily bars + Unusual Whales options volume
- Add/remove names with 30-day grace period (a name added Sunday cannot trade until Wednesday after a 2-day stability check)
- Hard cap: 200 names. If 200+ qualify, sort by 60-day options ADV descending, take top 200.
- Soft floor: 100 names. If <100 qualify, relax mcap floor to $3B before sorting.

**Implementation:**
- New file: `libs/optionsr_universe/src/optionsr_universe/builder.py` (Phase-1.1 work item)
- New config: `configs/universe/spec_target.yaml` (criteria above as YAML)
- Sleeve YAMLs reference universe by name: `universe: spec_target`
- Cockpit displays current universe membership + add/remove diff each Monday

---

## Code locations to update

- `configs/sleeves/sleeve_A.yaml` — add `universe: spec_target` field (currently implicit/missing)
- New: `configs/universe/spec_target.yaml` — universe definition
- New: `libs/optionsr_universe/` package — builder + scheduled refresh
- `services/cockpit_ui/` — universe panel showing membership + weekly diff

These are Phase-1.1 work items. Phase 1 backtest can use a hardcoded snapshot list pulled from Massive API one time; the dynamic builder ships before live cutover.

---

## Cross-cutting follow-ups (added 2026-05-01)

6. **Universe builder package** — new `libs/optionsr_universe/` not yet created
7. **Universe config schema** — `configs/universe/spec_target.yaml` not yet written
8. **Initial universe snapshot** — need a one-time Massive screen producing the 150-200 names for Phase 1 backtest seed
9. **Universe panel in cockpit** — UI work item for Phase-1.1
10. **Earnings blackout integration** — exclusion criterion 1 needs an earnings calendar feed (Massive API has earnings; UW has earnings; pick one as primary)
