# TejHQ as a free historical-data source: evaluation

Status: **evaluation + sample only. The data is UNVERIFIED** (the integrity gate has not passed). Nothing here is a trading result.
No broker account is needed or used; no order code exists in this repo.

## 1. What it is

* Dataset `tejhq/indian-markets` on Hugging Face (Parquet), also served by `api.tejhq.dev` (no key for prices/actions; 500 calls/day/IP).
* We pin one revision (`206d8d0e869f3e136ebad03aab7de05e25287207`, last trading date 2026-11-30) and record SHA-256 of every file
  we downloaded in `data/vendor/tejhq/SHA256SUMS.txt`. Bulk Parquet is the right path: the 500 calls/day cap makes per-symbol API calls impractical for a 100+ symbol, multi-year pull.
* Trees used: `nse/` (daily bhavcopy, 2016-), `actions/`, `symbol_history/`, `universe/`. `prices_adjusted/` is **not** used for trading
  (only an `adj_close` column; OHLC stay raw).

## 2. Findings

| Question | Finding |
|---|---|
| Coverage | NSE cash market, all series, 2016 to 2026-11-30. Sample window 2021-11-30 to 2026-11-30 = 1,241 sessions. |
| Symbol format | Exchange ticker + `series` + `isin` (e.g. `RELIANCE`, `EQ`). We map to `NSE:<TICKER>-EQ` so the rest of the system is unchanged. |
| OHLCV | open, high, low, close, last, prev_close, volume, turnover, trades. |
| Price basis | **RAW, unadjusted.** OHLC equal the exchange bhavcopy to the paisa; Nestle 2024-01-05 and Reliance 2024-10-28 show the raw step. |
| Accuracy | Identical to official NSE bhavcopy (every row, every field) on 13 full-market dates, 27,825 rows, 0 mismatches. See `docs/evidence/tejhq_sample_audit.md`. |
| Corporate actions | Provided (`split`, `bonus`, `dividend`, `demerger`, `rights`, `buyback`, `merger`, `agm`). Gaps below. |
| Symbol history | ISIN-to-ticker intervals; renames (Zomato-Eternal, Tata Motors-TMPV, ...) recoverable. |
| Licence | Raw data **must not be redistributed or published**. `data/vendor/` is git-ignored and nothing from it is committed; only aggregate statistics are in `docs/evidence/`. |

## 3. Design (no change to engine, strategy, portfolio code)

```
data/vendor/tejhq (pinned, hashed)  ->  vendors/tejhq/provider.py  (HistoricalDataProvider: RAW EQ candles)
   -> existing HistoryDownloader + ParquetStore(provider="tejhq")   (status adjusted_by_us)
actions/ -> vendors/tejhq/actions.py -> CorporateAction records (+ explicit unmodelled/incomplete lists)
   -> existing adjustments pipeline (exec/signal views, dividends as cash, coverage/eligibility blocking, gate)
benchmark: official NSE index files (marketdata/nse_index.py), not the vendor.
independent check: official bhavcopy parsers (marketdata/nse_bhavcopy.py) + compare_day.
```

Conventions verified against price moves on all NSE bonuses since 2016 (198 vs 11 for the opposite reading): bonus `ratio_num` = new shares,
`ratio_den` = held; split uses face value from/to.

## 4. Discrepancies and limitations found

1. **Corporate actions are incomplete in exactly the cases that matter.**
   * Demergers carry no cost-basis fraction or child symbol (Motherson 2022, Reliance 2023-07-20, ITC 2025-01-06, Siemens 2025-04-07,
     TMPV 2025-10-14, HUL 2025-12-05, Vedanta 2026-04-30). They are loaded as INCOMPLETE and the symbol is blocked around each one.
   * A bonus with no ratio (TVS Motor 2025-08-25) cannot be applied.
   * Rights and buybacks are not scaled. 13 unmodelled actions in the sample; none shows a >5% price effect.
2. **Completeness is not attested.** NSE's action feed blocks scripted access, so "no action row" is not proof of "no action". Coverage
   evidence is *derived* from price consistency (`data/reference/tejhq_coverage_generated.csv`), kept out of `config/`, and the gate stays closed.
3. **Large unexplained moves** remain (e.g. Adani group Jan-Mar 2023, 20% circuit days): real market moves, but they block those periods under
   the conservative contamination window until a human reviews them. ADANIPOWER 2025-09-22 (5:1 split) closes +20% above the split-adjusted previous close (observed ratio 0.24 vs 0.20 expected). The raw rows
   equal the exchange file, so this is a market move on the ex-date (looks like an upper-circuit close), not a vendor fault; flagged for review.
4. **Same-day split+bonus** (Bajaj Finserv 2022, Bajaj Finance 2025) must be checked combined; per-record checks give false alarms (fixed).
5. **Official NSE index file quirk:** `ind_close_all_06042023.csv` and `ind_close_all_11042023.csv` carry day/month-swapped in-file dates
   (`04-06-2023`, `04-11-2023`). The parser uses the file-name date.
6. NSE bhavcopy `prev_close` is not adjusted on ex-dates; do not use it as an adjusted reference.
7. Survivorship: the vendor universe and our Nifty lists are not point-in-time (see `docs/DATA_LIMITATIONS.md`). Dividends are as published; no tax.
8. Pinned snapshot only; refreshing means a new revision, re-hash and re-audit.
9. **Series switches create holes in an EQ-only pull.** ADANIPOWER traded in series BE (trade-for-trade) from 2022-08-25 to 2024-03-15: 133 sessions missing
   from the EQ series (the other 57 sample symbols have none).    **Policy (decided):** series stay separate; the provider returns EQ only and the `NSE:<TICKER>-EQ` symbol preserves the series. BE rows are NOT merged and
   the 133 sessions are NOT filled. `audit_tejhq_sample.py` lists every non-EQ run (`data/reference/tejhq_audit/series_gaps.csv`; also JIOFIN BE
   2023-08-21..2023-09-01, its listing period) and the derived coverage excludes those periods plus the 100-day indicator look-back, so they stay blocked
   for execution research. A separate signal-history policy would need an explicit decision first.
10. NSE's CDN throttles bursts (HTTP 403); official downloads use few workers and a delay and are resumable.

## 5. Verdict

TejHQ raw prices are trustworthy (bit-identical to the exchange on every sampled row). Its **corporate-action feed is not good enough to
mark data VERIFIED**: demergers, some bonus ratios and rights/buybacks are missing, and completeness cannot be proven. Usable for research
runs that are explicitly labelled UNVERIFIED, with blocked periods excluded. To reach VERIFIED someone must supply attested completeness
(for example, hand-checking the blocked events against exchange circulars) and the gate then decides.

## 6. Reproduce

```
.venv/bin/python scripts/download_tejhq.py            # pinned bulk download + SHA-256 manifest
.venv/bin/python scripts/download_nse_official.py --bhavcopy 2024-01-05 2024-10-28 --index-range 2021-11-30 2026-11-30 --delay 1.5
.venv/bin/python scripts/sync_tejhq_sample.py          # sample into data/raw/tejhq/1D
.venv/bin/python scripts/audit_tejhq_sample.py         # writes docs/evidence/tejhq_sample_audit.md
.venv/bin/python scripts/verify_pipeline_adjustment.py # Nestle / Reliance on the pipeline's exec views
```
