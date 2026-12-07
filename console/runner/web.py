"""Serve one game, on loopback inside its private network namespace."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import quote


class LocalFiles(SimpleHTTPRequestHandler):
    def __init__(self, *args, target, game_args, **kwargs):
        self.target, self.game_args = target, game_args
        self.prefix = b""
        super().__init__(*args, **kwargs)

    def translate_path(self, url):
        path = Path(super().translate_path(url)).resolve()
        if path.is_relative_to(Path(self.directory)):
            return str(path)
        return "/dev/null/nonexistent"

    def list_directory(self, path):
        self.send_error(403)
        return None

    def send_head(self):
        path = Path(self.translate_path(self.path))
        self.prefix = b""
        if not self.game_args or path != self.target or not path.is_file():
            return super().send_head()
        # itch exposes HTML action arguments to the page as Itch.args. Preserve
        # the doctype and stream the rest, including games with large embedded assets.
        source = path.open("rb")
        first = source.read(4096)
        doctype = re.match(br"(?:\xef\xbb\xbf)?\s*<!doctype\s+html[^>]*>", first, re.I)
        pos = doctype.end() if doctype else 0
        encoded = json.dumps(self.game_args, ensure_ascii=True).replace("<", "\\u003c")
        script = ("<script>window.Itch=window.Itch||{};Itch.args=" + encoded + ";</script>").encode()
        self.prefix = first[:pos] + script + first[pos:]
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(path.stat().st_size + len(script)))
        self.end_headers()
        return source

    def copyfile(self, source, outputfile):
        outputfile.write(self.prefix)
        super().copyfile(source, outputfile)


def main():
    handler = partial(LocalFiles, directory="/app", target=Path("/app") / sys.argv[1], game_args=sys.argv[2:])
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            return subprocess.call(["cog", "--platform=wl", "--gamepad=manette", "--",
                                    f"http://127.0.0.1:{server.server_port}/{quote(sys.argv[1])}"])
        finally:
            server.shutdown()


if __name__ == "__main__":
    sys.exit(main())
