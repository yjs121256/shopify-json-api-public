import asyncio
import ipaddress
import os
import socket
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from hmac import compare_digest
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query, Request

app = FastAPI(
    title="Shopify Price & Stock JSON API",
    description="Reads the public /products.json feed of Shopify storefronts: prices, compare-at prices, SKUs, availability.",
    version="1.2.0",
)

MAX_REDIRECTS = 3
ALLOWED_PORTS = {80, 443}
TIMEOUT_SECONDS = 10.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
RATE_LIMIT_REQUESTS = 30
RATE_LIMIT_WINDOW = 60.0
USER_AGENT = "ShopRadarAPI/1.1"

_hits = defaultdict(deque)


def _rate_limit_key(request: Request) -> str:
    key = request.headers.get("x-rapidapi-user") or request.headers.get("x-api-key")
    if key:
        return "k:" + key[:64]
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return "ip:" + fwd.split(",")[-1].strip()  # last hop is the proxy-appended one
    return "ip:" + (request.client.host if request.client else "unknown")


def require_rapidapi_proxy(request: Request) -> None:
    """If RAPIDAPI_PROXY_SECRET is set, reject requests that lack a matching X-RapidAPI-Proxy-Secret."""
    secret = os.environ.get("RAPIDAPI_PROXY_SECRET") or ""
    if not secret:
        return
    provided = request.headers.get("x-rapidapi-proxy-secret") or ""
    if not provided or not compare_digest(provided, secret):
        raise HTTPException(status_code=403, detail="Forbidden")


def check_rate_limit(key: str, now: float = None) -> bool:
    now = time.monotonic() if now is None else now
    q = _hits[key]
    while q and now - q[0] > RATE_LIMIT_WINDOW:
        q.popleft()
    if len(q) >= RATE_LIMIT_REQUESTS:
        return False
    q.append(now)
    if len(_hits) > 10000:  # crude memory bound
        for k in [k for k, v in _hits.items() if not v or now - v[-1] > RATE_LIMIT_WINDOW]:
            _hits.pop(k, None)
    return True


def is_public_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%")[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (
        addr.is_multicast or addr.is_loopback or addr.is_link_local or addr.is_reserved
        or addr.is_private or addr.is_unspecified
    )


def resolve_host(host: str, port: int):
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [i[4][0] for i in infos]


async def validate_url(url: str) -> str:
    """Raise HTTPException(400) unless url is http/https, port 80/443 and resolves only to public IPs."""
    try:
        p = urlparse(url)
        port = p.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid store URL.")
    if p.scheme not in ("http", "https") or not p.hostname:
        raise HTTPException(status_code=400, detail="Only http/https URLs are allowed.")
    if p.username or p.password:
        raise HTTPException(status_code=400, detail="Invalid store URL.")
    port = port or (443 if p.scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise HTTPException(status_code=400, detail="Only ports 80 and 443 are allowed.")
    host = p.hostname.lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost"):
        raise HTTPException(status_code=400, detail="Invalid or private store domain.")
    try:
        ips = await asyncio.get_running_loop().run_in_executor(None, resolve_host, host, port)
    except socket.gaierror:
        raise HTTPException(status_code=400, detail="Domain could not be resolved.")
    if not ips or not all(is_public_ip(ip) for ip in ips):
        raise HTTPException(status_code=400, detail="Invalid or private store domain.")
    return host


def normalize_store_url(raw: str) -> str:
    url = raw.strip()
    if "://" not in url:
        url = "https://" + url
    p = urlparse(url)
    if p.scheme not in ("http", "https"):
        raise HTTPException(status_code=400, detail="Only http/https URLs are allowed.")
    try:
        host = (p.hostname or "").lower()
        port = p.port
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid store URL.")
    if not host:
        raise HTTPException(status_code=400, detail="Invalid store URL.")
    if port is not None and port not in ALLOWED_PORTS:
        raise HTTPException(status_code=400, detail="Only ports 80 and 443 are allowed.")
    return f"https://{host}"


async def safe_get(client: httpx.AsyncClient, url: str):
    """GET with manual redirect following; every hop is re-validated. Body size capped."""
    for _ in range(MAX_REDIRECTS + 1):
        await validate_url(url)
        async with client.stream("GET", url, headers={"User-Agent": USER_AGENT}) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location")
                if not loc:
                    raise HTTPException(status_code=502, detail="Store returned a bad redirect.")
                url = urljoin(url, loc)
                continue
            if resp.status_code != 200:
                return resp.status_code, None
            chunks, size = [], 0
            async for chunk in resp.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    raise HTTPException(status_code=502, detail="Store response too large.")
                chunks.append(chunk)
            return 200, b"".join(chunks)
    raise HTTPException(status_code=400, detail="Too many redirects.")


def make_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT_SECONDS, follow_redirects=False)


@app.get("/health")
def health():
    return {"status": "ok", "timestamp": datetime.now(timezone.utc).isoformat()}


@app.get("/scrape")
async def scrape_shopify(
    request: Request,
    domain: str = Query(..., max_length=253, description="Shopify store domain, e.g. allbirds.com"),
    limit: int = Query(50, ge=1, le=250, description="Number of products to fetch (1-250)"),
):
    require_rapidapi_proxy(request)
    if not check_rate_limit(_rate_limit_key(request)):
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again later.")
    base_url = normalize_store_url(domain)
    endpoint = f"{base_url}/products.json?limit={limit}"

    try:
        async with make_client() as client:
            status, body = await asyncio.wait_for(safe_get(client, endpoint), timeout=TIMEOUT_SECONDS * 2)
    except HTTPException:
        raise
    except (httpx.HTTPError, asyncio.TimeoutError):
        raise HTTPException(status_code=502, detail="Failed to reach store.")

    if status != 200:
        raise HTTPException(status_code=502, detail="Store did not return public Shopify products JSON.")
    try:
        import json
        payload = json.loads(body)
        raw_products = payload.get("products", [])
        if not isinstance(raw_products, list):
            raise ValueError
    except (ValueError, AttributeError):
        raise HTTPException(status_code=502, detail="Store did not return valid products JSON.")

    items, oos_variants = [], 0
    for p in raw_products[:limit]:
        variants = []
        for v in p.get("variants", []):
            avail = bool(v.get("available", False))
            if not avail:
                oos_variants += 1
            variants.append({
                "id": v.get("id"), "title": v.get("title"), "sku": v.get("sku"),
                "price": v.get("price"), "compare_at_price": v.get("compare_at_price"),
                "available": avail,
            })
        items.append({
            "id": p.get("id"), "title": p.get("title"), "handle": p.get("handle"),
            "vendor": p.get("vendor"), "product_type": p.get("product_type"),
            "url": f"{base_url}/products/{p.get('handle')}",
            "variants": variants,
        })

    return {
        "store": base_url,
        "product_count": len(items),
        "out_of_stock_variants": oos_variants,
        "scraped_at": datetime.now(timezone.utc).isoformat(),
        "products": items,
    }
