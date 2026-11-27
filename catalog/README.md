# Couchmix SQLite Game Catalog

Tiny self-hosted Python + SQLite service for publishing, discovering, and remixing Couchmix Godot 4.7 cartridges with zero user accounts.

## Run locally

```sh
python3 -m catalog --data-dir /tmp/couchmix-catalog --host 127.0.0.1 --port 8765
```

Point a Couchmix console at it via:

```sh
export COUCHMIX_CATALOG_URL=http://<host>:8765
```

## Endpoints

- `GET /v1/health`
- `POST /v1/games` — Ed25519 device-signed multipart upload (`cart` `.cmx`, optional `cover`, `meta` JSON); server-side validated through `console/library/validate.py`
- `GET /v1/games?sort=popular|new&q=&limit=24&offset=0` — anti-slop ranked discovery feed
- `GET /v1/games/<id>` — game metadata and remix children
- `GET / HEAD /v1/games/<id>/cart.cmx` — Range-capable `.cmx` download
- `GET /v1/games/<id>/cover.png` — cover image
- `POST /v1/games/<id>/session` — signed anonymous play-session telemetry (`duration_s`, `players_connected`, `remixed`)
- `POST /v1/games/<id>/report` — report game; `GET /v1/takedowns` lists hidden game IDs
