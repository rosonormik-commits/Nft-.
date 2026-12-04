#!/usr/bin/env python3
"""Сервер для сайта NFT Gifts Hub: отдаёт index.html и ленту сделок из Gift Asset API.
Запуск:  GIFTASSET_API_KEY=ваш_ключ python3 server.py   (порт 8000, можно PORT=80)
Нужен только Python 3.8+, без установки пакетов."""
import json, os, time, hmac, threading, urllib.parse, urllib.request, urllib.error
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

KEY = os.environ.get("GIFTASSET_API_KEY", "")
BASE = os.environ.get("GIFTASSET_BASE", "https://giftasset.gifts")
PATH = os.environ.get("DEALS_PATH", "/api/v1/gifts/get_unique_deals")
PORT = int(os.environ.get("PORT", "8000"))
TTL = int(os.environ.get("CACHE_SECONDS", "30"))
HERE = os.path.dirname(os.path.abspath(__file__))
lock = threading.Lock()
cache = {"t": 0, "deals": [], "raw": "", "status": "нет данных", "error": ""}

def call():
    """Пробуем GET, затем POST: точный метод зависит от схемы API."""
    last = None
    for method in ("GET", "POST"):
        try:
            data = json.dumps({"limit": 100}).encode() if method == "POST" else None
            url = BASE + PATH + ("?limit=100" if method == "GET" else "")
            req = urllib.request.Request(url, data=data, method=method, headers={
                "X-API-Token": KEY, "X-API-Key": KEY, "Accept": "application/json", "Content-Type": "application/json",
                "User-Agent": os.environ.get("USER_AGENT", "NFTGiftsHub/1.0 (python-requests-compatible; +https://t.me/giftassetapi)")})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, r.read().decode("utf-8", "replace"), method
        except urllib.error.HTTPError as e:
            last = (e.code, e.read().decode("utf-8", "replace"), method)
            if e.code not in (404, 405, 422):
                return last
        except Exception as e:
            last = (0, str(e), method)
    return last

def pick(d, keys):
    for k in keys:
        v = d.get(k)
        if v not in (None, ""):
            return v
    return None

def find_list(x):
    if isinstance(x, list):
        return x
    if isinstance(x, dict):
        for v in x.values():
            r = find_list(v)
            if r:
                return r
    return []

import re
def link_of(it):
    u = pick(it, ["link", "url", "gift_url", "tg_link", "market_url"])
    if isinstance(u, str) and u.startswith("https://"):
        return u
    slug = pick(it, ["slug", "name", "gift_name", "telegram_gift_name"])
    if isinstance(slug, str) and re.fullmatch(r"[A-Za-z0-9]+-\d+", slug):
        return "https://t.me/nft/" + slug
    return None

def norm(it):
    if not isinstance(it, dict):
        return None
    price = pick(it, ["price_ton", "price", "sale_price", "amount", "ton_price"])
    try:
        price = round(float(price), 2)
    except Exception:
        price = None
    ts = pick(it, ["timestamp", "sold_at", "created_at", "date", "time", "ts"])
    if isinstance(ts, (int, float)):
        ts = ts / 1000 if ts > 1e12 else ts
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
    return {"time": ts,
            "collection": pick(it, ["collection_name", "collection", "gift_collection", "telegram_gift_name"]),
            "name": pick(it, ["name", "gift_name", "slug", "telegram_gift_name", "title"]),
            "price": price,
            "market": pick(it, ["market", "marketplace", "provider", "platform", "source"]),
            "link": link_of(it)}

def refresh():
    with lock:
        if time.time() - cache["t"] < TTL:
            return
        cache["t"] = time.time()
    if not KEY:
        cache.update(status="ошибка", error="Не задан GIFTASSET_API_KEY")
        return
    status, body, method = call()
    cache["raw"] = body[:3000]
    if status != 200:
        cache.update(status="ошибка", error="API ответил %s (%s): %s" % (status, method, body[:200]))
        return
    try:
        items = [n for n in map(norm, find_list(json.loads(body))) if n]
    except Exception as e:
        cache.update(status="ошибка", error="Не разобрал ответ: %s" % e)
        return
    items.sort(key=lambda d: d.get("time") or "", reverse=True)
    cache.update(deals=items[:100], status="ok", error="")

CODES = {c.strip() for c in os.environ.get("PREMIUM_CODES", "").split(",") if c.strip()}
rate = {"t": 0, "v": None}

def valid(code):
    ok = bool(code) and any(hmac.compare_digest(code, c) for c in CODES)
    if not ok:
        time.sleep(0.5)
    return ok

def get_rate():
    if rate["v"] and time.time() - rate["t"] < 60:
        return rate["v"]
    try:
        req = urllib.request.Request(
            "https://api.coingecko.com/api/v3/simple/price?ids=the-open-network&vs_currencies=rub",
            headers={"Accept": "application/json", "User-Agent": "NFTGiftsHub/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            rate["v"] = float(json.loads(r.read())["the-open-network"]["rub"])
            rate["t"] = time.time()
    except Exception:
        pass
    return rate["v"]

GIFTS = None
glock = threading.Lock()
fcache = {}
MK = {"tgmrkt": "MRKT", "getgems": "GetGems", "fragment": "Fragment", "portals": "Portals", "tonnel": "Tonnel"}

def lib():
    global GIFTS
    with glock:
        if GIFTS is None:
            from TelegramGifts import TelegramGifts
            try:
                GIFTS = TelegramGifts(cache_mode="http", asset_mode="lazy")
            except TypeError:
                GIFTS = TelegramGifts()
        return GIFTS

def floor(name):
    key = name.lower()
    c = fcache.get(key)
    if c and time.time() - c[0] < 120:
        return c[1]
    info = lib().get_gift(name)
    if not info:
        res = None
    else:
        d = info if isinstance(info, dict) else getattr(info, "__dict__", {})
        prices = d.get("prices") or {}
        out = []
        for k, v in prices.items():
            if k.endswith("_price_ton") and isinstance(v, (int, float)) and v > 0:
                out.append({"market": MK.get(k[:-10], k[:-10]), "price": round(float(v), 2)})
        out.sort(key=lambda x: x["price"])
        res = {"name": d.get("full_name") or name, "prices": out}
    fcache[key] = (time.time(), res)
    return res

class H(BaseHTTPRequestHandler):
    def send(self, code, ctype, body):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)
    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/floor":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            name = q.get("name", [""])[0].strip()[:60]
            if not name:
                return self.send(400, "application/json", '{"error":"empty"}')
            try:
                res = floor(name)
            except Exception as e:
                return self.send(502, "application/json", json.dumps({"error": "Источник цен недоступен: %s" % e}, ensure_ascii=False))
            if not res:
                return self.send(404, "application/json", '{"error":"not found"}')
            return self.send(200, "application/json", json.dumps(res, ensure_ascii=False))
        if p == "/api/unlock":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self.send(200, "application/json", json.dumps({"ok": valid(q.get("code", [""])[0])}))
        if p == "/api/rate":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not valid(q.get("code", [""])[0]):
                return self.send(403, "application/json", '{"error":"forbidden"}')
            v = get_rate()
            if not v:
                return self.send(502, "application/json", '{"error":"rate unavailable"}')
            return self.send(200, "application/json", json.dumps({"rub": v, "t": int(rate["t"])}))
        if p == "/api/deals":
            refresh()
            return self.send(200, "application/json", json.dumps(
                {"status": cache["status"], "error": cache["error"], "deals": cache["deals"]}, ensure_ascii=False))
        if p == "/api/debug":
            refresh()
            return self.send(200, "text/plain; charset=utf-8",
                             "status: %s\nerror: %s\n\nRAW:\n%s" % (cache["status"], cache["error"], cache["raw"]))
        if p in ("/", "/index.html"):
            return self.send(200, "text/html; charset=utf-8", open(os.path.join(HERE, "index.html"), "rb").read())
        self.send(404, "text/plain", "not found")
    def log_message(self, *a): pass

if __name__ == "__main__":
    print("Сервер: http://0.0.0.0:%d  (проверка данных: /api/debug)" % PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
