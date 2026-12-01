# Demerger review (7 events) and the TVS Motor "bonus"

Reviewed 2026-12-01 against issuer filings to NSE/BSE and NSE-hosted documents. Machine-readable table: `docs/evidence/demerger_review.csv`.
Nothing was filled from memory or from news articles: a value is listed only if it appears in a document named below. Exchange circulars for
the ex-dates themselves were not obtainable (NSE/BSE circular search is not scriptable), so **ex-date = record date (or the previous session if the
record date is a holiday or the T+2 era) is derived, then checked against the price step in the official NSE bhavcopy**; it is not read from a circular.

## 1. Table

| Parent (NSE) | Child (NSE) | Record date | Ex-date | Entitlement | Parent / child cost % | Observed ex-day close ratio (NSE bhavcopy) | Status |
|---|---|---|---|---|---|---|---|
| MOTHERSON (was MOTHERSUMI) | MSUMI | 2022-01-17 | 2022-01-14 | 1:1 | 89.47 / 10.53 | 0.790 | **BLOCKED**: same composite scheme also merges SAMIL into MSSL (51:10, Record Date 2 = 2022-01-25); no merger record in the vendor feed |
| RELIANCE | JIOFIN | 2023-07-20 | 2023-07-20 | 1:1 | 95.32 / 4.68 | 0.922 | inputs verified |
| ITC | ITCHOTELS | 2025-01-06 | 2025-01-06 | 1 child per 10 ITC | 86.49 / 13.51 | 0.919 | inputs verified |
| SIEMENS | ENRIN | 2025-04-07 | 2025-04-07 | 1:1 | 76.18 / 23.82 | 0.571 | inputs verified |
| TMPV (was TATAMOTORS) | TMCV | 2025-10-14 | 2025-10-14 | 1:1 | 68.85 / 31.15 | 0.599 | inputs verified |
| HINDUNILVR | KWIL | 2025-12-05 | 2025-12-05 | 1:1 | 98.09 / 1.91 | 0.950 | inputs verified |
| VEDL | VAML, VEDPOWER, VOGL, VISL | 2026-05-01 | 2026-04-30 (1 May is a market holiday) | 1:1 **for each** of 4 | 52.34 / 7.15, 12.23, 21.49, 6.79 | 0.351 | **BLOCKED**: 4 children not representable in the action model; a separate Vedanta Real Estate demerger was only board-approved on 2026-07-30 (no record/effective date, see section 5) |

"Inputs verified" = ratio, record date and cost split are in the issuer's own filing. Child symbols come from the NSE bhavcopy (ISIN to ticker). Only
four child ISINs (JIOFIN, MSUMI, KWIL, VEDPOWER) were found in an official document; ENRIN, ITCHOTELS, TMCV, VAML, VOGL and VISL are bhavcopy-observed.

### Source documents (all read in full where quoted)
| Event | Document | Date |
|---|---|---|
| Motherson | MSSL letter to NSE/BSE, "Apportionment of Cost of Acquisition" (nsearchives.nseindia.com/corporate/MOTHERSUMI_12012022165105_Disclosure.pdf); MSSL allotment disclosure (.../MOTHERSUMI_28012022194753_Disclosure_Allotment.pdf); MSWIL Information Memorandum (nsearchives.nseindia.com/corporates/offerdocument/scheme/IM_MSUMI.pdf) for Record Dates 1 and 2 | 2022-01-12, 2022-01-28, 2022-03-17 |
| Reliance | RIL letter to BSE/NSE (ril.com/sites/default/files/2023-08/SEIntimation_ApportionmentofCost_0.pdf); NSE circular NSE/CML/64775 (JFSL ISIN) | 2023-07-19; 2024-10-28 |
| ITC | ITC letter, Record Date (itcportal.com ... Demerger of the Hotels Business - Record Date.pdf); ITC letter, Apportionment (Revised) | 2024-12-18; 2025-01-28 |
| Siemens | Siemens letter Record Date (nsearchives.nseindia.com/corporate/SiemensRaj_25032025213901_SEdisclosureRecordDate25032025.pdf); Siemens letter, Apportionment (assets.new.siemens.com ... 3--guidance-on-cost-of-apportionment.pdf) | 2025-03-25; 2025-04-14 |
| Tata Motors | TMPV letters to BSE/NSE, Sc no. 18799 (allotment 1:1) and 18821 (apportionment) (bseindia.com/xml-data/corpfiling/AttachHis/a286f58b-... and bece4d69-...) | 2025-10-15; 2025-11-12 |
| HUL | HUL letter, Cost of Acquisition (nsearchives.nseindia.com/corporate/HINDUNILVR_13122025214953_SEIntimationCostofAcquisitionFinalsigned.pdf); NCLT final order via NSE (HINDUNILVR_11112025175242_Final_Order_SE_Intimation_signed.pdf); KWIL Information Memorandum (nsearchives.nseindia.com/corporates/offerdocument/scheme/IM_KWIL.pdf) | 2025-12-13; 2025-11-11; 2026-02-09 |
| Vedanta | Vedanta letter VEDL/Sec./SE/26-27/36 (bseindia.com/xml-data/corpfiling/AttachHis/b69cb51e-de8c-4581-8922-f6cdce823248.pdf); Vedanta Power Information Memorandum (vedantalimited.com ... Information-Memorandum-of-Vedanta-Power.pdf) | 2026-05-16; 2026-06-09 |

## 2. Important finding: cost-basis fraction is NOT a price-adjustment factor

`docs/CORPORATE_ACTIONS_DESIGN.md` and `CorporateAction.price_factor` use `parent_cost_fraction` to scale the parent's pre-ex prices. These filings
are **tax cost allocations** (net book value of the demerged undertaking over net worth, s.49(2C)), not market values. On the ex-date the market price fell
by a very different amount. Scaling history by the cost fraction would therefore leave an artificial jump on the ex-date (observed close ratio over cost fraction,
which includes that day's ordinary move): Vedanta -33%, Siemens -25%, Tata -13%, Motherson -12%, ITC +6%, Reliance -3%, HUL -3%.

This does not corrupt a trade today because the guard never holds through a demerger, but it would distort SMA/ATR/breakout indicators for the
look-back window after the event. **Decision needed, not taken:** (a) keep the whole event window blocked (current behaviour, 100-day contamination);
or (b) add a separate, explicitly labelled market-implied factor (ex-date open or close over previous close) for SIGNAL history only, keeping the cost
fraction for ledger cost-basis allocation, which is what it legitimately is. Until then the cost fractions above are recorded but **not wired into the pipeline**.

## 3. TVS Motor 2025-08-25 "bonus": resolved, it is not an equity bonus

TVS Motor letter to NSE/BSE of 2025-08-12: the scheme allots "6% Cumulative Non-Convertible Redeemable Preference Shares (NCRPS) ... by way of bonus";
"each equity share ... as on the Record Date [25 August 2025] will be allotted 4 fully paid up bonus NCRPS having face value of INR 10 each".
Letter of 2026-08-11 (hosted on nsearchives.nseindia.com): 190,03,48,456 NCRPS, listed 10 March 2026, redemption 1 September 2026 at Rs10 plus 6% coupon.
So the "4:1" is 4 NCRPS (face Rs40) per equity share, not 4 equity shares: the equity share count and price basis do not change, and the NSE bhavcopy shows no
step on 2025-08-25 (close 3284.7 vs previous close 3294.6, ratio 0.997). The vendor row has no equity ratio because there is none.
Implemented: a bonus whose subject names NCRPS/preference shares is no longer an INCOMPLETE equity bonus; it is reported as unmodelled `bonus_preference`.
Residual (small, unmodelled): holders received an instrument worth about Rs40 face (about 1.2% of the share price) plus 6% coupon; it is not credited in the ledger.

## 4. Unresolved corporate actions
* MOTHERSON 2022: merger leg of the composite scheme (record date 2022-01-25) is absent from the vendor feed.
* VEDL 2026: multi-child demerger not representable in the action model (handled as ONE event by the event policy).
* Price-factor policy for all seven demergers (section 2).
* Child ISINs for ENRIN, ITCHOTELS, TMCV, VAML, VOGL, VISL not tied to an issuer document.
* From earlier audit: 13 rights/buyback/merger/other rows (none with a >5% price effect), ADANIPOWER BE-series hole (policy: not filled, blocked), 29 unexplained >15% moves
  (mostly Adani group, 2023-2024) awaiting review, no attested completeness for any symbol.

## 5. Event-feed check (2026-12-01)
All seven demergers are in the converted feed (`data/reference/tejhq_actions.csv`) as `DEMERGER` with the symbol and ex-date above and **no**
cost fraction (so none is price-adjusted); the event policy turns each into a window (`event_windows.csv`).
* **Siemens 2025-04-07**: in the feed. Record date and 1:1 ratio are in Siemens' letter of 2025-03-25; the bhavcopy shows the price step on that date.
* **Vedanta 2026-04-30**: in the feed as one event (record date 2026-05-01 is a market holiday; the price step is on 04-30 in the bhavcopy). The four
  children are not modelled (the policy does not need them: the parent history is reset and the children are separate symbols).
  Vedanta's later *Real Estate* demerger into Vedanta Property Platforms (letter VEDL/Sec./SE/26-27/80, 2026-07-30; turnover 0.001% of Vedanta) is a
  **board-approved draft scheme only**: subject to approvals, no record or effective date. It is therefore **not** an event and is not in the feed.
* **Motherson / SAMIL**: the feed has the demerger (2022-01-14) only. The merger leg is official (MSSL letters of 2022-01-12 and 2022-01-28 and the
  MSWIL Information Memorandum: Record Date 2 = 2022-01-25, 51 MSSL shares per 10 SAMIL shares, SAMIL's 33.43% stake in MSSL cancelled, share count
  315.79 cr to 451.76 cr). It is a **share issue for an acquisition, not a split/bonus**: there is no mechanical price break (bhavcopy closes
  176.10, 174.15, 176.75 around 2022-01-25..28), so no price adjustment and no event is invented. The symbol was renamed MOTHERSUMI to MOTHERSON on
  2022-06-09 (same ISIN; lineage verified). The company's size and business mix did change; the strategy uses price/volume only.
* **Not evidenced**: a vendor VEDL cash dividend on 2022-03-09 has no amount (`INCOMPLETE_ACTION`, blocked; unresolved).
