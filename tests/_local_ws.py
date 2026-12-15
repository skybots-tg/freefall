"""Local websocket server and client for tests, with no network.

macOS and Linux: a unix socket at `path`. Windows has no unix sockets in
asyncio, so there the server listens on a free loopback TCP port and the
client finds it by the same `path` key. `SOCK_DIR` keeps unix socket paths
short on macOS (/tmp) and is the default temp dir on Windows.
"""
import sys
from urllib.parse import urlsplit, urlunsplit

IS_WINDOWS = sys.platform == "win32"
SOCK_DIR = None if IS_WINDOWS else "/tmp"

if not IS_WINDOWS:
    from websockets.asyncio.client import unix_connect as local_connect  # noqa: F401
    from websockets.asyncio.server import unix_serve as local_serve  # noqa: F401
else:
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    _ports: dict[str, int] = {}

    class local_serve:  # noqa: N801 - same shape as websockets' unix_serve
        def __init__(self, handler, path, **kw):
            self._serve = serve(handler, "127.0.0.1", 0, **kw)
            self._path = path

        async def __aenter__(self):
            server = await self._serve.__aenter__()
            _ports[self._path] = server.sockets[0].getsockname()[1]
            return server

        async def __aexit__(self, *exc):
            _ports.pop(self._path, None)
            return await self._serve.__aexit__(*exc)

    def local_connect(path, uri, **kw):
        parts = urlsplit(uri)
        uri = urlunsplit((parts.scheme, f"127.0.0.1:{_ports[path]}", parts.path, parts.query, parts.fragment))
        return connect(uri, **kw)
