# Data limitations (read before trusting any backtest)

## 1. Survivorship bias — universe is NOT point-in-time
`config/universe/nifty50_2026-12-01.csv` is the **official NSE Nifty 50 list downloaded on 2026-12-01**
(`niftyindices.com/IndexConstituent/ind_nifty50list.csv`). FYERS provides no historical constituents, and no
free authoritative point-in-time source is wired in. Consequences:

* Stocks removed from the index in the last 5 years (and delisted/merged names) are absent.
* Today's members are over-represented by past winners ⇒ backtests are **optimistically biased**.
* `Universe.pit_safe` is hard-wired `False`; every report must print `Universe.warning`.
* Mitigations planned (M3): test on a broad universe (Nifty 100/200) and compare; treat results as an upper bound;
  later, assemble PIT membership from NSE's published semi-annual reconstitution notices.

Recent symbol events in today's list that need care: `TMPV` (Tata Motors passenger-vehicle entity after demerger),
`ETERNAL` (formerly Zomato), `JIOFIN` (listed 2023), `BSE`, `MAXHEALTH`. Renamed/demerged tickers may have short or
discontinuous history under the new symbol — the validator flags short series and big jumps.

## 2. Corporate-action adjustment is unverified
FYERS does not document whether daily candles are adjusted. Rules we enforce:

* Never mix bases: every stored series is one fetch basis; if the provider retroactively changes old prices, the
  downloader detects it (overlap re-fetch, tolerance 0.2%), archives the old file and refetches everything.
* `POSSIBLE_UNADJUSTED_ACTION` warnings flag |1-day move| beyond −30%/+50% and name clean split ratios (1:10, 1:2…).
* Dividends: even if split-adjusted, price series are probably **not dividend-adjusted** ⇒ total return is understated
  for a buy-and-hold benchmark. The benchmark `NIFTY50-INDEX` is a **price index** (no dividends); compare against a
  TRI series when available, or state the gap.

### Manual verification procedure (needs your FYERS token; ~2 requests)
After first download, inspect these well-known events (verify the dates yourself on NSE announcements):
* `NSE:NESTLEIND-EQ` — 10-for-1 stock split, early Jan 2024.
* `NSE:RELIANCE-EQ` — 1:1 bonus, late Oct 2024.

```python
import pandas as pd
df = pd.read_parquet("data/raw/fyers/1D/NSE_NESTLEIND-EQ.parquet")
print(df[(df.date > "2023-12-27") & (df.date < "2024-01-12")])
```
Close ≈ 10× lower after the event ⇒ **unadjusted**; continuous ⇒ split-adjusted. Then record the result with
`ParquetStore.write(..., adjustment_status="adjusted"|"unadjusted")`. If unadjusted we must build our own adjustment
from an NSE corporate-actions source before any return calculation (planned, M2 prerequisite).

## 2b. Corporate-action methodology (M3)
Two price views, dividends as cash, guarded demergers/delistings, lineage-checked symbol changes, coverage-based blocking: see
`docs/CORPORATE_ACTIONS_DESIGN.md`. Implemented and tested on synthetic fixtures only; no real feed or FYERS data exists yet.

## 2c. TejHQ source (no broker)
Raw, exchange-identical prices but an incomplete corporate-action feed (demergers, some bonus ratios, rights/buybacks): see
`docs/TEJHQ_EVALUATION.md` and `docs/evidence/tejhq_sample_audit.md`. Data stays UNVERIFIED until the gate passes.

## 3. Window limits
Standard plan: 5 years of daily candles, the window moves forward each year (so "5 years" ≠ fixed start date).
Five years includes the 2020–21 recovery and mostly a bull market — **one regime**. Regime analysis in M3 will say
so explicitly; Prime (25+ years) would give materially better validation power.

## 4. Calendar
No holiday calendar is bundled (nothing authoritative to copy from). Missing-session detection uses the benchmark
index's dates as the reference calendar. A day missing from both the index and a stock cannot be detected.

## 5. Incomplete candles
The still-forming session candle is dropped until 15:45 IST (15:30 close + 15 min). Backtests must use only completed
candles; signals on day *t* execute at day *t+1* (enforced in M2).
