# Angel One (SmartAPI) live adapter

Code: `src/athena/brokers/live/angelone.py`. Delivery (DELIVERY/CNC) limit orders on NSE/BSE only, long only.

## Rules since 1 April 2026
API orders are accepted only from the primary static IP registered with Angel One (a secondary may be added, the IP can change once per calendar week, one IP maps to one client); market and IOC orders are prohibited for algorithmic trading; above 10 orders per second per exchange or segment an exchange registration id is needed (Angel One's announcement page, read 2026-12-22). Athena sends delivery LIMIT, DAY orders one at a time, each typed at a console, and no registration id. It does not know your registered IP and does not check it: the header sends `ANGEL_PUBLIC_IP` when set and otherwise this machine's own local address, and the order is sent either way (decision BR3, refusing an order when the setting is missing, was not built and is left to the owner). See [verification-2026-12.md](verification-2026-12.md) for what was read in the documentation on 2026-12-22, what the offline tests cover, and what only a real account can show. No real order has been sent through this adapter.

## Access steps
1. Have an Angel One trading account with TOTP enabled (the text key beside the QR code is the TOTP secret).
2. Create a SmartAPI app at https://smartapi.angelone.in to get the API key.
3. Put the settings below in the settings file (values never in code, docs or logs).
4. Register your static IP with Angel One (required for API orders since 1 April 2026) and put it in `ANGEL_PUBLIC_IP`.

## Settings (names only)
Required: `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`.
Optional: `ANGEL_PUBLIC_IP` (the static IP registered with Angel One; if unset the machine's own local IP is sent), `ANGEL_MAC_ADDRESS` (default: this machine's).

## Login and refresh
The adapter logs in lazily on its first call through `athena.brokers.angel_login.login` (SmartApi SDK, TOTP made from the secret) and keeps the JWT in memory. Tests and callers can pass `jwt_token=` or `login_fn=` instead. There is no automatic re-login: when the token expires (Angel tokens last about a day) calls fail with `BrokerApiError` and a new adapter object logs in again.

## Calls
Host `https://apiconnect.angelone.in`. Headers: `Authorization: Bearer <jwt>`, `X-PrivateKey`, `X-UserType: USER`, `X-SourceID: WEB`, `X-ClientLocalIP`, `X-ClientPublicIP`, `X-MACAddress`, JSON content type. No "what is my IP" service is called.
- Funds `GET .../user/v1/getRMS` (`availablecash`), holdings `GET .../portfolio/v1/getAllHolding` (`data.holdings`), orders `GET .../order/v1/getOrderBook`, place `POST .../order/v1/placeOrder`, cancel `POST .../order/v1/cancelOrder`.
- Place body: variety NORMAL, producttype DELIVERY, ordertype LIMIT, duration DAY, price/quantity as strings, squareoff and stoploss "0", `ordertag` = client order id (if over 20 characters, the first 20 of its SHA-256).
- A 200 reply with `status` not true is an error. An unknown order status raises; it is never read as filled. Order times have no zone and are read as India time (+05:30).
- Symbol tokens come from `OpenAPIScripMaster.json`, filtered to NSE/BSE equity rows and cached in `.athena/broker/angelone-scrip-master.json`, refetched on the first use of each India-time day. Only the `-EQ` series resolves; anything else is an error.
- Orders in the book that are not DELIVERY LIMIT on NSE/BSE (placed in the app) are skipped.

## Read in the documentation (2026-12-22; code first read 2026-10-29)
- The five paths, the header names, the place and cancel bodies and `data.orderid`, and the JWT "Bearer " prefix the adapter strips: SDK source https://raw.githubusercontent.com/angel-one/smartapi-python/main/SmartApi/smartConnect.py and https://github.com/angel-one/smartapi-python (the SDK, not the docs site).
- Static IP, market/IOC ban and the 10-per-second threshold: https://www.angelone.in/news/market-updates/what-s-changing-in-angel-one-s-smartapi-access-from-april-1-2026 (Angel One announcement page).
- `ordertag` of 20 characters, refused with AB4008 above it: a forum post, https://smartapi.angelone.in/smartapi/forum/post/17334 (a forum, not documentation).

## Not stated, or could not be read
- https://smartapi.angelone.in/docs, /docs/Orders and /docs/RateLimit are JavaScript pages that returned only a title (2026-12-22). So the status strings, the error codes, the rate limit, the token lifetime (forum posts say 00:00 each day) and the response field names (`availablecash`, `holdings`, `averageprice`, `filledshares`, `updatetime`, `ordertag`, `variety`) are not read from documentation.
- The mapped status set (18 strings) is partly a guess; an unmapped one raises. After-market strings are mapped to open without a source. `complete` is filled only when `filledshares` equals the order quantity.
- Whether a business refusal comes as HTTP 200 with `status` false (the adapter assumes so, and then keeps the order as an unknown outcome: it blocks an identical order until a person resolves it). No page read says.
- Whether Angel One checks the `X-ClientPublicIP` header or the address the request really comes from; whether `squareoff` and `stoploss` "0" are wanted for delivery; the scrip-master address and columns.
- Rate limits are not enforced here (Angel One's own pages give 10 and 9 per second).
- No call to a trading endpoint has been made against the real service.
