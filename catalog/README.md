# Couchmix SQLite Game Catalog

Tiny self-hosted Python + SQLite service for publishing, discovering, and remixing Couchmix Godot 4.7 cartridges with zero user accounts.

## Run locally

```sh
python3 -m catalog --data-dir /tmp/couchmix-catalog --host 127.0.0.1 --port 8765
```

Point a Couchmix console at it from **Settings → AI Accounts → Set catalog
address** on the TV, or over the supervisor's socket with
`{"cmd": "set_catalog_url", "url": "https://<host>"}` (an empty `url`
clears it). The console keeps it in `~/couchmix/catalog.json`, and
`{"cmd": "catalog_config"}` says which address is in use and where it came
from. The supervisor runs as a systemd user service, so an `export` in a
shell never reaches it. To pin the address in the setup instead, give the
unit a drop-in (`systemctl --user edit couchmix-supervisor`):

```ini
[Service]
Environment=COUCHMIX_CATALOG_URL=https://<host>
```

`--catalog-url` on the supervisor's command line wins over the environment,
and both win over the address set on the console.

Consoles talk to a catalog over https only. Plain `http://` works only to the
console itself (`127.0.0.1`, `localhost`), or on a test LAN with
`COUCHMIX_CATALOG_ALLOW_HTTP=1` in the supervisor's environment (the same
drop-in, `Environment=COUCHMIX_CATALOG_ALLOW_HTTP=1`); without it, catalog
calls fail with `catalog_insecure`. A catalog on the LAN or on the console
itself may serve its carts from its own private address: the download
worker allows that one origin (scheme, host and port) and no other private
address. Put the catalog behind a TLS proxy and run it
with `--public-url https://<host>` and `--trust-forwarded-for`, so cart links
stay https and the per-network limits see each client's own address. With
`--trust-forwarded-for` every connection comes from the proxy, so the
catalog drops its per-host and per-network connection caps and keeps only
the total (64): set per-client connection and request-rate limits, and
header/body timeouts, on the proxy itself (for nginx, `limit_conn`,
`limit_req`, `client_header_timeout`, `client_body_timeout`).

## Abuse limits

There are no accounts: a console's identity is an Ed25519 key it makes
itself, so the server limits what one person with a script can do:

- Rate limits per device and per client network (IPv4 /24, IPv6 /64) for
  publishes (failed ones count), sessions and reports, and a cap on new
  device ids per network per hour. Signed requests are refused if replayed.
- Uploads are received to disk first (at most 2 at a time per network, at
  no less than 16 KiB/s on average after 10 s, within 180 s), then
  validated with caps a few times the 25 MiB upload limit, a few at a time.
  Connections are capped in all, per host (an IPv4 address or IPv6 /64) and
  per network, and a request's line and headers must arrive within 20 s.
- Popular ranks a game only once at least 3 devices (not its publisher, at
  most 4 per network) have played it, from one median sample per device.
  Remix counts come from other devices' published remixes, never from a
  client flag.
- Reports hide a game once 5 devices first seen before it was published, from
  3 networks, have reported it. That only hides it pending review:
  `GET /v1/takedowns` lists moderator takedowns, which consoles act on.
  Restoring a game marks its reports reviewed: only reports made after that
  count toward hiding it again.

Moderate with `python3 -m catalog --data-dir <dir>` and `--pending`,
`--takedown <id>`, `--restore <id>` or `--ban <device id>`.

Residual risk: someone with many networks and keys made ahead of time can
still reach these thresholds; that needs real identity, which v1 defers.

## Endpoints

- `GET /v1/health`
- `POST /v1/games` — Ed25519 device-signed multipart upload (`cart` `.cmx`, optional `cover`, `meta` JSON); server-side validated through `console/library/validate.py`
- `GET /v1/games?sort=popular|new&q=&limit=24&offset=0` — anti-slop ranked discovery feed
- `GET /v1/games/<id>` — game metadata and remix children
- `GET / HEAD /v1/games/<id>/cart.cmx` — Range-capable `.cmx` download
- `GET /v1/games/<id>/cover.png` — cover image
- `POST /v1/games/<id>/session` — signed anonymous play-session telemetry (`duration_s`, `players_connected`)
- `POST /v1/games/<id>/report` — report game; `GET /v1/takedowns` lists moderator takedowns
