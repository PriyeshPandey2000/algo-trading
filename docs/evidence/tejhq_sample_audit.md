# TejHQ sample audit

Dataset revision `206d8d0e869f3e136ebad03aab7de05e25287207`; run 2026-12-01 16:10 IST. Aggregate statistics only (vendor data is not redistributable and is not included).

## 1. TejHQ raw vs official NSE bhavcopy (full market, every row)

Dates compared: **13**; clean (identical rows and values): **13**; total NSE rows checked: 27825; field mismatches: 0; rows only in one source: 0.

| date | official | rows | only NSE | only Tej | OHLC/prev/vol mismatches |
|---|---|---|---|---|---|
| 2018-03-14 | legacy | 1632 | 0 | 0 | 0 |
| 2020-03-23 | legacy | 1657 | 0 | 0 | 0 |
| 2021-06-15 | legacy | 1774 | 0 | 0 | 0 |
| 2022-06-15 | legacy | 1931 | 0 | 0 | 0 |
| 2023-12-29 | legacy | 2118 | 0 | 0 | 0 |
| 2024-01-04 | cmts | 2126 | 0 | 0 | 0 |
| 2024-01-05 | cmts | 2127 | 0 | 0 | 0 |
| 2024-01-08 | cmts | 2146 | 0 | 0 | 0 |
| 2024-10-25 | cmts | 2242 | 0 | 0 | 0 |
| 2024-10-28 | cmts | 2272 | 0 | 0 | 0 |
| 2025-08-07 | cmts | 2403 | 0 | 0 | 0 |
| 2025-08-08 | cmts | 2402 | 0 | 0 | 0 |
| 2026-11-27 | cmts | 2995 | 0 | 0 | 0 |

## 2. Session completeness

- TejHQ market-wide sessions in the window: 1241 (2021-11-30 .. 2026-11-30).
- Official NSE index calendar cached for the window: 1241 sessions (COMPLETE).
- Index sessions missing from TejHQ: 0 []
- TejHQ sessions absent from the (cached) index calendar: 0 (meaningful only when the index cache is complete)
- Thin days (fewer than 50% of the usual number of symbols traded): 0 []
- Sample symbols with any missing official-calendar session: 1 of 60 (worst missing ratio 10.72%).

## 3. Corporate actions (sample, in window)

- Modelled actions: 477 (27 split/bonus, 443 dividends, 7 demergers); incomplete records: 8; unmodelled (rights/buyback/merger/other): 14.
- Split/bonus factor vs observed ex-date price move: {'CONSISTENT': 24, 'INCONSISTENT': 1}.
- Bonus ratio convention (num=bonus, den=held) vs reverse across ALL NSE bonuses since 2016: {'num_is_bonus_den_is_held': 198, 'reverse': 11}.
- Large (>15%) one-day moves in the sample: 59; of which without any action within 4 days and not a long-halt gap: 29.
- Unmodelled actions with a visible price effect (>5%): 0 of 14.
- Ticker-reuse suspects (ISIN change after >30-day gap): 0.
- Series gaps (EQ history holes while trading in BE/BZ; NOT filled, periods blocked in the derived coverage): 2 (NSE:ADANIPOWER-EQ BE 2022-08-25..2024-03-15 (133), NSE:JIOFIN-EQ BE 2023-08-21..2023-09-01 (10)).
- Symbol lineage links: 6 (6 verified continuous).

Inconsistent split/bonus checks:
- NSE:ADANIPOWER-EQ 2025-09-22 SPLIT: observed 0.2400 vs expected 0.2000; |ln err| 0.182 vs tol 0.090

Unexplained large moves (review):
- NSE:ADANIENT-EQ 2023-01-27 -18.5%
- NSE:ADANIENT-EQ 2023-02-01 -28.2%
- NSE:ADANIENT-EQ 2023-02-02 -26.7%
- NSE:ADANIENT-EQ 2023-02-08 +20.0%
- NSE:ADANIENT-EQ 2023-03-03 +16.9%
- NSE:ADANIENT-EQ 2023-05-22 +18.9%
- NSE:ADANIENT-EQ 2023-12-05 +16.9%
- NSE:ADANIENT-EQ 2024-06-04 -19.3%
- NSE:ADANIENT-EQ 2024-11-21 -22.6%
- NSE:ADANIPORTS-EQ 2023-01-27 -16.3%
- NSE:ADANIPORTS-EQ 2023-02-01 -19.2%
- NSE:ADANIPORTS-EQ 2023-12-05 +15.3%
- NSE:ADANIPORTS-EQ 2024-06-04 -21.1%
- NSE:ADANIPOWER-EQ 2023-12-05 +15.8%
- NSE:ADANIPOWER-EQ 2024-06-03 +15.7%
- NSE:ADANIPOWER-EQ 2024-06-04 -17.3%
- NSE:ADANIPOWER-EQ 2024-11-27 +19.5%
- NSE:ADANIPOWER-EQ 2025-01-14 +19.4%
- NSE:BEL-EQ 2024-06-04 -19.8%
- NSE:BSE-EQ 2022-03-10 +18.6%
- NSE:BSE-EQ 2024-09-16 +18.2%
- NSE:BSE-EQ 2024-09-18 +16.9%
- NSE:BSE-EQ 2025-03-28 +17.0%
- NSE:ETERNAL-EQ 2022-01-24 -19.6%
- NSE:ETERNAL-EQ 2022-08-02 +20.0%

Incomplete action records (blocked around the event):
- NSE:HINDUNILVR-EQ 2025-12-05 DEMERGER: DEMERGER NSE:HINDUNILVR-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:HINDUNILVR-EQ 2025-12-05: child_symbol missing
- NSE:ITC-EQ 2025-01-06 DEMERGER: DEMERGER NSE:ITC-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:ITC-EQ 2025-01-06: child_symbol missing
- NSE:MOTHERSON-EQ 2022-01-14 DEMERGER: DEMERGER NSE:MOTHERSON-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:MOTHERSON-EQ 2022-01-14: child_symbol missing
- NSE:RELIANCE-EQ 2023-07-20 DEMERGER: DEMERGER NSE:RELIANCE-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:RELIANCE-EQ 2023-07-20: child_symbol missing
- NSE:SIEMENS-EQ 2025-04-07 DEMERGER: DEMERGER NSE:SIEMENS-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:SIEMENS-EQ 2025-04-07: child_symbol missing
- NSE:TMPV-EQ 2025-10-14 DEMERGER: DEMERGER NSE:TMPV-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:TMPV-EQ 2025-10-14: child_symbol missing
- NSE:VEDL-EQ 2022-03-09 CASH_DIVIDEND: CASH_DIVIDEND NSE:VEDL-EQ 2022-03-09: amount missing
- NSE:VEDL-EQ 2026-04-30 DEMERGER: DEMERGER NSE:VEDL-EQ: documented parent_cost_fraction in (0,1) required; DEMERGER NSE:VEDL-EQ 2026-04-30: child_symbol missing

## 4. Nestle / Reliance adjustment check

- On the RAW stored TejHQ series: **UNADJUSTED** (expected: the vendor's OHLC is unadjusted).
- On our pipeline's EXEC views: **ADJUSTED**
- NSE:NESTLEIND-EQ 2024-01-05: **ADJUSTED** (close ratio 0.983 ~ 1: continuous across ex-date); independent reference: n/a
- NSE:RELIANCE-EQ 2024-10-28: **ADJUSTED** (close ratio 1.005 ~ 1: continuous across ex-date); independent reference: stored prev close 1327.85 ~ exchange-adjusted ref 1327.85 (ADJUSTED)

## 5. Data-integrity gate

- As configured (`config/corporate_actions/coverage.csv` is empty): **UNVERIFIED**. Reasons: ["60 symbol(s) blocked for incomplete corporate-action coverage: ['NSE:ADANIENT-EQ', 'NSE:ADANIPORTS-EQ', 'NSE:ADANIPOWER-EQ', 'NSE:APOLLOHOSP-EQ', 'NSE:ASIANPAINT-EQ', 'NSE:AXISBANK-EQ', 'NSE:BAJAJ-AUTO-EQ', 'NSE:BAJAJFINSV-EQ', 'NSE:BAJFINANCE-EQ', 'NSE:BEL-EQ', 'NSE:BHARTIARTL-EQ', 'NSE:BSE-EQ', 'NSE:CANBK-EQ', 'NSE:CIPLA-EQ', 'NSE:COALINDIA-EQ'] ...", 'NSE:ADANIENT-EQ 2021-11-30..2026-11-30 NO_COVERAGE: no attestation that the corporate-action record set is complete for this period']
- What-if, adopting the DERIVED coverage evidence (tejhq_coverage_generated.csv, contamination window 100 days): **UNVERIFIED**; blocked symbol-periods: 44 across 18 symbols.
- The derived coverage is evidence from a price-consistency audit, not an exchange attestation, so it is NOT placed in `config/`. Adopting it is a human decision.
  - blocked: NSE:ADANIENT-EQ 2023-01-27..2023-08-30 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIENT-EQ 2023-12-05..2024-03-14 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIENT-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIENT-EQ 2024-11-21..2025-03-01 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPORTS-EQ 2023-01-27..2023-05-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPORTS-EQ 2023-12-05..2024-03-14 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPORTS-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPOWER-EQ 2022-08-25..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPOWER-EQ 2024-11-27..2025-04-24 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ADANIPOWER-EQ 2025-09-22..2025-12-31 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:BEL-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:BSE-EQ 2022-03-10..2022-06-18 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:BSE-EQ 2024-09-16..2024-12-27 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:BSE-EQ 2025-03-28..2025-07-06 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ETERNAL-EQ 2022-01-24..2022-05-04 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ETERNAL-EQ 2022-08-02..2022-11-10 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:HAL-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:HINDUNILVR-EQ 2025-12-04..2026-03-15 INCOMPLETE_ACTION: DEMERGER NSE:HINDUNILVR-EQ: documented parent_cost_fraction in (0,1) required
  - blocked: NSE:HINDUNILVR-EQ 2025-12-04..2026-03-15 INCOMPLETE_ACTION: DEMERGER NSE:HINDUNILVR-EQ 2025-12-05: child_symbol missing
  - blocked: NSE:HINDUNILVR-EQ 2025-12-05..2026-03-15 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ITC-EQ 2025-01-05..2025-04-16 INCOMPLETE_ACTION: DEMERGER NSE:ITC-EQ: documented parent_cost_fraction in (0,1) required
  - blocked: NSE:ITC-EQ 2025-01-05..2025-04-16 INCOMPLETE_ACTION: DEMERGER NSE:ITC-EQ 2025-01-06: child_symbol missing
  - blocked: NSE:ITC-EQ 2025-01-06..2025-04-16 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:JIOFIN-EQ 2023-09-04..2023-12-10 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:MOTHERSON-EQ 2022-01-13..2022-04-24 INCOMPLETE_ACTION: DEMERGER NSE:MOTHERSON-EQ: documented parent_cost_fraction in (0,1) required
  - blocked: NSE:MOTHERSON-EQ 2022-01-13..2022-04-24 INCOMPLETE_ACTION: DEMERGER NSE:MOTHERSON-EQ 2022-01-14: child_symbol missing
  - blocked: NSE:MOTHERSON-EQ 2022-01-14..2022-04-24 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:NTPC-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:ONGC-EQ 2024-06-04..2024-09-12 PARTIAL_COVERAGE: no attestation that the corporate-action record set is complete for this period
  - blocked: NSE:RELIANCE-EQ 2023-07-19..2023-10-28 INCOMPLETE_ACTION: DEMERGER NSE:RELIANCE-EQ: documented parent_cost_fraction in (0,1) required
