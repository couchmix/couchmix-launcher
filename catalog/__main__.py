"""Run the self-hosted Couchmix SQLite catalog server, or moderate its games."""

import argparse
import sys

from catalog.db import CatalogDB
from catalog.server import CatalogServer


def main(argv=None):
    p = argparse.ArgumentParser(description="Couchmix SQLite Game Catalog server")
    p.add_argument("--data-dir", required=True, help="Directory for catalog.db and cart blobs")
    p.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p.add_argument("--public-url", default=None,
                   help="External base URL for cart/cover links (set it behind a TLS proxy)")
    p.add_argument("--trust-forwarded-for", action="store_true",
                   help="Behind a reverse proxy: take each client's address from X-Forwarded-For")
    mod = p.add_argument_group("moderation (act on the catalog and exit; don't serve)")
    mod.add_argument("--pending", action="store_true",
                     help="List games hidden by community reports, awaiting review")
    mod.add_argument("--takedown", metavar="GAME_ID", help="Take a game down (consoles stop offering it)")
    mod.add_argument("--restore", metavar="GAME_ID", help="Restore a hidden or taken-down game")
    mod.add_argument("--ban", metavar="DEVICE_ID", help="Ban a device id")
    args = p.parse_args(argv)

    if args.pending or args.takedown or args.restore or args.ban:
        db = CatalogDB(args.data_dir)
        try:
            if args.pending:
                for gid in db.list_pending_review():
                    print(gid)
            for gid, fn in ((args.takedown, db.hide_game), (args.restore, db.restore_game)):
                if gid and not fn(gid):
                    print(f"no game {gid}", file=sys.stderr)
                    return 1
            if args.ban:
                db.ban_device(args.ban, True)
        finally:
            db.close()
        return 0

    srv = CatalogServer(args.data_dir, host=args.host, port=args.port, public_url=args.public_url,
                        trust_forwarded_for=args.trust_forwarded_for)
    print(f"couchmix-catalog: listening on {srv.base_url} (data: {args.data_dir})", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
