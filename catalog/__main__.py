"""Run the self-hosted Couchmix SQLite catalog server."""

import argparse
import sys

from catalog.server import CatalogServer


def main(argv=None):
    p = argparse.ArgumentParser(description="Couchmix SQLite Game Catalog server")
    p.add_argument("--data-dir", required=True, help="Directory for catalog.db and cart blobs")
    p.add_argument("--host", default="127.0.0.1", help="Bind address (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    p.add_argument("--public-url", default=None, help="External base URL for cart/cover links")
    args = p.parse_args(argv)
    srv = CatalogServer(args.data_dir, host=args.host, port=args.port, public_url=args.public_url)
    print(f"couchmix-catalog: listening on {srv.base_url} (data: {args.data_dir})", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
