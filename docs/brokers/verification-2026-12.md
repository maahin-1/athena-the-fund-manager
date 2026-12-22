# Broker verification, December 2026

Status: final for this branch (written 2026-12-22). The "Implements" parts below are read from the code only (the adapters under `src/athena/brokers/live/`). The "Checked against the published documentation" parts were filled on 2026-12-22 from public documentation pages only; "Differences found" counts differences between an adapter and what a page says, not defects proven on an account. No step of this report used a real account: no login, funds read or order was made by the writer of the code or by any test. No real order has been sent through any adapter. (A code comment in `angelone.py` records one earlier real Angel One login by the owner; it is not part of this verification.)

Date of the code read, the documentation read and the offline tests: 2026-12-22, branch `feat/broker-report`. "Fixed" in the table means a defect the offline suite found, or a difference the pages showed, was corrected in the adapter; it does not mean an adapter was run against an account. The last column is "none" for all five: no real-account test of any adapter exists.

## Summary

| Broker | Adapter | Documentation checked on | Differences found | Fixed | Offline tests (module + contract cases) | Real-account test |
|---|---|---|---|---|---|---|
| Angel One | `athena.brokers.live.angelone.AngelOneBroker` | 2026-12-22 (docs site could not be read; SDK and announcement page) | 0 | yes, see Defects | 29 + 61 | none |
| Zerodha | `athena.brokers.live.zerodha.ZerodhaBroker` | 2026-12-22 | 1 (finding 7) | yes, see Defects | 30 + 60 | none |
| Groww | `athena.brokers.live.groww.GrowwBroker` | 2026-12-22 | 1 (finding 4) | yes, see Defects | 36 + 60 | none |
| ICICI Direct | `athena.brokers.live.icici.IciciBroker` | 2026-12-22 | 1 (finding 3) | yes, see Defects | 36 + 63 | none |
| Upstox | `athena.brokers.live.upstox.UpstoxBroker` | 2026-12-22 | 2 (findings 5 and 6) | yes, see Defects | 36 + 62 | none |

## Angel One (key `angelone`)

### Implements

- Class: `AngelOneBroker` in module `athena.brokers.live.angelone`.
- Settings names: `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`; optional `ANGEL_PUBLIC_IP`, `ANGEL_MAC_ADDRESS`.
- Host: `https://apiconnect.angelone.in`.
- funds: GET `/rest/secure/angelbroking/user/v1/getRMS`
- holdings: GET `/rest/secure/angelbroking/portfolio/v1/getAllHolding`
- orders: GET `/rest/secure/angelbroking/order/v1/getOrderBook`
- place: POST `/rest/secure/angelbroking/order/v1/placeOrder`
- cancel: POST `/rest/secure/angelbroking/order/v1/cancelOrder` (the order's variety is read from the order book first; none known means nothing is sent)
- Order shape sent: variety NORMAL, order type LIMIT, product DELIVERY, duration DAY, price to two decimals, BUY or SELL, NSE or BSE, `ordertag` set.
- Status mapping: 18 mapped strings (15 open, complete, cancelled, rejected); any other status raises. An order is `filled` only when the broker says complete and the filled quantity equals the order quantity, else it raises.
- Client order id: used as the tag when 1 to 20 characters, else the first 20 characters of its SHA-256.
- Skips (before reading status or price): orders that are not DELIVERY, not LIMIT, or not on NSE or BSE.
- Time zone: update times carry no zone and are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): `angelone-scrip-master.json` (instrument file, refreshed once per India-time day) and the write-ahead ledger `angelone-orders.json`.
- Login and expiry: the token comes from the login helper `athena.brokers.angel_login` on first use and is kept in memory; the adapter has no expiry check of its own and raises what the broker answers. The sent headers include a public IP: `ANGEL_PUBLIC_IP` when set, otherwise this machine's local address. Nothing is refused when it is unset, and the code cannot know which address the broker has registered (decision BR3: not built; the rule itself is read in a later step).

### Checked against the published documentation

Every line below was read in public documentation on 2026-12-22, never against an account. The fetch tool summarises a page, so a line is only as exact as that summary. Angel One's own docs site is a JavaScript page that did not load (see the next heading), so most lines rest on the official SDK source and Angel One's own announcement page. Forum posts are labelled "forum" and are not documentation.

- matches the adapter: the five REST paths (`getRMS`, `getAllHolding`, `getOrderBook`, `placeOrder`, `cancelOrder`) are the routes in the official SDK (`angelone.py:41-45`); source: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py, read 2026-12-22 (SDK source, not the docs site).
- matches the adapter: the SDK sends `Content-type`, `Accept`, `X-ClientLocalIP`, `X-ClientPublicIP`, `X-MACAddress`, `X-PrivateKey`, `X-UserType` USER, `X-SourceID` WEB and `Authorization: Bearer <token>` (`angelone.py:157-159`); source: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py, read 2026-12-22.
- matches the adapter: cancel posts `{"variety", "orderid"}` (`angelone.py:272`) and place returns `data.orderid` (`angelone.py:261`); source: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py, read 2026-12-22.
- matches the adapter: the SDK README shows `generateSession` returning a JWT and a refresh token, and the SDK prefixes the JWT with "Bearer " (the adapter strips it, `angelone.py:144`); sources: https://github.com/angel-one/smartapi-python and the SDK source above, read 2026-12-22.
- matches the adapter: from 1 April 2026 API orders are accepted only from the registered primary static IP (a secondary may be added, the IP can change once per calendar week, one IP maps to one client); the adapter does not enforce this and says so (decision BR3, `angelone.py:155-159`); source: https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026, read 2026-12-22 (Angel One announcement page).
- matches the adapter: market and IOC orders are prohibited for algorithmic trading, and the adapter sends only LIMIT with duration DAY (`angelone.py:257`); source: https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026, read 2026-12-22.
- matches the adapter: the page gives a threshold of 10 orders per second per exchange or segment (no registration at or below it, an exchange registration id above it); the adapter has no limiter and makes no claim about the rate; source: https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026, read 2026-12-22.
- matches the adapter (forum, not documentation): an Angel One administrator announced that `ordertag` may be 20 characters from 15 November 2024 and that a longer one is refused with AB4008 (`angelone.py:49`); source: https://smartapi.angelone.in/smartapi/forum/post/17334, read 2026-12-22.
- not stated: the order-status strings. Neither the SDK nor the README lists them, and the docs page did not load (`angelone.py:55-58`); sources: https://github.com/angel-one/smartapi-python and https://smartapi.angelone.in/docs/Orders, read 2026-12-22.
- not stated: the response fields the adapter reads (`availablecash`, `holdings`, `averageprice`, `filledshares`, `updatetime`, `ordertag`, `variety`, `data` null when there are no orders): the SDK returns the raw answer and the docs page did not load; source: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py, read 2026-12-22.
- not stated: that a business refusal comes as HTTP 200 with `status` false (`angelone.py:166`). The SDK logs a `status` false answer and raises on an `error_type` body, but names no HTTP code; a forum thread shows `"success":false ... "AG8001"` for an invalid token, which is a forum report only; sources: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py and (forum) https://smartapi.angelone.in/smartapi/forum/topic/5254/important-updates-to-smartapi-in-compliance-with-sebi-guidelines, read 2026-12-22.
- not stated (in documentation): how long the token lasts. The announcement page says nothing about tokens; an administrator's forum posts say the token ends at 00:00 every day, and that the order APIs are limited to 10 per second (one forum post says 9); the adapter has no expiry check (`angelone.py:132-147`); sources (forum): https://smartapi.angelone.in/smartapi/forum/topic/5254/important-updates-to-smartapi-in-compliance-with-sebi-guidelines and https://smartapi.angelone.in/smartapi/forum/topic/5352/static-ip-based-api-keys-now-live-old-flow-still-supported-temporarily, read 2026-12-22.
- not stated: the allowed values of the place body (`variety` NORMAL, `producttype` DELIVERY, `duration` DAY, `squareoff`/`stoploss` as strings, `symboltoken`). The README example uses INTRADAY and lists no other values (`angelone.py:256-258`); source: https://github.com/angel-one/smartapi-python, read 2026-12-22.
- not stated: whether Angel One checks the `X-ClientPublicIP` header or the address the request really comes from (the SDK source overwrites both IP headers with fixed defaults in its constructor); the adapter sends `ANGEL_PUBLIC_IP` or this machine's address and cannot know the registered one (`angelone.py:149-160`); sources: https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py and https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026, read 2026-12-22.
- not stated: the instrument file address (`MASTER_URL`, `angelone.py:46`) and its columns appear on none of the pages that loaded; sources: https://github.com/angel-one/smartapi-python and https://www.angelone.in/knowledge-center/smartapi/making-sense-of-the-smartapi-documentation, read 2026-12-22.

Count for Angel One: 8 match, 0 differ, 7 not stated, 3 pages could not be read.

### Could not be checked

- page could not be read: https://smartapi.angelone.in/docs, read 2026-12-22. It is a JavaScript page; only the title "SmartAPI" came back.
- page could not be read: https://smartapi.angelone.in/docs/Orders, read 2026-12-22. Same reason; only the title came back.
- page could not be read: https://smartapi.angelone.in/docs/RateLimit, read 2026-12-22. Same reason (its address came from a search result); only the title came back. The official rate limit, error codes, order status list and token lifetime are therefore not read from the documentation.

### Offline tests

Module `tests/test_broker_angelone.py`: 29 tests (the adapter's own rules: shapes, statuses, rounding, caches, signatures). Contract suite: 61 of its 306 cases run for this adapter. Angel One's refusal answer (HTTP 200 with status false) is not settled by documentation, so the contract suite pins it as an unknown outcome instead of running the 4xx-refusal and refused-retry cases; the symbol-mapping case applies (scrip master).

Contract cases (in `tests/test_broker_contract.py`, run for the adapter over a fake transport): funds, holdings and orders map to the shared model; an unknown status raises and is never read as filled; a partly filled open order keeps its filled quantity; a complete order with fewer shares than ordered raises; place sends a delivery limit DAY order and nothing else; the client order id fits the tag rule and is the same on a new adapter; the listed order carries the client order id it was sent with; a timeout, a dropped connection, a reply without an order id, an HTTP 502 page and a 200 that is not JSON are an unknown outcome that blocks a second send, also after a restart and through the desk; an expired token is reported as expired with the daily step; no credential appears in any error text (8 failure cases), in the repr, and order ids and amounts stay readable; orders Athena did not write are left out before their id and status are read; order times without a zone are India time; cancel of an unknown order sends nothing; the expired-token help reads intact (the words token and Bearer are not scrubbed) while every credential is removed; a credential cut at the end of a long error text is not left in part; any HTTP 4xx on place is a refusal; the full desk path (preview, a typed confirmation asked once before the send, confirm, cancel, audit lines) runs offline.

The fakes answer in the shape the adapter and its existing tests use, with the documentation URL in a comment; the shapes were not re-read from the pages for the fakes. Cases that rest on an assumed shape (each profile's evidence note in `tests/broker_fakes.py` says documented or assumed): every `PLACE_KEYS` and tag rule (copied from the adapter's body and the documented limits), Groww's error code and expired-token body, ICICI Direct's refusal and expired-session answers, Upstox's error body, and Angel One's refusal and order-row fields.

### The paper path

In paper mode the order desk uses `PaperBroker`, and no live adapter is on the order path (`athena.brokers.cli._desk`; pinned for `angelone` by `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set`). A live adapter is reached in paper mode only by the read-only `brokers_portfolio` tool, which calls `funds` and `holdings` and nothing else (`test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter`), and by `python -m athena.brokers check --broker angelone` run by a person, which reads the funds and places nothing (`test_check_logs_in_and_reads_funds_and_places_nothing`, which uses a fake transport). So a paper order never exercises this adapter's `place` or `cancel`; the offline stand-in for that path is the contract suite's desk test, which runs a real live-mode desk over the adapter and a fake transport.

### Needs a real account

Steps are numbered as in the owner's checklist at the end of this report.
1. Register your static IP with Angel One and set `ANGEL_PUBLIC_IP` to it. Proves nothing alone; without the setting the adapter sends this machine's local address and cannot know whether Angel One accepts it (decision BR3 is left to the owner).
2. `python -m athena.brokers check --broker angelone`: proves the SDK login with the PIN and TOTP, the text of an expired-token answer (error code AG800x), and that `availablecash` is the funds field.
3. Holdings and today's orders from the dashboard's portfolio column: proves the holdings fields (`quantity`, whether it includes T1 shares) and which order-book status strings Angel One really sends (the list is not published).
4. One resting delivery limit buy: proves that `ordertag` is accepted in the hashed 20-character form, the open and cancelled status strings, and the `variety` the cancel needs.
5. A fill and a next-day sale (only if wanted): proves the `complete` status with `filledshares` and the order-book `averageprice`.
6. `python -m athena.brokers kill` with one resting order.
Only Angel One can answer: whether a business refusal (margin exceeded, rejected) comes as HTTP 200 with `status` false, which decides whether Athena may call it a definite refusal instead of an unknown outcome; whether the order gateway checks the `X-ClientPublicIP` header or only the address the request comes from; how long the token lasts; the order-status list; the instrument file address; whether `squareoff` and `stoploss` "0" are wanted for delivery.

### Defects found and fixed

- Finding 1: an invalid-token answer (errorcode AG800x) now says the session token expired and names the daily login step. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`. Commit 0ab35d7.
- Left failing closed, for the owner: an HTTP 200 with `status` false on place is kept as an unknown outcome, because no page read settles that it is a definite refusal. Test: `test_a_refusal_whose_shape_the_documentation_does_not_settle_stays_unknown`.
- Refusals, failures before the send and a refused retry were treated as unknown outcomes (all adapters; a symbol the adapter could not map, or a retry of a refused client order id, blocked trading until `resolve-send`). Fixed in `base.py` (`_prepare` before the ledger write, `NotSent`, and the desk treats it as a definite refusal). Tests: `test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown`, `test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused`, `test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map`; the true unknown cases are pinned by `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send` (timeout, dropped connection, no order id, HTTP 502 page, a 200 that is not JSON), `test_an_unknown_send_survives_a_restart_over_the_same_ledger` and `test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing`. Anything that goes wrong in `_prepare` (even a cache that cannot be written) is "not sent" too, an unknown outcome raised there stays unknown, and a "not sent" raised after the send is turned into an ordinary failure; Angel One's first login is made in `_prepare`. Commits 83d001b and 2796817.
- A listed order did not carry the client order id it was sent with (Angel One, Groww, ICICI Direct and Zerodha sent a shortened or hashed tag), so `Desk.kill` could not name an order that filled while the switch was thrown. Fixed in `base.py` (the ledger maps the tag back); Zerodha's adapter now reads its `tag` back. Test: `test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with`. Commit e69396d.
- A short credential echoed in a broker's error body or HTML page stayed in the error text (all adapters; finding 2). Fixed in `base.py`: every public call removes the adapter's own settings, login token and sent header values from the text of a `BrokerApiError` (a setting shorter than 8 characters only where it stands alone; the auth words `token`, `Bearer` and `Basic` are never treated as secrets, so "access token expired" reads intact; a text is scrubbed before it is cut, and a credential cut in half at the end is removed). Tests: `test_no_credential_appears_in_any_error_text` (8 failure cases per adapter), `test_no_credential_appears_in_the_adapters_repr`, `test_removing_a_credential_leaves_order_ids_and_amounts_readable`, `test_the_expired_token_help_reads_intact_and_still_hides_every_credential`, `test_a_credential_cut_at_the_end_of_an_error_text_is_not_left_in_part`. Commits e35e63f and 2796817.
- An order Athena did not write was skipped only after its id was read (Groww and Upstox), so a hand-placed row with no id could break the list. Fixed. Test: `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read` (the fake rows now lack the id). Commit bab8ebd.

## Zerodha (key `zerodha`)

### Implements

- Class: `ZerodhaBroker` in module `athena.brokers.live.zerodha`.
- Settings names: `KITE_API_KEY`, `KITE_ACCESS_TOKEN`; optional `KITE_API_SECRET` (the daily login step only).
- Host: `https://api.kite.trade`.
- funds: GET `/user/margins/equity`
- holdings: GET `/portfolio/holdings`
- orders: GET `/orders`
- place: POST `/orders/{VARIETY}` (variety is `regular`; form body)
- cancel: DELETE `/orders/{VARIETY}/{order_id}` (the order id must match a plain id pattern, else nothing is sent)
- Order shape sent: product CNC, order type LIMIT, validity DAY, price to two decimals, BUY or SELL, NSE or BSE, `tag` set.
- Status mapping: 14 mapped strings (11 open, complete, cancelled, rejected); any other status raises. A complete order whose filled quantity differs from the order quantity raises.
- Client order id: the tag is "A" plus the first 19 hex characters of its SHA-256 (always, never the id itself); the tag is read back from the order list, and every adapter maps the tag it sent back to the client order id through its ledger, so a listed order carries the id Athena sent.
- Skips (before reading status or price): orders that are not CNC, not LIMIT, or not on NSE or BSE.
- Time zone: `order_timestamp` carries no zone and is assumed to be India time (+05:30).
- Caches under `.athena/broker/` (names only): the write-ahead ledger `zerodha-orders.json`; no other cache.
- Login and expiry: the access token is a setting set by the daily login helper `athena.brokers.kite_login`; HTTP 403 is reported with a message that names the daily login step.

### Checked against the published documentation

Every line below was read in public documentation on 2026-12-22, never against an account. The fetch tool summarises a page, so a line is only as exact as that summary.

- matches the adapter: place is `POST /orders/:variety` and cancel is `DELETE /orders/:variety/:order_id` (`zerodha.py:144`, `zerodha.py:153`); source: https://kite.trade/docs/connect/v3/orders/, read 2026-12-22.
- matches the adapter: `product` CNC, `order_type` LIMIT, `validity` DAY exist, and the form fields are those sent (`zerodha.py:140-143`); source: https://kite.trade/docs/connect/v3/orders/, read 2026-12-22.
- matches the adapter: `tag` is optional, alphanumeric, at most 20 characters; the adapter sends "A" plus 19 hex characters, 20 in all (`zerodha.py:41`); source: https://kite.trade/docs/connect/v3/orders/, read 2026-12-22.
- matches the adapter: the page lists PUT ORDER REQ RECEIVED, VALIDATION PENDING, OPEN PENDING, MODIFY VALIDATION PENDING, MODIFY PENDING, TRIGGER PENDING, CANCEL PENDING, AMO REQ RECEIVED, OPEN, COMPLETE, REJECTED, CANCELLED, and a MODIFIED status in its history sample; all are in the adapter's table (`zerodha.py:36-37`); source: https://kite.trade/docs/connect/v3/orders/, read 2026-12-22.
- matches the adapter: `Authorization: token api_key:access_token` (`zerodha.py:68`) and the access token ends at 6 AM the next day, which the daily-login message calls "every morning" (`zerodha.py:32`); source: https://kite.trade/docs/connect/v3/user/, read 2026-12-22.
- matches the adapter: `GET /user/margins/equity` returns `enabled`, `available.cash` and `utilised.debits` (`zerodha.py:83-88`); source: https://kite.trade/docs/connect/v3/user/, read 2026-12-22.
- matches the adapter: holdings carry `tradingsymbol`, `exchange`, `quantity` (settled, T+2), `t1_quantity` (expected on T+1) and `average_price`, and the adapter adds the first two quantities (`zerodha.py:98`); source: https://kite.trade/docs/connect/v3/portfolio/, read 2026-12-22.
- matches the adapter: the error body is `{status, message, error_type}` and TokenException comes with HTTP 403, which the adapter turns into the daily-login message (`zerodha.py:74-75`); source: https://kite.trade/docs/connect/v3/exceptions/, read 2026-12-22.
- matches the adapter: POST parameters are form-encoded, GET and DELETE parameters are query parameters (`zerodha.py:144`); source: https://kite.trade/docs/connect/v3/response-structure/, read 2026-12-22.
- matches the adapter: timestamps are `yyyy-mm-dd hh:mm:ss` in India time, which is the adapter's assumption for `order_timestamp` (`zerodha.py:51-58`); source: https://kite.trade/docs/connect/v3/response-structure/, read 2026-12-22.
- matches the adapter: a static IP is required for API order placement from 1 April 2026; reads and the order book work from any address; at least one and up to two IPs; one change per calendar week; the adapter does not enforce it (decision BR3); source: https://support.zerodha.com/category/trading-and-markets/general-kite/kite-api/articles/static-ip, read 2026-12-22 (Zerodha support article).
- differs: the rate limits are now readable: order placement 10 per second, 400 orders per minute, 5,000 orders per day per API key, 25 modifications per order, other endpoints 10 per second, HTTP 429 beyond them. The adapter's header comment says the page could not be read and no limit is enforced (`zerodha.py:8`, `zerodha.py:15`: also says the time zone is not named, which the response-structure page now does). The code enforces none; the comment is out of date (finding 7); source: https://kite.trade/docs/connect/v3/exceptions/, read 2026-12-22.
- not stated: the status `UPDATE` in the adapter's open set (`zerodha.py:36`) is on no page read; it is harmless (a status the broker never sends is never matched); source: https://kite.trade/docs/connect/v3/orders/, read 2026-12-22.
- not stated: the `X-Kite-Version: 3` header the adapter sends (`zerodha.py:68`) is not named on the user or orders pages read; source: https://kite.trade/docs/connect/v3/user/, read 2026-12-22.
- not stated: whether `quantity` already includes `collateral_quantity` (the pages describe `quantity` and `realised_quantity` in similar terms); the adapter does not add pledged shares (`zerodha.py:98`); source: https://kite.trade/docs/connect/v3/portfolio/, read 2026-12-22.
- not stated: any ban on market or IOC orders, and any algo id or orders-per-second rule, on the Kite Connect pages read (the orders page offers MARKET, IOC and `market_protection` without comment; the adapter sends LIMIT and DAY only, `zerodha.py:142`); sources: https://kite.trade/docs/connect/v3/orders/ and https://kite.trade/docs/connect/v3/changelog/ (no 2026 entry; latest entry 2025-06-12), read 2026-12-22. A Zerodha blog post (a blog, not documentation) says an unregistered algo may send up to 10 orders per second and a registered one more: https://zerodha.com/z-connect/general/a-comprehensive-overview-of-nses-circular-on-the-new-retail-algo-trading-framework, read 2026-12-22.
- not stated (the adapter makes no claim; for the owner): the terms say the APIs "are not meant for placing fully automated trades (without manual intervention)", that a static IP may be registered only by retail clients who meet SEBI's "tech-savvy" description, and that no third party may use the registered IP (clauses 2e and 13, read on the page; 2a and 4b on access only through the documented methods and on keeping credentials private); source: https://kite.trade/terms, read 2026-12-22.

Count for Zerodha: 11 match, 1 differs, 5 not stated, 0 pages could not be read.

### Could not be checked

- Nothing failed to load. The Kite Connect front page (https://kite.trade/docs/connect/v3/, read 2026-12-22) loaded but held no limits, expiry or static IP text; those came from the pages above.

### Offline tests

Module `tests/test_broker_zerodha.py`: 30 tests (the adapter's own rules: shapes, statuses, rounding, caches, signatures). Contract suite: 60 of its 306 cases run for this adapter. All contract cases apply except the symbol-mapping one (Zerodha has no local symbol lookup).

Contract cases (in `tests/test_broker_contract.py`, run for the adapter over a fake transport): funds, holdings and orders map to the shared model; an unknown status raises and is never read as filled; a partly filled open order keeps its filled quantity; a complete order with fewer shares than ordered raises; place sends a delivery limit DAY order and nothing else; the client order id fits the tag rule and is the same on a new adapter; the listed order carries the client order id it was sent with; a timeout, a dropped connection, a reply without an order id, an HTTP 502 page and a 200 that is not JSON are an unknown outcome that blocks a second send, also after a restart and through the desk; an expired token is reported as expired with the daily step; no credential appears in any error text (8 failure cases), in the repr, and order ids and amounts stay readable; orders Athena did not write are left out before their id and status are read; order times without a zone are India time; cancel of an unknown order sends nothing; the expired-token help reads intact (the words token and Bearer are not scrubbed) while every credential is removed; a credential cut at the end of a long error text is not left in part; any HTTP 4xx on place is a refusal; the full desk path (preview, a typed confirmation asked once before the send, confirm, cancel, audit lines) runs offline.

The fakes answer in the shape the adapter and its existing tests use, with the documentation URL in a comment; the shapes were not re-read from the pages for the fakes. Cases that rest on an assumed shape (each profile's evidence note in `tests/broker_fakes.py` says documented or assumed): every `PLACE_KEYS` and tag rule (copied from the adapter's body and the documented limits), Groww's error code and expired-token body, ICICI Direct's refusal and expired-session answers, Upstox's error body, and Angel One's refusal and order-row fields.

### The paper path

In paper mode the order desk uses `PaperBroker`, and no live adapter is on the order path (`athena.brokers.cli._desk`; pinned for `zerodha` by `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set`). A live adapter is reached in paper mode only by the read-only `brokers_portfolio` tool, which calls `funds` and `holdings` and nothing else (`test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter`), and by `python -m athena.brokers check --broker zerodha` run by a person, which reads the funds and places nothing (`test_check_logs_in_and_reads_funds_and_places_nothing`, which uses a fake transport). So a paper order never exercises this adapter's `place` or `cancel`; the offline stand-in for that path is the contract suite's desk test, which runs a real live-mode desk over the adapter and a fake transport.

### Needs a real account

Steps are numbered as in the owner's checklist at the end of this report.
1. Register your static IP in the Kite developer console (one or two addresses, one change per calendar week).
2. Run the daily login helper `python -m athena.brokers.kite_login --listen`, then `python -m athena.brokers check --broker zerodha`: proves the login, the 403 TokenException text the next morning, and the margin fields (`available.cash`, `utilised.debits`).
3. Holdings and today's orders: proves `quantity` plus `t1_quantity`, and whether `quantity` already includes `collateral_quantity`.
4. One resting delivery limit buy: proves the `tag` form (20 characters, read back on the order list), the open and cancelled statuses and the cancel by `regular` variety.
5. A fill and a next-day sale (only if wanted).
6. `python -m athena.brokers kill` with one resting order.
Only Zerodha can answer: whether a console-typed confirmation counts as the "manual intervention" of clause 2e of the terms; whether you meet the retail ("tech-savvy") description for a static IP; whether the status `UPDATE` exists; whether market data terms allow showing its prices in Athena.

### Defects found and fixed

- Finding 7: the header comment now states the rate limits and the India-time zone the documentation gives (comment only; the code enforces no limit, like the other four). Commit 3c51b0f.
- Refusals, failures before the send and a refused retry were treated as unknown outcomes (all adapters; a symbol the adapter could not map, or a retry of a refused client order id, blocked trading until `resolve-send`). Fixed in `base.py` (`_prepare` before the ledger write, `NotSent`, and the desk treats it as a definite refusal). Tests: `test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown`, `test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused`, `test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map`; the true unknown cases are pinned by `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send` (timeout, dropped connection, no order id, HTTP 502 page, a 200 that is not JSON), `test_an_unknown_send_survives_a_restart_over_the_same_ledger` and `test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing`. Commit 83d001b.
- A listed order did not carry the client order id it was sent with (Angel One, Groww, ICICI Direct and Zerodha sent a shortened or hashed tag), so `Desk.kill` could not name an order that filled while the switch was thrown. Fixed in `base.py` (the ledger maps the tag back); Zerodha's adapter now reads its `tag` back. Test: `test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with`. Commit e69396d.
- A short credential echoed in a broker's error body or HTML page stayed in the error text (all adapters; finding 2). Fixed in `base.py`: every public call removes the adapter's own settings, login token and sent header values from the text of a `BrokerApiError` (a setting shorter than 8 characters only where it stands alone). Tests: `test_no_credential_appears_in_any_error_text` (8 failure cases per adapter), `test_no_credential_appears_in_the_adapters_repr`, `test_removing_a_credential_leaves_order_ids_and_amounts_readable`. Commit e35e63f.
- An order Athena did not write was skipped only after its id was read (Groww and Upstox), so a hand-placed row with no id could break the list. Fixed. Test: `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read` (the fake rows now lack the id). Commit bab8ebd.

## Groww (key `groww`)

### Implements

- Class: `GrowwBroker` in module `athena.brokers.live.groww`.
- Settings names: `GROWW_ACCESS_TOKEN`; no optional settings.
- Host: `https://api.groww.in`.
- funds: GET `/v1/margins/detail/user`
- holdings: GET `/v1/holdings/user`
- orders: GET `/v1/order/list` (segment CASH, page size 100, pages from 0 read until a short page; a repeated page or more than 20 pages raises)
- place: POST `/v1/order/create`
- cancel: POST `/v1/order/cancel`
- Order shape sent: segment CASH, product CNC, order type LIMIT, validity DAY, BUY or SELL, NSE or BSE, `order_reference_id` set.
- Status mapping: 13 mapped strings (7 open, 3 filled, cancelled, rejected, failed read as rejected); any other status raises. An executed order whose filled quantity differs from the order quantity raises.
- Client order id: used as the reference when it is 8 to 20 alphanumeric characters with at most two hyphens, else "AT" plus 18 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not CNC, not LIMIT, or not on NSE or BSE.
- Time zone: times without a zone are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): the write-ahead ledger `groww-orders.json`; no other cache.
- Login and expiry: the access token is a setting the person replaces each day; the adapter has no expiry check of its own and raises what the broker answers.

### Checked against the published documentation

Every line below was read in public documentation on 2026-12-22, never against an account. The fetch tool summarises a page, so a line is only as exact as that summary.

- matches the adapter: base URL `https://api.groww.in` and the headers `Authorization: Bearer`, `Accept: application/json`, `X-API-VERSION: 1.0` (`groww.py:27`, `groww.py:57`); source: https://groww.in/trade-api/docs/curl, read 2026-12-22.
- matches the adapter: the access token "expires daily at 6:00 AM" (`groww.py:11`); source: https://groww.in/trade-api/docs/curl, read 2026-12-22.
- matches the adapter: success is HTTP 200 with `status` SUCCESS and the data in `payload`; failure is HTTP 40x or 50x with `status` FAILURE and an `error` object (`code`, `message`, `metadata`; codes GA000 to GA007, GA007 being a duplicate order reference id) (`groww.py:64-66`); source: https://groww.in/trade-api/docs/curl, read 2026-12-22.
- matches the adapter: `POST /v1/order/create` takes trading symbol, quantity, validity, exchange, segment, product, order type, transaction type and `order_reference_id` (8 to 20 alphanumeric characters, at most two hyphens), price optional for LIMIT (`groww.py:47`, `groww.py:138-141`); source: https://groww.in/trade-api/docs/curl/orders, read 2026-12-22.
- matches the adapter: `POST /v1/order/cancel` takes `segment` and `groww_order_id` (`groww.py:149`); source: https://groww.in/trade-api/docs/curl/orders, read 2026-12-22.
- matches the adapter: the enums include product CNC, validity DAY, order types LIMIT, MARKET, SL, SL_M, segments CASH, FNO and exchanges NSE, BSE (`groww.py:139-141`); source: https://groww.in/trade-api/docs/curl/annexures, read 2026-12-22.
- matches the adapter: the twelve order statuses NEW, ACKED, TRIGGER_PENDING, APPROVED, REJECTED, FAILED, EXECUTED, DELIVERY_AWAITED, CANCELLED, CANCELLATION_REQUESTED, MODIFICATION_REQUESTED, COMPLETED are all in the adapter's table (`groww.py:32-46`); source: https://groww.in/trade-api/docs/curl/annexures, read 2026-12-22.
- matches the adapter: `GET /v1/margins/detail/user` has `equity_margin_details.cnc_balance_available` (`groww.py:70-75`); source: https://groww.in/trade-api/docs/curl/margin, read 2026-12-22.
- matches the adapter: `GET /v1/holdings/user` has `trading_symbol`, `quantity`, `average_price` and no `exchange` field, so the adapter's NSE assumption is the only way to fill one (`groww.py:90`); source: https://groww.in/trade-api/docs/curl/portfolio, read 2026-12-22.
- matches the adapter: the adapter has no limiter and claims none; the page gives orders 10 per second and 250 per minute, non-trading calls 20 per second and 500 per minute, token generation 150 per 24 hours; source: https://groww.in/trade-api/docs/curl, read 2026-12-22.
- differs: the order list now documents paging. The parameters are `segment`, `page` and `page_size`; page numbering starts at 0 in the example and the largest page size is 100. The adapter's comment says paging is not documented, it sends no page, and it raises when a page is full (`groww.py:15`, `groww.py:94-100`). It fails closed; the code cannot read a day with 100 or more orders (finding 4); source: https://groww.in/trade-api/docs/curl/orders, read 2026-12-22.
- not stated: the status `OPEN` in the adapter's table (`groww.py:33`) is not in the annexure; the adapter's own comment says it comes from the docs' order examples; source: https://groww.in/trade-api/docs/curl/annexures, read 2026-12-22.
- not stated: whether an NSE equity `trading_symbol` ends in `-EQ` (the instruments page shows only derivative rows; the adapter strips the suffix when present, `groww.py:159-161`); source: https://groww.in/trade-api/docs/curl/instruments, read 2026-12-22.
- not stated: the time zone of `created_at` and `exchange_time` (the adapter reads them as India time, `groww.py:164-174`); source: https://groww.in/trade-api/docs/curl/orders, read 2026-12-22.
- not stated (in the API documentation): a static IP rule, market or IOC rules and an algo id. IOC is not mentioned and MARKET appears only as an order type. A Groww blog page (a blog, not the API documentation) says order placement must come from a static IP, a primary and an optional secondary one, with no change limit stated and no effective date: https://groww.in/blog/static-ip-api-trading-setup, read 2026-12-22. The adapter does not enforce a static IP (decision BR3); also https://groww.in/trade-api/docs/curl, read 2026-12-22.

Count for Groww: 10 match, 1 differs, 4 not stated, 0 pages could not be read.

### Could not be checked

- Nothing failed to load. The Groww instruments page did not answer the `-EQ` question and the order list page gave no zone (see the lines above).

### Offline tests

Module `tests/test_broker_groww.py`: 36 tests (the adapter's own rules: shapes, statuses, rounding, caches, signatures). Contract suite: 60 of its 306 cases run for this adapter. All contract cases apply except the symbol-mapping one (no local symbol lookup). The paging cases are in the module file.

Contract cases (in `tests/test_broker_contract.py`, run for the adapter over a fake transport): funds, holdings and orders map to the shared model; an unknown status raises and is never read as filled; a partly filled open order keeps its filled quantity; a complete order with fewer shares than ordered raises; place sends a delivery limit DAY order and nothing else; the client order id fits the tag rule and is the same on a new adapter; the listed order carries the client order id it was sent with; a timeout, a dropped connection, a reply without an order id, an HTTP 502 page and a 200 that is not JSON are an unknown outcome that blocks a second send, also after a restart and through the desk; an expired token is reported as expired with the daily step; no credential appears in any error text (8 failure cases), in the repr, and order ids and amounts stay readable; orders Athena did not write are left out before their id and status are read; order times without a zone are India time; cancel of an unknown order sends nothing; the expired-token help reads intact (the words token and Bearer are not scrubbed) while every credential is removed; a credential cut at the end of a long error text is not left in part; any HTTP 4xx on place is a refusal; the full desk path (preview, a typed confirmation asked once before the send, confirm, cancel, audit lines) runs offline.

The fakes answer in the shape the adapter and its existing tests use, with the documentation URL in a comment; the shapes were not re-read from the pages for the fakes. Cases that rest on an assumed shape (each profile's evidence note in `tests/broker_fakes.py` says documented or assumed): every `PLACE_KEYS` and tag rule (copied from the adapter's body and the documented limits), Groww's error code and expired-token body, ICICI Direct's refusal and expired-session answers, Upstox's error body, and Angel One's refusal and order-row fields.

### The paper path

In paper mode the order desk uses `PaperBroker`, and no live adapter is on the order path (`athena.brokers.cli._desk`; pinned for `groww` by `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set`). A live adapter is reached in paper mode only by the read-only `brokers_portfolio` tool, which calls `funds` and `holdings` and nothing else (`test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter`), and by `python -m athena.brokers check --broker groww` run by a person, which reads the funds and places nothing (`test_check_logs_in_and_reads_funds_and_places_nothing`, which uses a fake transport). So a paper order never exercises this adapter's `place` or `cancel`; the offline stand-in for that path is the contract suite's desk test, which runs a real live-mode desk over the adapter and a fake transport.

### Needs a real account

Steps are numbered as in the owner's checklist at the end of this report.
1. Take the Trading API subscription and register a static IP if Groww asks for one (only a blog page says it does).
2. Put a fresh `GROWW_ACCESS_TOKEN` in the settings (it lapses at 6:00 AM) and run `python -m athena.brokers check --broker groww`: proves the login, the 401 text and `cnc_balance_available`.
3. Holdings and today's orders: proves the symbol form (`SBIN` or `SBIN-EQ`), that holdings are on NSE, the time zone of `created_at`, and the order statuses seen (including `OPEN`).
4. One resting delivery limit buy: proves the `order_reference_id` form (the hashed "AT" form is used for a desk id), the open and cancelled statuses and the cancel.
5. A fill and a next-day sale (only if wanted).
6. `python -m athena.brokers kill` with one resting order.
Only Groww can answer: the subscription price and limits; whether a static IP is required and from when; the symbol form and how BSE symbols are written; whether the order-list paging behaves as documented for a day with more than 100 orders.

### Defects found and fixed

- Finding 1: an HTTP 401 or 403 now says the token expired and that it lapses every day at 6:00 AM. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`. Commit 0ab35d7.
- Finding 4: the order list is read page by page (from 0, 100 a page) until a short page; a repeated page or more than 20 pages raises. Tests in `tests/test_broker_groww.py`. Commit bc1cd4c.
- Refusals, failures before the send and a refused retry were treated as unknown outcomes (all adapters; a symbol the adapter could not map, or a retry of a refused client order id, blocked trading until `resolve-send`). Fixed in `base.py` (`_prepare` before the ledger write, `NotSent`, and the desk treats it as a definite refusal). Tests: `test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown`, `test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused`, `test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map`; the true unknown cases are pinned by `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send` (timeout, dropped connection, no order id, HTTP 502 page, a 200 that is not JSON), `test_an_unknown_send_survives_a_restart_over_the_same_ledger` and `test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing`. Commit 83d001b.
- A listed order did not carry the client order id it was sent with (Angel One, Groww, ICICI Direct and Zerodha sent a shortened or hashed tag), so `Desk.kill` could not name an order that filled while the switch was thrown. Fixed in `base.py` (the ledger maps the tag back); Zerodha's adapter now reads its `tag` back. Test: `test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with`. Commit e69396d.
- A short credential echoed in a broker's error body or HTML page stayed in the error text (all adapters; finding 2). Fixed in `base.py`: every public call removes the adapter's own settings, login token and sent header values from the text of a `BrokerApiError` (a setting shorter than 8 characters only where it stands alone). Tests: `test_no_credential_appears_in_any_error_text` (8 failure cases per adapter), `test_no_credential_appears_in_the_adapters_repr`, `test_removing_a_credential_leaves_order_ids_and_amounts_readable`. Commit e35e63f.
- An order Athena did not write was skipped only after its id was read (Groww and Upstox), so a hand-placed row with no id could break the list. Fixed. Test: `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read` (the fake rows now lack the id). Commit bab8ebd.

## ICICI Direct (key `icici`)

### Implements

- Class: `IciciBroker` in module `athena.brokers.live.icici`.
- Settings names: `ICICI_APP_KEY`, `ICICI_SECRET_KEY`, `ICICI_SESSION_TOKEN`; no optional settings.
- Host: `https://api.icicidirect.com/breezeapi/api/v1/`; every call is signed (checksum header) and its JSON body is sent as raw data, also on GET and DELETE.
- funds: GET `funds`
- holdings: GET `dematholdings` (then one GET `portfolioholdings` per held stock, for its average price)
- orders: GET `order` (asked for NSE only, for today's India date; the documentation lists NSE and NFO for the order endpoints and says BSE is not on Breeze)
- place: POST `order`
- cancel: DELETE `order` (the exchange is taken from the order list; an order not listed today sends nothing)
- Order shape sent: product cash, order type limit, validity day, price to two decimals, buy or sell, NSE only (an order on BSE is refused before anything is sent), `user_remark` set.
- Status mapping: 11 mapped strings (5 open, executed, 4 cancelled, rejected); any other status raises. Filled quantity is the order quantity minus the broker's pending and cancelled quantities (a missing one raises); an executed order whose filled quantity differs from the order quantity raises.
- Client order id: used as the remark when it is 1 to 40 letters and digits, else "A" plus 19 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not product cash or not order type limit; a row with no product or order type raises instead.
- Time zone: `order_datetime` carries no zone and is assumed to be India time (+05:30).
- Caches under `.athena/broker/` (names only): `icici-security-master.json` (symbol to stock code table, kept for 7 days) and the write-ahead ledger `icici-orders.json`.
- Login and expiry: the session token is a setting obtained by the daily browser login and `exchange_api_session`; HTTP 401 or 403 is reported with a message that names the daily step.

### Checked against the published documentation

Every line below was read in public documentation on 2026-12-22, never against an account. The fetch tool summarises a page, so a line is only as exact as that summary; the Breeze page is about 226,000 characters and was read in three parts, the SDK page once.

- matches the adapter: base URL `https://api.icicidirect.com/breezeapi/api/v1/`; headers `Content-Type`, `X-Checksum` ("token " plus SHA256 of timestamp, body and secret), `X-Timestamp`, `X-AppKey`, `X-SessionToken`; a request is honoured only within 60 seconds of server time (`icici.py:48`, `icici.py:66-82`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: the daily flow is the login page with the URL-encoded app key, an `API_Session` value in the address bar, `CustomerDetails` to get `session_token`, and that value as `X-SessionToken` (`icici.py:89-105`); sources: https://api.icicidirect.com/breezeapi/documents/index.html and https://github.com/Idirect-Tech/Breeze-Python-SDK, read 2026-12-22.
- matches the adapter: the funds sample has `allocated_equity` and `block_by_trade_equity` (the adapter's docstring called the second one inferred, `icici.py:16`, `icici.py:267`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: `GET /dematholdings` takes no parameters and lists stock code, ISIN and quantities; `GET /portfolioholdings` takes `exchange_code` (NSE or NFO), `from_date`, `to_date`, `stock_code` and an optional `portfolio_type` (`icici.py:270`, `icici.py:287`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: `POST /order` takes `stock_code`, `exchange_code`, `product` (cash), `action`, `order_type` (limit), `quantity` and `price` as strings, `validity` (day or ioc) and `user_remark`; market orders are not permitted, which the adapter respects by sending limit only (`icici.py:352-362`); sources: https://api.icicidirect.com/breezeapi/documents/index.html and https://github.com/Idirect-Tech/Breeze-Python-SDK, read 2026-12-22.
- matches the adapter: the eleven order statuses Requested, Queued, Ordered, Partially Executed, Executed, Rejected, Expired, Partially Executed And Expired, Partially Executed And Cancelled, Freezed, Cancelled are exactly the adapter's table (`icici.py:56-61`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: `GET /order` takes `exchange_code`, `from_date`, `to_date` with a range of at most 10 days (the adapter asks for one day, `icici.py:258-260`, `icici.py:298`); the sample row has `order_id`, `stock_code`, `action`, `product_type`, `order_type`, `quantity`, `pending_quantity`, `cancelled_quantity`, `price`, `average_price`, `order_datetime`, `status`, `user_remark` (`icici.py:315-348`); the page notes the sample is identical to the order-detail one; source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: cancel is `DELETE /order` with `order_id` and `exchange_code` (`icici.py:376`); sources: https://api.icicidirect.com/breezeapi/documents/index.html and https://github.com/Idirect-Tech/Breeze-Python-SDK, read 2026-12-22.
- matches the adapter: `user_remark` allows no space and no special character (`icici.py:227-231`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: 100 calls per minute, 5,000 per day, and a combined 10 orders per second for place, cancel, modify and square-off (`icici.py:29-30`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- matches the adapter: orders must come from the static IP registered when the key was obtained, the primary or secondary IP can change once a week; the adapter does not enforce it (decision BR3); the page has no 2026 date and no algo id rule; sources: https://api.icicidirect.com/breezeapi/documents/index.html and https://github.com/Idirect-Tech/Breeze-Python-SDK, read 2026-12-22.
- differs: the order endpoints list `exchange_code` as "NSE" and "NFO" only, no example uses BSE for an order, and the page's introduction says securities listed on BSE are not available on Breeze API. The adapter asks the order list for BSE, accepts BSE orders and places on BSE when the request says so (`icici.py:297`, `icici.py:318`, `icici.py:353-354`) (finding 3); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- not stated: how long a session token lasts. The adapter's message says it "lapses every day" (`icici.py:53`, `icici.py:169`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- not stated: the response fields of `portfolioholdings` (the adapter reads `average_price` and `stock_code`, `icici.py:288-291`) in the extracts read; source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- not stated: the largest length of `user_remark`; the adapter allows 40 characters (`icici.py:229`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- not stated: the zone and format of `order_datetime` (the adapter reads `05-Feb-2025 09:26` style times as India time, `icici.py:211-224`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.
- not stated: the security master. The adapter's file address `https://directlink.icicidirect.com/MotherAppMaster/SecurityMaster.zip` and the names `NSEScripMaster.txt` and `BSEScripMaster.txt` are on no page read; the page names a different file, `StockScriptNew.csv` (`icici.py:49-51`); sources: https://api.icicidirect.com/breezeapi/documents/index.html and https://github.com/Idirect-Tech/Breeze-Python-SDK (which says only that the master file can be downloaded from the documentation site), read 2026-12-22.
- not stated: the `{Success, Status, Error}` answer envelope and the HTTP code of a refusal, in the extracts read (`icici.py:108-114`); source: https://api.icicidirect.com/breezeapi/documents/index.html, read 2026-12-22.

Count for ICICI Direct: 11 match, 1 differs, 6 not stated, 0 pages could not be read.

### Could not be checked

- Nothing failed to load. The six "not stated" lines above are items the page extracts did not show; a person reading the full page may find some of them.

### Offline tests

Module `tests/test_broker_icici.py`: 36 tests (the adapter's own rules: shapes, statuses, rounding, caches, signatures). Contract suite: 63 of its 306 cases run for this adapter. All contract cases apply except the 4xx-refusal and refused-retry cases: no page read says what ICICI Direct's `{Success, Status, Error}` envelope means for an order, so an HTTP 200 envelope with Status 400 or 500 is pinned as an unknown outcome instead (two ICICI-only cases, counted in the 63). The symbol-mapping case applies (security master). The BSE refusal is in the module file.

Contract cases (in `tests/test_broker_contract.py`, run for the adapter over a fake transport): funds, holdings and orders map to the shared model; an unknown status raises and is never read as filled; a partly filled open order keeps its filled quantity; a complete order with fewer shares than ordered raises; place sends a delivery limit DAY order and nothing else; the client order id fits the tag rule and is the same on a new adapter; the listed order carries the client order id it was sent with; a timeout, a dropped connection, a reply without an order id, an HTTP 502 page and a 200 that is not JSON are an unknown outcome that blocks a second send, also after a restart and through the desk; an expired token is reported as expired with the daily step; no credential appears in any error text (8 failure cases), in the repr, and order ids and amounts stay readable; orders Athena did not write are left out before their id and status are read; order times without a zone are India time; cancel of an unknown order sends nothing; the expired-token help reads intact (the words token and Bearer are not scrubbed) while every credential is removed; a credential cut at the end of a long error text is not left in part; any HTTP 4xx on place is a refusal; the full desk path (preview, a typed confirmation asked once before the send, confirm, cancel, audit lines) runs offline.

The fakes answer in the shape the adapter and its existing tests use, with the documentation URL in a comment; the shapes were not re-read from the pages for the fakes. Cases that rest on an assumed shape (each profile's evidence note in `tests/broker_fakes.py` says documented or assumed): every `PLACE_KEYS` and tag rule (copied from the adapter's body and the documented limits), Groww's error code and expired-token body, ICICI Direct's refusal and expired-session answers, Upstox's error body, and Angel One's refusal and order-row fields.

### The paper path

In paper mode the order desk uses `PaperBroker`, and no live adapter is on the order path (`athena.brokers.cli._desk`; pinned for `icici` by `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set`). A live adapter is reached in paper mode only by the read-only `brokers_portfolio` tool, which calls `funds` and `holdings` and nothing else (`test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter`), and by `python -m athena.brokers check --broker icici` run by a person, which reads the funds and places nothing (`test_check_logs_in_and_reads_funds_and_places_nothing`, which uses a fake transport). So a paper order never exercises this adapter's `place` or `cancel`; the offline stand-in for that path is the contract suite's desk test, which runs a real live-mode desk over the adapter and a fake transport.

### Needs a real account

Steps are numbered as in the owner's checklist at the end of this report.
1. Register the static IP when the API key is made (changeable once a week) and ask ICICI Direct whether API order placement needs a separate activation.
2. Do the daily browser login, exchange the `API_Session` value for the session token, put it in `ICICI_SESSION_TOKEN`, and run `python -m athena.brokers check --broker icici`: proves the signature, the session exchange, the expired-session answer and the funds fields (`allocated_equity`, `block_by_trade_equity`).
3. Holdings and today's orders: proves the `portfolioholdings` fields (`average_price`), the `order_datetime` zone and the security-master download.
4. One resting delivery limit buy on NSE: proves that `user_remark` is accepted in the hashed form, the status strings (Ordered, Cancelled), and the cancel.
5. A fill and a next-day sale (only if wanted).
6. `python -m athena.brokers kill` with one resting order.
Only ICICI Direct can answer: whether API orders need an activation; how long a session token lasts; the answer envelope of a refusal; the security-master address; whether BSE will ever be offered.

### Defects found and fixed

- Finding 3: Breeze lists NSE and NFO for its order endpoints and says BSE is not available, so an order on BSE is refused before it is sent and the order list is asked for NSE only. Test: `test_an_order_on_bse_is_refused_before_anything_is_sent_and_leaves_nothing_unknown`. Commit c29e6f4.
- Left failing closed, for the owner: an HTTP 200 whose envelope says `Status` 400 or 500 stays an unknown outcome and blocks an identical resend, because no page read says what the envelope means for an order (pinned by `test_an_icici_envelope_that_says_status_500_inside_an_http_200_stays_unknown` and `test_an_icici_envelope_that_says_status_400_inside_an_http_200_is_not_a_definite_refusal`). Only a real HTTP 4xx counts as a refusal.
- Refusals, failures before the send and a refused retry were treated as unknown outcomes (all adapters; a symbol the adapter could not map, or a retry of a refused client order id, blocked trading until `resolve-send`). Fixed in `base.py` (`_prepare` before the ledger write, `NotSent`, and the desk treats it as a definite refusal). Tests: `test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown`, `test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused`, `test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map`; the true unknown cases are pinned by `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send` (timeout, dropped connection, no order id, HTTP 502 page, a 200 that is not JSON), `test_an_unknown_send_survives_a_restart_over_the_same_ledger` and `test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing`. Commit 83d001b.
- A listed order did not carry the client order id it was sent with (Angel One, Groww, ICICI Direct and Zerodha sent a shortened or hashed tag), so `Desk.kill` could not name an order that filled while the switch was thrown. Fixed in `base.py` (the ledger maps the tag back); Zerodha's adapter now reads its `tag` back. Test: `test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with`. Commit e69396d.
- A short credential echoed in a broker's error body or HTML page stayed in the error text (all adapters; finding 2). Fixed in `base.py`: every public call removes the adapter's own settings, login token and sent header values from the text of a `BrokerApiError` (a setting shorter than 8 characters only where it stands alone). Tests: `test_no_credential_appears_in_any_error_text` (8 failure cases per adapter), `test_no_credential_appears_in_the_adapters_repr`, `test_removing_a_credential_leaves_order_ids_and_amounts_readable`. Commit e35e63f.
- An order Athena did not write was skipped only after its id was read (Groww and Upstox), so a hand-placed row with no id could break the list. Fixed. Test: `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read` (the fake rows now lack the id). Commit bab8ebd.

## Upstox (key `upstox`)

### Implements

- Class: `UpstoxBroker` in module `athena.brokers.live.upstox`.
- Settings names: `UPSTOX_ACCESS_TOKEN`; optional `UPSTOX_API_KEY`, `UPSTOX_API_SECRET`, `UPSTOX_REDIRECT_URI` (the daily login step only).
- Hosts: `https://api.upstox.com` for reads, `https://api-hft.upstox.com` for place and cancel.
- funds: GET `/v2/user/get-funds-and-margin`
- holdings: GET `/v2/portfolio/long-term-holdings`
- orders: GET `/v2/order/retrieve-all`
- place: POST `/v3/order/place`
- cancel: DELETE `/v3/order/cancel` (order id as a query parameter)
- Order shape sent: product D (delivery), order type LIMIT, validity DAY, BUY or SELL, not an after-market order, not sliced, `tag` set, instrument key looked up in the instrument file.
- Status mapping: 17 mapped strings (13 open, complete, 2 cancelled, rejected); any other status raises. A complete order whose filled quantity differs from the order quantity, or has no average price, raises.
- Client order id: used as the tag when 1 to 40 letters, digits, hyphen or underscore, else the first 40 hex characters of its SHA-256.
- Skips (before reading status or price): orders that are not product D, not LIMIT, or not on NSE or BSE.
- Time zone: times without a zone are read as India time (+05:30).
- Caches under `.athena/broker/` (names only): `upstox-instruments-NSE.json` and `upstox-instruments-BSE.json` (fetched again once after each 6 AM India-time refresh of Upstox's files) and the write-ahead ledger `upstox-orders.json`.
- Login and expiry: the access token is a setting made by the daily login (`authorize_url`, `exchange_auth_code`); the adapter has no expiry check of its own and raises what the broker answers.

### Checked against the published documentation

Every line below was read in public documentation on 2026-12-22, never against an account. The fetch tool summarises a page, so a line is only as exact as that summary. The hub page https://upstox.com/developer/api-documentation/ returned only navigation links (read 2026-12-22); the page addresses below come from its machine-readable index https://upstox.com/developer/api-documentation/llms.txt (read 2026-12-22).

- matches the adapter: place is `POST https://api-hft.upstox.com/v3/order/place` with `quantity`, `product` (I, D or MTF), `validity` (DAY or IOC), `price`, `tag`, `instrument_token`, `order_type`, `transaction_type`, `disclosed_quantity`, `trigger_price`, `slice`; the answer has `status`, `data.order_ids` and `metadata.latency`; the API is open 5:30 AM to 12:00 AM IST (`upstox.py:280-299`); source: https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- matches the adapter: `tag` is at most 40 characters and a longer one is refused with UDAPI1119 (`upstox.py:55`); source: https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- matches the adapter: market orders are blocked for API users (UDAPI1158); the adapter sends LIMIT only (`upstox.py:288`); source: https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- matches the adapter: cancel is `DELETE https://api-hft.upstox.com/v3/order/cancel` with `order_id` as a query parameter and no body; the answer has `data.order_id` (`upstox.py:302`); source: https://upstox.com/developer/api-documentation/v3/cancel-order/, read 2026-12-22.
- matches the adapter: `GET https://api.upstox.com/v2/order/retrieve-all`; the page's sample is a bare array while its field table shows `status` and `data`, and the adapter accepts both (`upstox.py:230`); the fields `order_id`, `status`, `product`, `order_type`, `exchange`, `trading_symbol`, `transaction_type`, `quantity`, `filled_quantity`, `price`, `average_price`, `order_timestamp`, `exchange_timestamp`, `tag`, `status_message` are listed; source: https://upstox.com/developer/api-documentation/get-order-book/, read 2026-12-22.
- matches the adapter: the seventeen statuses of the appendix are exactly the adapter's table (`upstox.py:59-77`); source: https://upstox.com/developer/api-documentation/appendix/order-status/, read 2026-12-22.
- matches the adapter: `GET https://api.upstox.com/v2/portfolio/long-term-holdings` returns `status` and a `data` array with `isin`, `trading_symbol`, `exchange`, `quantity`, `average_price` (`upstox.py:212-225`); source: https://upstox.com/developer/api-documentation/get-holdings/, read 2026-12-22.
- matches the adapter: `GET https://api.upstox.com/v2/user/get-funds-and-margin` takes `segment` SEC or COM and returns `data.equity.available_margin` and `used_margin` (`upstox.py:203-209`); since 19 July 2025 combined funds are in the `equity` object; the funds service is down 12:00 AM to 5:30 AM IST (UDAPI100072); a v3 funds endpoint with a different shape exists and the page names no end date for v2; sources: https://upstox.com/developer/api-documentation/get-user-fund-margin/ and https://upstox.com/developer/api-documentation/get-funds-and-margin-v3/, read 2026-12-22.
- matches the adapter: the access token lasts until 3:30 AM the following day whatever the time it was made; the token call is `POST /login/authorization/token` with `code`, `client_id`, `client_secret`, `redirect_uri`, `grant_type` (`upstox.py:20`, `upstox.py:90-100`); sources: https://upstox.com/developer/api-documentation/get-token/ and https://upstox.com/developer/api-documentation/authentication/, read 2026-12-22.
- matches the adapter: order APIs share 10 per second (regular algos), 500 per minute, 2,000 per 30 minutes; other APIs 50 per second; beyond it HTTP 429 with UDAPI10005 (`upstox.py:23`); source: https://upstox.com/developer/api-documentation/rate-limiting/, read 2026-12-22.
- matches the adapter: from 1 April 2026 place, modify, cancel, multi-order, GTT and exit-all need a registered static IP (one primary, one secondary, IPv4 or IPv6, one change per calendar week); holdings, positions and funds are not restricted; algos above 10 orders per second must be registered and carry an algo id; the adapter does not enforce the IP rule (decision BR3, `upstox.py:24`); source: https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/, read 2026-12-22.
- matches the adapter: the instrument files are `https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz` (and BSE, complete) with `segment`, `instrument_type`, `trading_symbol`, `instrument_key`, `isin`, and the equity key looks like `NSE_EQ|INE839G01010` (`upstox.py:54`, `upstox.py:181`, `upstox.py:81`); source: https://upstox.com/developer/api-documentation/instruments/, read 2026-12-22.
- matches the adapter: an invalid token is code UDAPI100050 and a missing or wrong key is HTTP 401; the adapter raises the raw body for it (the premise of finding 1); source: https://upstox.com/developer/api-documentation/error-codes/, read 2026-12-22.
- differs: the instrument files are "refreshed daily at around 6 AM". The adapter keeps its cache for the whole India-time day it was written, so a file fetched between midnight and about 6 AM can be the previous day's and stay in use until the next day (`upstox.py:168-186`) (finding 5); source: https://upstox.com/developer/api-documentation/instruments/, read 2026-12-22.
- differs: the place page says `is_amo` is "ignored" and the system infers an after-market order from the session; the adapter sends `is_amo` false (`upstox.py:292`), so an order sent outside market hours is probably placed as an after-market order whatever the flag says; the adapter's table maps the after-market statuses to open (finding 6); source: https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- not stated: the time zone of `order_timestamp` (the adapter reads it as India time, `upstox.py:120-130`); source: https://upstox.com/developer/api-documentation/get-order-book/, read 2026-12-22.
- not stated: whether an order sent from a personal app below 10 orders per second needs `X-Algo-Name`. The pages say an order placed through an Algo App must carry the configured name; the adapter sends none (`upstox.py:156-160`); sources: https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/ and https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- not stated: the character set of `tag` (only the 40-character limit is given; the adapter assumes letters, digits, hyphen and underscore, `upstox.py:80`); source: https://upstox.com/developer/api-documentation/v3/place-order/, read 2026-12-22.
- not stated: the shape of an error body (the error codes page points to a separate page that was not read), and any rule on IOC or market orders on the circular page (it has none; the place page covers market orders above); sources: https://upstox.com/developer/api-documentation/error-codes/ and https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/, read 2026-12-22.

Count for Upstox: 13 match, 2 differ, 4 not stated, 0 pages could not be read.

### Could not be checked

- Nothing failed to load. The "Response Structure" page that the error codes page links to was not opened, so the error body shape is not stated above.

### Offline tests

Module `tests/test_broker_upstox.py`: 36 tests (the adapter's own rules: shapes, statuses, rounding, caches, signatures). Contract suite: 62 of its 306 cases run for this adapter. All contract cases apply, plus the symbol-mapping case (instrument file). The cache and 6 AM cases are in the module file.

Contract cases (in `tests/test_broker_contract.py`, run for the adapter over a fake transport): funds, holdings and orders map to the shared model; an unknown status raises and is never read as filled; a partly filled open order keeps its filled quantity; a complete order with fewer shares than ordered raises; place sends a delivery limit DAY order and nothing else; the client order id fits the tag rule and is the same on a new adapter; the listed order carries the client order id it was sent with; a timeout, a dropped connection, a reply without an order id, an HTTP 502 page and a 200 that is not JSON are an unknown outcome that blocks a second send, also after a restart and through the desk; an expired token is reported as expired with the daily step; no credential appears in any error text (8 failure cases), in the repr, and order ids and amounts stay readable; orders Athena did not write are left out before their id and status are read; order times without a zone are India time; cancel of an unknown order sends nothing; the expired-token help reads intact (the words token and Bearer are not scrubbed) while every credential is removed; a credential cut at the end of a long error text is not left in part; any HTTP 4xx on place is a refusal; the full desk path (preview, a typed confirmation asked once before the send, confirm, cancel, audit lines) runs offline.

The fakes answer in the shape the adapter and its existing tests use, with the documentation URL in a comment; the shapes were not re-read from the pages for the fakes. Cases that rest on an assumed shape (each profile's evidence note in `tests/broker_fakes.py` says documented or assumed): every `PLACE_KEYS` and tag rule (copied from the adapter's body and the documented limits), Groww's error code and expired-token body, ICICI Direct's refusal and expired-session answers, Upstox's error body, and Angel One's refusal and order-row fields.

### The paper path

In paper mode the order desk uses `PaperBroker`, and no live adapter is on the order path (`athena.brokers.cli._desk`; pinned for `upstox` by `test_paper_mode_never_builds_a_live_adapter_whatever_broker_is_set`). A live adapter is reached in paper mode only by the read-only `brokers_portfolio` tool, which calls `funds` and `holdings` and nothing else (`test_brokers_portfolio_reads_only_funds_and_holdings_of_the_live_adapter`), and by `python -m athena.brokers check --broker upstox` run by a person, which reads the funds and places nothing (`test_check_logs_in_and_reads_funds_and_places_nothing`, which uses a fake transport). So a paper order never exercises this adapter's `place` or `cancel`; the offline stand-in for that path is the contract suite's desk test, which runs a real live-mode desk over the adapter and a fake transport.

### Needs a real account

Steps are numbered as in the owner's checklist at the end of this report.
1. Register a primary static IP (and a secondary) in the Upstox app.
2. Do the daily login (`authorize_url`, then `exchange_auth_code`), put the token in `UPSTOX_ACCESS_TOKEN`, and run `python -m athena.brokers check --broker upstox`: proves the login, the 401 text and the v2 funds fields (`available_margin`, `used_margin`).
3. Holdings and today's orders: proves the holdings fields and whether `quantity` includes `t1_quantity`, the order-book shape (bare array or wrapped) and the `order_timestamp` zone.
4. One resting delivery limit buy: proves the `tag`, the v3 place and cancel answers, the open and cancelled statuses, and what `is_amo` does outside market hours.
5. A fill and a next-day sale (only if wanted).
6. `python -m athena.brokers kill` with one resting order.
Only Upstox can answer: whether a personal app below 10 orders per second needs `X-Algo-Name`; when the v2 funds endpoint ends; the character set of `tag`; the shape of an error body.

### Defects found and fixed

- Finding 1: an HTTP 401 now says the token expired (it lasts until 03:30) and names the daily login step. Test: `test_an_expired_token_or_session_says_so_and_names_the_daily_step`. Commit 0ab35d7.
- Finding 5: the instrument cache is not kept across the 6 AM refresh of Upstox's files (it records its fetch time). Tests: `test_a_file_fetched_before_the_6_am_refresh_is_fetched_again_after_it`, `test_a_cache_from_an_older_version_without_a_fetch_time_is_fetched_again`. Commit c42ef11.
- Finding 6: `is_amo` is still sent as false; a comment now says the documentation ignores it and infers an after-market order from the session (the after-market statuses map to open). No behaviour change. Commit c42ef11.
- Refusals, failures before the send and a refused retry were treated as unknown outcomes (all adapters; a symbol the adapter could not map, or a retry of a refused client order id, blocked trading until `resolve-send`). Fixed in `base.py` (`_prepare` before the ledger write, `NotSent`, and the desk treats it as a definite refusal). Tests: `test_a_symbol_the_adapter_cannot_map_sends_nothing_and_leaves_nothing_unknown`, `test_a_retry_of_a_refused_client_order_id_sends_nothing_and_says_it_was_refused`, `test_the_desk_does_not_block_trading_after_a_symbol_the_adapter_cannot_map`; the true unknown cases are pinned by `test_a_timeout_or_a_reply_without_an_order_id_is_outcome_unknown_and_blocks_a_second_send` (timeout, dropped connection, no order id, HTTP 502 page, a 200 that is not JSON), `test_an_unknown_send_survives_a_restart_over_the_same_ledger` and `test_the_desk_stops_after_an_unknown_send_and_a_second_confirm_sends_nothing`. Commit 83d001b.
- A listed order did not carry the client order id it was sent with (Angel One, Groww, ICICI Direct and Zerodha sent a shortened or hashed tag), so `Desk.kill` could not name an order that filled while the switch was thrown. Fixed in `base.py` (the ledger maps the tag back); Zerodha's adapter now reads its `tag` back. Test: `test_an_order_athena_placed_is_listed_with_the_client_order_id_it_was_sent_with`. Commit e69396d.
- A short credential echoed in a broker's error body or HTML page stayed in the error text (all adapters; finding 2). Fixed in `base.py`: every public call removes the adapter's own settings, login token and sent header values from the text of a `BrokerApiError` (a setting shorter than 8 characters only where it stands alone). Tests: `test_no_credential_appears_in_any_error_text` (8 failure cases per adapter), `test_no_credential_appears_in_the_adapters_repr`, `test_removing_a_credential_leaves_order_ids_and_amounts_readable`. Commit e35e63f.
- An order Athena did not write was skipped only after its id was read (Groww and Upstox), so a hand-placed row with no id could break the list. Fixed. Test: `test_orders_athena_did_not_write_are_left_out_before_their_status_is_read` (the fake rows now lack the id). Commit bab8ebd.

## The SEBI circulars behind the April 2026 rules

Read in public documents on 2026-12-22, the same way as above. The fetch tool could not read either PDF itself (compressed binary came back); the text was read from the copy of the same public file that the tool saved, with a PDF text extractor. Nothing here was read from an account.

- matches the rules the broker pages describe: the circular of 30 September 2025 (SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/132, "Extension of timeline for implementation of SEBI Circular dated February 04, 2025") says that from April 01, 2026 the algo framework of the circular of February 04, 2025, with the exchanges' implementation standards, applies to all stock brokers; source: https://www.sebi.gov.in/sebi_data/attachdocs/sep-2025/1759232056254.pdf, read 2026-12-22.
- matches the rules the broker pages describe: the circular of 4 February 2025 (SEBI/HO/MIRSD/MIRSD-PoD/P/CIR/2025/0000013, "Safer participation of retail investors in Algorithmic trading") tells brokers to allow API access only through a unique vendor and client specific API key and a static IP whitelisted by the broker, to use OAuth based authentication only, to tag algo orders flowing through an API with a unique identifier from the exchange, and to register algos that tech-savvy investors write for themselves with the exchange only if they cross the order-per-second threshold; source: https://www.sebi.gov.in/sebi_data/attachdocs/feb-2025/1738665456458.pdf, read 2026-12-22.
- not stated: the number of the threshold (10 orders per second) and the ban on market and IOC orders are in the brokers' and exchanges' pages, not in the passages of these two circulars that were read; sources: the two files above, read 2026-12-22.
- not stated: a later circular that moves the 1 April 2026 date again. A search of sebi.gov.in (a search result list, not a circular) found none; the listing page https://www.sebi.gov.in/sebiweb/home/HomeAction.do?doListingAll=yes&search=Algorithmic was not opened, read 2026-12-22.

## The agent guard

Before this work, `trade_cancel` (the `athena trade cancel` command and the MCP tool) cancelled through the desk in any mode. It now refuses in live mode, as `trade_confirm` does: it reads the limits first and, in `live_delivery`, answers "real orders are cancelled by a person at a console" with the hint `python -m athena.brokers cancel ORDER_ID` (or `trade_kill`) before any desk is built or any broker is reached; after the desk is built it refuses unless both the desk and the broker plainly say paper; unreadable limits are a failure before a desk exists. `trade_kill` still works in every mode and is the only agent tool that reaches real orders. Tests: `tests/test_agent_trade.py` and `tests/test_agent_mcp.py` (commit 86decf9). The console command `python -m athena.brokers cancel` itself does not ask for a typed confirmation.

## What nobody has done

No real order has been sent through any of the five adapters by anyone, and no step of this report used a real account. Everything in this report comes from the code, from public documentation pages read on 2026-12-22, and from offline tests over fake transports. Where a page said nothing or could not be read, the report says so and the adapter fails closed (it raises and sends nothing). The registry marks none of the five as tested on a real account, and nothing in this work changes that.

Static IP, order-rate and algo rules are described as the broker pages and the SEBI circulars state them. Athena enforces none of them: it cannot know which address you registered, it has no rate limiter, and it sends no algo id. It places delivery limit orders one at a time, each typed by a person at a console.

## The owner's checklist

Everything here needs your own account, is done by you at a console, and is not done by any test or by the writer of this report. Do the steps in order, per broker, one broker at a time. Before step 4 you need the limits file in `live_delivery` mode with a short allowlist (one cheap symbol), `max_orders_per_day` 1, `daily_loss_enforcement` "advisory" and the holidays file, pinned with `python -m athena.brokers pin-limits`.

| Step | What you do | What it proves | How to undo |
|---|---|---|---|
| 1 | Register a static IP with the broker; set the IP setting where the adapter has one (`ANGEL_PUBLIC_IP`) | Nothing yet; it is what lets a later order through | Change or remove the address at the broker (most allow one change per calendar week, so choose it once) |
| 2 | `python -m athena.brokers check --broker KEY` (it logs in and reads the funds; places nothing) | The login, the expired-token message the next day, the funds fields | Nothing to undo; the token ends by itself |
| 3 | Read holdings and today's orders from the dashboard's portfolio column | The holdings fields (T1 quantity, pledged shares) and the order-book statuses actually seen | Nothing to undo (read only) |
| 4 | With a pinned limits file allowing one cheap symbol and one order: preview and confirm at the console the smallest delivery limit buy priced well below the market, so that it rests open; look at it in the broker's own app; cancel it at the console (`python -m athena.brokers cancel ORDER_ID`) | Place, the tag, the open status, cancel and the cancelled status | The cancel is the undo; if it does not cancel, cancel in the broker's app and run `python -m athena.brokers kill` |
| 5 | Only if you want a fill: one share at the market price, then a sale the next day | The filled and settled path | A fill cannot be undone; sell the share (a delivery share can be sold only once it is in your holdings) |
| 6 | `python -m athena.brokers kill` with one resting order | The kill sweep against the real order book | `python -m athena.brokers resume` after any unknown send is resolved |

### Decisions left to you

- **Angel One and `ANGEL_PUBLIC_IP` (decision BR3).** With the setting unset the adapter sends this machine's own local address as the public-IP header and places the order anyway. Refusing to place without the setting is a small change to a real-order path; it was not built.
- **Zerodha clause 2e.** The terms say the APIs are not meant for fully automated trades without manual intervention. Athena needs a person to type each order at a console; whether that is enough is your reading of the terms.
- **Angel One's HTTP 200 with `status` false.** Today the adapter keeps such a refusal as an unknown outcome and blocks an identical order until you resolve it; that fails closed.
- **ICICI HTTP 200 with a `Status` 400 or 500 envelope, and a Groww or Upstox 200 with a non-success body,** are kept as unknown outcomes in the same way: Task 5 found nothing that says what these answers mean for an order.
- **Which HTTP 4xx answers on place mean "nothing was placed".** Zerodha's and Upstox's pages document their error shapes and Groww's page documents a failure as an HTTP 40x or 50x with a FAILURE body; for those the adapters treat a real HTTP 4xx as a definite refusal (an identical order can then be previewed again). For Angel One and ICICI Direct no page read says so, and the base rule (an HTTP 4xx is a refusal) is the HTTP standard, not a broker statement. Groww's particular error code and the 401 body of an expired token are assumed shapes.
- **One unknown order status** makes the whole order list raise, so the kill switch cannot list or cancel anything and says so; it fails closed.
- **The console `cancel` command** does not ask a person to type anything (the agent tool for it refuses in live mode).

### Questions only a broker can answer

Per broker: the items under "Only ... can answer" in each section above, and, for all five, whether showing or storing its market data in Athena is allowed by its data-redistribution terms.

Date: 2026-12-22.
