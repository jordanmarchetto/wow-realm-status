# wow-realm-status

Self-hostable REST API for WoW realm status, wrapping the undocumented
GraphQL endpoint behind
`worldofwarcraft.blizzard.com/.../server-status`. Designed for Uptime
Kuma, but any monitor or script can use it.

No dependencies — Python 3 stdlib only.

## Endpoints

| Endpoint | Auth* | 200 | 503 | 500 |
|---|---|---|---|---|
| `/` (or `/ui`) | yes | HTML dashboard of every realm | — | checker broken |
| `/health` | no | service alive | — | — |
| `/realms` | yes | all realms JSON | — | checker broken |
| `/realm/<slug>` | yes | realm online | realm offline | checker broken |

\* Auth applies only when `AUTH_TOKEN` is set; see below.

The dashboard is a human healthcheck: every realm with an up/down dot,
a "stale data" banner if refreshes are failing, and an "all realms
offline" warning when the data looks bogus rather than a real outage.
It re-renders with the page every `CACHE_TTL` seconds.
Star a realm to favorite it; favorites are stored in your browser's
`localStorage` and sort to the top of the list.

500 vs 503 matters: Kuma marks both down, but the body tells you whether
the realm is down or the checker lost contact with Blizzard.

## Auth

Auth is **optional**. If `AUTH_TOKEN` is set, every endpoint except
`/health` requires a token (the dashboard too, so open it as
`http://<host>:<port>/?token=<AUTH_TOKEN>`), either as:

```
Authorization: Bearer <AUTH_TOKEN>
```

or as a query parameter, `?token=<AUTH_TOKEN>` — the query form exists
because Uptime Kuma's HTTP monitors can't send custom headers.

If `AUTH_TOKEN` is unset, the API is open — reasonable on a LAN, but
don't expose it to the internet without a token.
Generate a token with:

```sh
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

## Docker

The included `docker-compose.yml` runs the published image. Copy the env
file, tweak it, and go:

```sh
cp .env.example .env    # optionally set AUTH_TOKEN, PORT
docker compose up -d
```

To build from this checkout instead, uncomment the `build: .` line in
`docker-compose.yml`.

Or run the image directly:

```sh
docker run -d --name wow-realm-status \
  -e AUTH_TOKEN=<token> -p 8321:8321 \
  ghcr.io/jordanmarchetto/wow-realm-status:latest
```

Images are built and published to GHCR on every push to `main` and on
`v*` tags.

## Try it

With auth enabled:

```sh
TOKEN=<your AUTH_TOKEN>
curl -H "Authorization: Bearer $TOKEN" localhost:8321/realms | head
curl -i -H "Authorization: Bearer $TOKEN" localhost:8321/realm/aegwynn
```

Without `AUTH_TOKEN`, drop the header entirely.

Realm slugs come from `/realms` (e.g. `aegwynn`, `illidan`, `area-52`).

## Uptime Kuma

Add an **HTTP Monitor** on the realm endpoint:

```
http://<host>:8321/realm/<slug>
```

The default status-code check is all you need: 2xx = realm up, 503 =
realm down, 500 = this service can't reach Blizzard.

If you enabled `AUTH_TOKEN`, Kuma's HTTP monitors can't send custom
headers, so append `?token=<AUTH_TOKEN>` to the monitor URL and keep the
URL off the public internet since the token rides in the query string.

## Configuration

| Env var | Default | Meaning |
|---|---|---|
| `AUTH_TOKEN` | (unset = open) | Bearer token for all endpoints but `/health` |
| `PORT` | `8321` | Listen port (compose maps the same value on the host) |
| `REGION` | `us` | Blizzard region (`us`, `eu`, ...) |
| `CACHE_TTL` | `60` | Seconds between Blizzard refreshes |
| `QUERY_HASH` | built-in | Override the persisted-query hash fallback |

## How it survives Blizzard deploys

The GraphQL endpoint only accepts persisted queries. The service scrapes
the current `documentId`s out of the page's `realm-status.*.js` bundle on
every cache refresh and probes them until one returns data, so a rotated
hash self-heals.

Known limitations:

- Undocumented API; Blizzard can change or block it without notice. The
  hash-rotation scraping is best-effort, not a contract.
- A refresh failure serves stale cache for a while before erroring, so a
  brief Blizzard hiccup doesn't flap your monitor.
- `online: false` on every realm at once is treated as suspect data
  (logged as a warning), since we've seen transient all-false responses
  that didn't match a real outage.

## systemd (bare metal)

Edit `wow-realm-status.service` first: point `ExecStart`/
`WorkingDirectory` at your checkout (defaults to `/opt/wow-realm-status`),
and uncomment `EnvironmentFile=/etc/wow-realm-status.env` if you want
auth (that file should contain `AUTH_TOKEN=...`, mode 600).

```sh
sudo cp wow-realm-status.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wow-realm-status
```

## License

MIT — see [LICENSE](LICENSE).