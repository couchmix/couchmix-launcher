"""The cart library: URL identity, install-time validation and the download
worker. Standard library only; the supervisor imports it, and fetch.py runs
as its own process."""


class Fail(Exception):
    def __init__(self, kind, detail, keep_part=False, **extra):
        super().__init__(detail)
        self.kind = kind
        self.detail = detail
        self.keep_part = keep_part
        self.extra = extra
