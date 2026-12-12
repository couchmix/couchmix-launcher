"""Host helpers for Couchmix development tools."""


def diagnostic(output):
    """Keep helper diagnostics readable and safe to replay on a terminal."""
    return "\n".join("".join(c for c in line if c.isprintable())
                     for line in output.decode("utf-8", "replace").expandtabs().splitlines()).strip()
