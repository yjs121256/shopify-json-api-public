# Shopify Price & Stock JSON API

A small FastAPI service that reads the **public `/products.json` feed** of a Shopify storefront and returns prices, compare-at prices, SKUs and availability as JSON.

## Endpoints
- `GET /health` – liveness check.
- `GET /scrape?domain=example.com&limit=20` – `limit` 1–250 (default 50).

## Safety limits (v1.2)
- Only http/https, ports 80/443. Host is DNS-resolved; any private, loopback, link-local (169.254.*), reserved, multicast or internal IPv6 address → HTTP 400.
- Redirects are followed manually (max 3) and every hop is re-validated.
- 10 s timeout, 5 MB response cap, in-memory rate limit of 30 requests/60 s per API key (`x-rapidapi-user` / `x-api-key`) or client IP.
- When the `RAPIDAPI_PROXY_SECRET` environment variable is set, `GET /scrape` requires a matching `X-RapidAPI-Proxy-Secret` header (the value from RapidAPI Studio → Hub Listing → Gateway → Firewall Settings). Missing or wrong values return HTTP 403. `GET /health` stays open for platform health checks.
- Errors return short generic messages (no internal details).

## Run locally / test
```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
uvicorn main:app --reload
pytest -m "not live"
```

## Deploy
Hosted on Render as `shopify-json-api` (`https://shopify-json-api.onrender.com`). Set `RAPIDAPI_PROXY_SECRET` as a service secret (never commit the value). After it is set, direct `/scrape` calls without the RapidAPI proxy header must return 403; calls via RapidAPI must succeed.
Note: the rate limiter is per-process memory; it resets on restart and is not shared across instances. Free tiers may sleep when idle.

## RapidAPI plan suggestion (placeholders, adjust freely)
- BASIC $0 (small free quota) · PRO $19 · ULTRA $49 · MEGA $99, with quotas you choose.
No revenue, traffic or demand figures are claimed here; none have been verified.

## Honest caveats
- Reads only public product feeds; no login, no private data. Not every store exposes `/products.json`; some block it.
- **Each store's Terms of Service have NOT been reviewed.** Some may restrict automated access. Check before commercial use; respect robots.txt and takedown requests.
- Data is a point-in-time snapshot and may be cached/stale or incomplete.
- Marketplace terms (RapidAPI fees, payout rules) are unverified here.
