# FYERS requirements, limits and open questions

Researched 2026-12-01 from official FYERS pages (listed per row) and from the real
`fyers-apiv3==3.3.0` SDK (installed and introspected). Forum/staff replies are marked and are
**not** regulation text. Re-verify before any live phase: FYERS pages changed as recently as 14 Oct 2026.

## Verified (official docs / SDK)

| Topic | Fact | Source |
|---|---|---|
| Static IP | "Orders will only be accepted from a registered App ID mapped to a whitelisted static IP address." Effective 1 Apr 2026. | [FYERS notice](https://fyers.in/notice-board/new-sebi-framework-for-retail-algo-trading-from-april-01-2026) |
| Daily 2FA | 2FA once every trading day; continuous refresh-token sessions no longer supported. | same |
| Order rate | Max 10 orders/second (placement, SL, targets, modifications). Market orders auto-converted to MPP. | same + order guide |
| Third-party | External platforms must be empanelled and hosted in broker infrastructure. | same |
| Token expiry | Access tokens expire daily at 06:30 IST. | [auth docs](https://fyers.in/api-docs/v3/api/authentication/) |
| Login flow | `generate-authcode` (GET) → `auth_code` → `validate-authcode` (POST `{grant_type, appIdHash, code}`); `appIdHash = sha256("app_id:secret")` (SDK source confirms the colon). | auth docs + SDK |
| Data API limits | Standard (free): 5/s, 50/min, 5,000/day. Prime: 10/s, 500/min, 500,000/day. **>3 per-minute breaches in a day ⇒ blocked for the rest of the day.** Error `-429` (and `-360` for Standard plan). Effective 16 Oct 2026. | [plans & limits](https://fyers.in/api-docs/v3/getting-started/plans-and-limits/) |
| Txn/User API limits | Standard 10/s, 200/min, 100,000/day. | same |
| History range | Daily: Standard last 5 years, Prime 25+. Intraday: Standard 1 year, Prime 5+. Seconds: Prime only (30 days). | same + [history API](https://fyers.in/api-docs/v3/api/market-data/historical-data/) |
| History per request | Daily/weekly/monthly: ≤366 days. Intraday minutes: ≤100 days. | history guide |
| History payload | `fyers.history(data={symbol, resolution:"1D", date_format:"1", range_from:"yyyy-mm-dd", range_to, [cont_flag, oi_flag]})`; candle = `[epoch, o, h, l, c, v]`. App needs the "Market Data" permission. | history API + SDK |
| Quotes | 50 symbols/request on Standard (1,000 on Prime via `quotes_v2`). | plans & limits |
| WebSockets | Data socket 100 symbols (Standard) / 5,000 (Prime), counted per user across connections. Order socket `wss://socket.fyers.in/trade/v3`. SDK classes `FyersDataSocket`, `FyersOrderSocket`. | WS docs + SDK |
| Symbols | `NSE:SBIN-EQ`; index `NSE:NIFTY50-INDEX` (**confirmed in live `NSE_CM.csv`**, not in the docs). Symbol master: `https://public.fyers.in/sym_details/NSE_CM.csv`. | symbol master + live file |
| Errors | -8 expired, -15/-16/-17 invalid token, -50 params, -300 symbol, -352 app id, -360/-429 rate limit. Same code can mean several things — message always kept. | [error codes](https://fyers.in/api-docs/v3/api/appendix/common-api-error-codes/) |
| Cost | API on Standard plan is free. Prime is a paid subscription; price not found on the pages read. | plans page |
| SDK | `fyers-apiv3` 3.3.0 on PyPI. **Pins** `requests==2.31.0`, `aiohttp==3.9.3`, `websocket-client==1.6.1`, `setuptools==68.0.0`, and the legacy `asyncio==3.4.3`. Installs cleanly on Python 3.12. Hence it is an optional extra. | PyPI + install |
| SDK logging | `FyersModel` writes `fyersApi.log` and **`fyersRequests.log` (DEBUG)** to the working directory unless `log_path` is set. We always set it to a private (0700) git-ignored dir. | SDK source |

## Unconfirmed / needs a decision (do not assume)

1. **Price adjustment.** FYERS docs say nothing. A staff reply says history is "already adjusted"; users report unadjusted candles for some symbols; dividends/demergers unaddressed. → data stored `adjustment_status="unverified"`; see `DATA_LIMITATIONS.md`.
2. **Number of static IPs / sharing.** Official notice gives no count. Staff replies: one app ↔ one IP, shared IPs not allowed; a third-party blog says family sharing is allowed. Contradictory → ask FYERS support before live.
3. **Personal algo registration threshold.** A staff reply says "<10 OPS: no registration, just whitelist static IP; >10 OPS: register with each exchange." The wording is ambiguous and is not the regulation. Read the SEBI/NSE circular before live.
4. **Hosting.** Staff: a local machine needs an ISP static IP, or cloud with static IP. Home-Mac use with a dynamic IP is **not** viable for orders. Data/history needs no static IP.
5. **`no_data` status string** for empty history is handled defensively; not documented on pages read.
6. **Whether `range_to` is inclusive.** Chunks share a boundary day and are de-duplicated.
7. **Post-March-2026 NSE transaction charge** (NSE revised on 1 Mar 2026). FYERS page shows 0.0030699%; no revision date. Verify before the cost model is trusted (M2).
8. **Which plan you have** (Standard vs Prime) — affects history depth and symbol limits.

## Design consequences

* Client throttles to 80% of published limits (4/s, 40/min, 4000/day on Standard); daily count persisted across runs; one long back-off then abort on `-429` (never hammer — risk of day-long block).
* A 5-year, 51-symbol initial load ≈ 357 requests ≈ 9 min on Standard; incremental runs ≈ 1 request/symbol.
* Auth is semi-manual daily by design. We do not automate 2FA.
* Live trading needs: static IP, a registered App ID, order permissions, ≤10 OPS — none are requested or enabled in this project phase.
