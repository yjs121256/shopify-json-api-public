# Shopify Price & Stock JSON API

A small FastAPI service that reads the **public `/products.json` feed** of a Shopify storefront and returns prices, compare-at prices, SKUs and availability as JSON.

## Endpoints
- `GET /health` – liveness check.
- `GET /scrape?domain=example.com&limit=20` – `limit` 1–250 (default 50).

## Safety limits (v1.1)
- Only http/https, ports 80/443. Host is DNS-resolved; any private, loopback, link-local (169.254.*), reserved, multicast or internal IPv6 address → HTTP 400.
- Redirects are followed manually (max 3) and every hop is re-validated.
- 10 s timeout, 5 MB response cap, in-memory rate limit of 30 requests/60 s per API key (`x-rapidapi-user` / `x-api-key`) or client IP.
- Errors return short generic messages (no internal details).

## Run locally / test
```
python -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt pytest
uvicorn main:app --reload
pytest -m "not live"
```

## Deploy (Render example – not yet done)
1. Push this folder to a Git repo. 2. Render → New Web Service → select repo.
3. Build: `pip install -r requirements.txt`. Start: `uvicorn main:app --host 0.0.0.0 --port $PORT`.
4. Check `GET https://<your-app>.onrender.com/health`.
Note: the rate limiter is per-process memory; it resets on restart and is not shared across instances. Free tiers may sleep when idle.

## RapidAPI plan suggestion (placeholders, adjust freely)
- BASIC $0 (small free quota) · PRO $19 · ULTRA $49 · MEGA $99, with quotas you choose.
No revenue, traffic or demand figures are claimed here; none have been verified.

## Honest caveats
- Reads only public product feeds; no login, no private data. Not every store exposes `/products.json`; some block it.
- **Each store's Terms of Service have NOT been reviewed.** Some may restrict automated access. Check before commercial use; respect robots.txt and takedown requests.
- Data is a point-in-time snapshot and may be cached/stale or incomplete.
- Marketplace terms (RapidAPI fees, payout rules) are unverified here.
