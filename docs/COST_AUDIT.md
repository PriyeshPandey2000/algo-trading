# Transaction-cost audit (2026-12-01)

Scope: NSE cash-equity **delivery** (and same-day reclassified intraday) for a FYERS Standard account.
Method: primary documents only where obtainable. Every document used is archived with SHA-256 in
`docs/evidence/cost_sources/` (verified by a test). `config/costs/india_equity.yaml` encodes each rate as a dated period with its source,
status and ambiguity. **The schedule is NOT fully verified** - see "Unresolved" - and the code refuses to call it verified while any
used period is pending, extrapolated or an open issue (`CostModel.overall_status()`, strict mode, report banner).

Status legend: `official` = issuer's own document/site; `secondary` = non-primary only; `broker` = broker's published schedule; `pending` = not verified.

## Findings per charge
| Charge | Rate and basis | Side | Effective (inclusive) | Primary source | Status | Ambiguity |
|---|---|---|---|---|---|---|
| **STT, delivery** | 0.1% of value (VWAP-based) | buy: purchaser; sell: seller | 1-Jun-2016 .. now, unchanged | NSE/FATAX/32385 (16-May-2016), /56235 (1-Apr-2023), /63809 (9-Sep-2024), /73524 (31-Mar-2026, quotes Finance Act 2026: "0.1 per cent (No Change)"); NSE page updated 17-Apr-2026 | official (NSE circulars quoting the Finance Acts) | Statute text (Finance (No.2) Act 2004 s.98) not read: Income Tax Dept site blocks automated access. 2018-2020 STT circulars unreadable/unread. |
| STT, intraday (non-delivery) | 0.025% | seller only | same | same circulars | official | same |
| **NSE transaction charge** | per lakh traded value, each side. **3.25** to 31-Dec-2020; **3.45** 1-Jan-2021..31-Mar-2023; **3.25** 1-Apr-2023..30-Sep-2024; **2.97** flat 1-Oct-2024..28-Feb-2026; **3.0699** (=Rs306.99/crore) from 1-Mar-2026 | both | as listed | NSE/FA/46730 (18-Dec-2020), /56129 (24-Mar-2023), /64232 (27-Sep-2024), /73061 (27-Feb-2026) | official | Until Sep-2024 charges were **slab-based on the member's monthly turnover** (top slab used here = conservative). COVID concession (Rs2.75/lakh, FA/45147, 46225, 47844, 49796, 51855) excluded Nifty 50/Next 50 constituents *as at the time*; a stock in today's Nifty 100 that was outside it then may have qualified, so cost may be overstated. Start of the 3.25 rate not stated. **NB:** the 2026 circular cites the 2024 circular as FA/64323; the circular is numbered FA/64232. |
| **NSE IPFT contribution** | per crore traded value, each side. **Rs0.01** to 31-Mar-2023; **Rs10** 1-Apr-2023..28-Feb-2026; **Rs0.01** from 1-Mar-2026 | both | as listed | NSE/FA/56129 (recalibration), /73061 ('existing' Rs10; roll-back) | official | Start of the Rs0.01 rate not stated. Combined outflow with the transaction charge is Rs307/crore from 1-Oct-2024 to 28-Feb-2026 and unchanged on 1-Mar-2026 (tested). |
| **SEBI turnover fee** | Rs10 per crore (0.00010%) on all purchases and sales of non-debt securities; **Rs5/crore** 1-Jun-2020..31-Mar-2021 (statutory 50% concession) | both | 1-Apr-2019 .. | SEBI gazettes SEBI/L.A.D.-N.R.O./G.N./2019/03 (22-Mar-2019) and SEBI/LAD-NRO/GN/2020/011 (8-May-2020), read as reproduced in NSE/FA/40632 and FA/44514 | official for 2019-04-01..2021-03-31; **2021-04-01..2026-01-06 INFERRED** (open issue); **from 2026-01-07 PENDING** | The SEBI (Stock Brokers) Regulations, 2026 (SEBI/LAD-NRO/GN/2026/291, 7-Jan-2026) repealed the 1992 regulations holding this schedule. The restated schedule was not found/read. Whether brokers passed the 50% concession to clients is unknown. |
| **Stamp duty** | 0.015% of buy value (delivery); 0.003% (non-delivery) | buyer only | 1-Jul-2020 .. | PIB 30-Jun-2020 (in force 1-Jul-2020 per notifications of 30-Mar-2020); Finance Act 2019 Article 56A and s.9A; NSE page (updated 3-Oct-2023) | official (effective date, NSE page); rates also from the Act text | Act text read on a third-party host (official gazette copy not retrieved). Before 1-Jul-2020 stamp duty was state-specific: not modelled (flagged if used). |
| **GST** | 18% (CGST 9% + SGST 9% / IGST 18%) on brokerage, exchange charges, IPFT, DP charge, and **on the SEBI fee only from 18-Jul-2022** | - | 1-Jul-2017 (services); 18-Jul-2022 (SEBI fee) | GST Council consolidated Notification 11/2017-Central Tax (Rate) heading 9971 (CGST 9%, to 1-Apr-2019); SEBI circular SEBI/HO/GSD/TAD/CIR/P/2022/0097 (18-Jul-2022) | official, **open issue** | SGST/IGST notifications and amendments to 9971 after 1-Apr-2019 not read. IPFT GST treatment unconfirmed (FYERS includes it, Zerodha does not; negligible). |
| **DP (depository) charge** | Rs12.5 per scrip per delivery sale = CDSL Rs3.50 + FYERS Rs9, then 18% GST | sell only | 1-Oct-2024 .. | CDSL tariff page (flat Rs3.50 w.e.f. 1-Oct-2024); FYERS charges page for the broker part | broker (CDSL part official) | FYERS fee is broker-specific, unconfirmed without an account. Before 1-Oct-2024 CDSL used a monthly-bill slab (Rs3.25-5.00 from 1-Jun-2024; earlier not obtained) and FYERS's historical fee is unknown: not modelled (flagged). |
| **Brokerage** | FYERS Standard: lower of Rs20 or 0.3% (delivery) / 0.03% (intraday) per executed order | both | undated page | FYERS charges/pricing pages | broker | No account yet; plan, negotiated rates and pricing history unconfirmed. Broker charges are NOT assumed equal to exchange levies. |
| **NSE Clearing (NCL) charge** | assumed 0 | - | - | none found | **PENDING** | FYERS lists 0 and Zerodha lists none, but no NCL primary document stating a cash-delivery clearing charge was found. |

## Other charges considered
* **Capital-gains tax** (short-term rate changed on 23-Jul-2024) and **dividend TDS**: not transaction charges; **not modelled**; disclosed in every report.
* Demat AMC, account opening: Rs0 per FYERS page (broker, unverified).
* Margin pledge, MTF, call-and-trade, physical delivery, OFS: not applicable to this strategy.

## Modes
* `costs.mode: current` (default, **forward-looking**): the schedule in force on `costs.as_of` (2026-12-01) is applied to every trade date, because future trading will pay today's costs. Reports say "FORWARD-LOOKING". It is a stress assumption, never historical truth.
* `costs.mode: historical`: each trade uses the rate in force on its own date; dates outside any confirmed period are flagged EXTRAPOLATED; `strict: true` refuses them.

## Unresolved (blocking a "fully verified" claim)
1. SEBI turnover fee under the SEBI (Stock Brokers) Regulations, 2026 (and confirmation of no change 2021-2026).
2. NSE Clearing equity-delivery clearing charge.
3. GST: SGST/IGST notifications and post-2019 amendments to heading 9971; IPFT treatment.
4. STT statute text (blocked site) and the unread 2018-2020 STT circulars.
5. Gazette copies of the stamp-duty notifications.
6. FYERS brokerage/DP plan and history (needs an account).
7. Slab/concession effects before Oct-2024 (cost overstated if anything).
8. Pre-Jul-2020 stamp duty, pre-Oct-2024 DP charges.
