#!/usr/bin/env python3
"""Tiny REST wrapper around Blizzard's undocumented realm-status GraphQL.

The worldsoul server-status page is an SPA backed by a persisted-query-only
GraphQL endpoint. This service refreshes realm status on a timer and exposes
plain REST so Uptime Kuma (or anything else) can monitor a single realm:

  GET /                -> HTML dashboard listing every realm (human healthcheck)
  GET /health          -> 200, service liveness (no auth, no Blizzard call)
  GET /realms          -> 200, {slug: {name, online, ...}} for the region
  GET /realm/<slug>    -> 200 online / 503 offline / 500 checker error

If AUTH_TOKEN is set, every endpoint except /health requires
`Authorization: Bearer <AUTH_TOKEN>` or `?token=<AUTH_TOKEN>` (the query
form exists because Uptime Kuma's HTTP monitors can't send custom
headers). If AUTH_TOKEN is unset the API is open — fine on a LAN, but
anyone who can reach the port can query it.

Exit codes and 500s are deliberate: if we can't reach or parse Blizzard,
Kuma should page you, not report "realm up".
"""

import hmac
import json
import os
import re
import secrets
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = "https://worldofwarcraft.blizzard.com"
PAGE_URL = f"{BASE}/en-us/worldsoul/{os.environ.get('REGION', 'us')}/server-status"
GRAPHQL_URL = f"{BASE}/en-us/graphql"
FALLBACK_HASH = os.environ.get(
    "QUERY_HASH",
    "e890f42a5375f136b9f9165408fb2bc372cc5f88be0b21e7dc681a70d9999c67",
)
CACHE_TTL = int(os.environ.get("CACHE_TTL", "60"))
UA = "Mozilla/5.0 (compatible; wow-realm-status/1.0)"

# Optional: unset means open access (LAN-only deploys).
AUTH_TOKEN = os.environ.get("AUTH_TOKEN", "")


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def http_post_json(url, payload, timeout=20):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": UA, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def find_query_hashes():
    """Scrape the current documentIds out of the realm-status JS bundle.

    Blizzard rotates these on deploy. Order is unknown, so callers probe
    them in sequence until one returns data.
    """
    html = http_get(PAGE_URL)
    bundle = re.search(r"realm-status\.[0-9a-f]+\.js", html)
    if not bundle:
        raise RuntimeError("realm-status JS bundle not found on page")
    js = http_get(f"https://assets-bwa.worldofwarcraft.blizzard.com/{bundle.group(0)}")
    hashes = re.findall(r'documentId="([0-9a-f]{64})"', js)
    if not hashes:
        raise RuntimeError("no documentIds found in bundle")
    # The known-good hash first if still present, then the rest.
    ordered = sorted(set(hashes), key=lambda h: h != FALLBACK_HASH)
    return ordered


def fetch_realms(hashes):
    """Try each hash until GraphQL returns a realm list. Returns (realms, hash)."""
    last_err = None
    for h in hashes:
        payload = {
            "extensions": {
                "persistedQuery": {"version": 1, "sha256Hash": h}
            },
            "variables": {"input": {"compoundRegionGameVersionSlug": os.environ.get("REGION", "us")}},
        }
        try:
            body = http_post_json(GRAPHQL_URL, payload)
        except Exception as exc:  # noqa: BLE001 - report, try next hash
            last_err = exc
            continue
        realms = (body.get("data") or {}).get("Realms")
        if realms:
            return realms, h
        last_err = RuntimeError(f"hash {h[:8]}: {json.dumps(body.get('errors'))[:200]}")
    raise RuntimeError(f"all query hashes failed: {last_err}")


class Cache:
    def __init__(self):
        self.realms = {}       # slug -> realm dict
        self.hash = FALLBACK_HASH
        self.fetched_at = 0.0
        self.last_error = None

    def refresh(self):
        if time.time() - self.fetched_at < CACHE_TTL and self.realms:
            return
        hashes = find_query_hashes()
        # Probe the working hash first, then any others.
        hashes.sort(key=lambda h: h != self.hash)
        realms, used = fetch_realms(hashes)
        by_slug = {r["slug"]: r for r in realms}
        online_count = sum(1 for r in realms if r.get("online"))
        # Sanity check: all-offline usually means bad data, not a real outage.
        if online_count == 0 and realms:
            print(f"WARNING: 0/{len(realms)} realms online; data may be stale", flush=True)
        self.realms = by_slug
        self.hash = used
        self.fetched_at = time.time()
        self.last_error = None

    def get(self):
        try:
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)
            if not self.realms:
                raise
            print(f"WARNING: refresh failed, serving stale cache: {exc}", flush=True)
        return self.realms


CACHE = Cache()

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="__TTL__">
<title>WoW realm status — __REGION__</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 2rem auto; max-width: 60rem; padding: 0 1rem; background: #111; color: #eee; }
  h1 { font-size: 1.3rem; }
  table { border-collapse: collapse; width: 100%; }
  th, td { text-align: left; padding: .4rem .8rem; border-bottom: 1px solid #333; }
  th { color: #999; font-weight: 600; }
  .up::before { content: "\25CF"; color: #4c4; margin-right: .4rem; }
  .down::before { content: "\25CF"; color: #e44; margin-right: .4rem; }
  .meta { color: #888; font-size: .85rem; }
  .warn { background: #630; padding: .5rem .8rem; border-radius: 4px; }
  .fav-btn { background: none; border: none; cursor: pointer; font-size: 1rem; color: #666; padding: 0 .2rem; }
  .fav-btn.on { color: #fc3; }
</style>
<script>
  // Favorites live in browser localStorage; this page is server-rendered,
  // so we re-sort rows client-side on load (and after each meta refresh).
  const FAV_KEY = "wow-realm-favorites";
  function getFavs() {
    try { return JSON.parse(localStorage.getItem(FAV_KEY)) || []; } catch (e) { return []; }
  }
  function setFavs(favs) { localStorage.setItem(FAV_KEY, JSON.stringify(favs)); }
  function toggleFav(slug) {
    let favs = getFavs();
    favs = favs.includes(slug) ? favs.filter(s => s !== slug) : favs.concat(slug);
    setFavs(favs);
    applyFavorites();
  }
  function applyFavorites() {
    const favs = getFavs();
    const tbody = document.querySelector("tbody");
    if (!tbody) return;
    const rows = Array.from(tbody.rows);
    rows.sort((a, b) => {
      const fa = favs.includes(a.dataset.slug) ? 0 : 1;
      const fb = favs.includes(b.dataset.slug) ? 0 : 1;
      return fa - fb;
    });
    rows.forEach(row => {
      tbody.appendChild(row);
      const btn = row.querySelector(".fav-btn");
      const on = favs.includes(row.dataset.slug);
      btn.textContent = on ? "\u2605" : "\u2606";
      btn.classList.toggle("on", on);
    });
  }
  document.addEventListener("DOMContentLoaded", applyFavorites);
</script>
</head>
<body>
<h1>WoW realm status — __REGION__</h1>
<p class="meta">Fetched __FETCHED__ · refreshes every __TTL__s</p>
__WARNINGS__
<table>
<thead><tr><th></th><th>Realm</th><th>Status</th><th>Slug</th></tr></thead>
<tbody>
__ROWS__
</tbody>
</table>
</body>
</html>
"""


def render_page(realms, fetched_at, warnings):
    rows = []
    for slug in sorted(realms):
        r = realms[slug]
        state = "up" if r.get("online") else "down"
        label = "Online" if r.get("online") else "Offline"
        rows.append(
            f'<tr data-slug="{slug}">'
            f'<td><button class="fav-btn" title="favorite" '
            f'onclick="toggleFav(\'{slug}\')">\u2606</button></td>'
            f'<td>{r["name"]}</td>'
            f'<td class="{state}">{label}</td>'
            f'<td class="meta">{slug}</td></tr>'
        )
    warn_html = "".join(f'<p class="warn">{w}</p>' for w in warnings)
    return (
        PAGE.replace("__ROWS__", "\n".join(rows))
        .replace("__WARNINGS__", warn_html)
        .replace("__REGION__", os.environ.get("REGION", "us"))
        .replace("__TTL__", str(CACHE_TTL))
        .replace("__FETCHED__", fetched_at)
    )


class Handler(BaseHTTPRequestHandler):
    def _authorized(self):
        if not AUTH_TOKEN:
            return True
        header = self.headers.get("Authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() == "bearer" and secrets.compare_digest(
            token.strip(), AUTH_TOKEN
        ):
            return True
        # Query-param fallback for monitors that can't send headers.
        query = parse_qs(urlparse(self.path).query)
        tokens = query.get("token", [])
        return bool(tokens) and secrets.compare_digest(tokens[0], AUTH_TOKEN)

    def _send(self, code, obj, content_type="application/json"):
        body = (
            json.dumps(obj, indent=2).encode()
            if content_type == "application/json"
            else obj.encode()
        )
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/")
        try:
            if path == "/health":
                self._send(200, {"status": "ok", "fetched_at": self._iso()})
            elif path in ("", "/ui"):
                if not self._authorized():
                    self._send(401, {"error": "missing or invalid auth token"})
                    return
                realms = CACHE.get()
                warnings = []
                stale = time.time() - CACHE.fetched_at > CACHE_TTL * 5
                if stale:
                    warnings.append(
                        "Data is stale — the last refresh failed. "
                        "Statuses below may be out of date."
                    )
                if realms and not any(r.get("online") for r in realms.values()):
                    warnings.append(
                        "Every realm reports offline — this usually means bad data, "
                        "not a real outage."
                    )
                self._send(
                    200,
                    render_page(realms, self._iso(), warnings),
                    content_type="text/html; charset=utf-8",
                )
            elif not self._authorized():
                self._send(401, {"error": "missing or invalid auth token"})
            elif path == "/realms":
                realms = CACHE.get()
                slim = {
                    slug: {"name": r["name"], "online": r.get("online")}
                    for slug, r in realms.items()
                }
                self._send(200, {"region": os.environ.get("REGION", "us"), "realms": slim})
            elif path.startswith("/realm/"):
                slug = path.removeprefix("/realm/")
                realms = CACHE.get()
                realm = realms.get(slug)
                if realm is None:
                    self._send(404, {"error": f"unknown realm slug {slug!r}"})
                elif realm.get("online"):
                    self._send(200, {"name": realm["name"], "online": True})
                else:
                    self._send(503, {"name": realm["name"], "online": False})
            else:
                self._send(404, {"error": "not found"})
        except Exception as exc:  # noqa: BLE001
            # 500 = checker broken, distinct from 503 = realm down.
            self._send(500, {"error": str(exc)})

    def _iso(self):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(CACHE.fetched_at))

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8321"))
    # Warm the cache so the first Kuma poll isn't a cold miss.
    try:
        CACHE.refresh()
        print(f"cached {len(CACHE.realms)} realms (hash {CACHE.hash[:8]})", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: initial refresh failed: {exc}", flush=True)
    print(f"listening on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()