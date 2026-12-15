"""WebSocket sessions and an owner-only local control channel.

The control channel (used by `freefall mcp`) is a unix socket in ~/.freefall
on macOS. Windows has no unix sockets in asyncio: there it is a loopback TCP
port that answers only after a random token, and both live in
~/.freefall/control-<port>.json, which only this user can read.
"""

import asyncio
import hmac
import json
import os
import secrets
import struct
import sys
from pathlib import Path

from websockets.asyncio.server import serve as listen
from websockets.exceptions import ConnectionClosed

from .dispatch import DryRunOnly
from .session import Session


IS_WINDOWS = sys.platform == "win32"


def private_dir():
    directory = Path.home() / ".freefall"
    if IS_WINDOWS:
        # NTFS ACLs, not mode bits: the user profile is private to this user
        # (and administrators) by default, and so is everything made in it.
        directory.mkdir(exist_ok=True)
        return directory
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.stat()
    if info.st_uid == os.getuid() and info.st_mode & 0o077 and not info.st_mode & 0o022:
        # Made earlier under the default umask: others could read it but never
        # write to it, so nothing can have been planted and tightening is safe.
        directory.chmod(0o700)
        info = directory.stat()
    if info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("~/.freefall must be private (0700)")
    return directory


def socket_path(port):
    return private_dir() / f"control-{port}.sock"


def control_file(port):
    """Windows: where the control channel's port and token are written."""
    return private_dir() / f"control-{port}.json"


async def open_control(port):
    """(reader, writer) to a running brain's control channel. Raises
    FileNotFoundError or ConnectionRefusedError when no brain is running."""
    if not IS_WINDOWS:
        return await asyncio.open_unix_connection(socket_path(port), limit=16 << 20)
    try:
        info = json.loads(control_file(port).read_text(encoding="utf-8"))
        tcp_port, token = int(info["port"]), str(info["token"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ConnectionRefusedError("unreadable control file") from exc
    reader, writer = await asyncio.open_connection("127.0.0.1", tcp_port, limit=16 << 20)
    writer.write(token.encode() + b"\n")
    return reader, writer


async def _start_control(hub, port):
    if not IS_WINDOWS:
        return await asyncio.start_unix_server(hub.control, socket_path(port))
    token = secrets.token_hex(32).encode()

    async def guarded(reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 5)
        except (asyncio.TimeoutError, OSError, ValueError):
            line = b""
        if not hmac.compare_digest(line.strip(), token):
            writer.close()
            return
        await hub.control(reader, writer)

    server = await asyncio.start_server(guarded, "127.0.0.1", 0)
    path = control_file(port)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"port": server.sockets[0].getsockname()[1], "token": token.decode()}),
                   encoding="utf-8")
    os.replace(tmp, path)
    return server


class Hub:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sessions = set()

    async def websocket(self, ws):
        if ws.request.path != "/v1/session":
            await ws.close(1008, "expected /v1/session")
            return
        s = Session(self.cfg, ws)
        try:
            raw = await asyncio.wait_for(ws.recv(), 10)
            if not isinstance(raw, str):
                raise ValueError
            first = json.loads(raw)
            if not isinstance(first["data"], dict):
                raise ValueError
            if first["type"] != "session.create":
                raise ValueError
            await s.create(first["data"])
            self.sessions.add(s)
            async for msg in ws:
                try:
                    await s.receive(msg)
                except DryRunOnly as exc:
                    await s.emit("error", code="dry_run_only", message=str(exc))
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    RecursionError,
                    OverflowError,
                    SyntaxError,
                    struct.error,
                    OSError,
                ):
                    await s.emit(
                        "error",
                        code="bad_event",
                        message="Invalid event or busy session",
                    )
        except (ValueError, TypeError, KeyError, IndexError, RecursionError, TimeoutError):
            await ws.close(1008, "invalid session.create or missing consent")
        except ConnectionClosed:
            pass
        finally:
            self.sessions.discard(s)
            await s.close()

    async def control(self, reader, writer):
        try:
            req = json.loads(await asyncio.wait_for(reader.readline(), 5))
            if not self.sessions:
                result = {"offline": True}
            elif len(self.sessions) > 1:
                raise ValueError("connect only one app for MCP control")
            else:
                result = {"value": await next(iter(self.sessions)).call(**req)}
        except ValueError as exc:
            result = {"error": str(exc)}
        except Exception:
            result = {"error": "control request failed"}
        try:
            writer.write(json.dumps(result).encode() + b"\n")
            await writer.drain()
        finally:
            writer.close()


async def serve(host, port, cfg):
    hub = Hub(cfg)
    async with listen(hub.websocket, host, port, max_size=8 << 20, origins=[None]):
        async with await _start_control(hub, port):
            try:
                await asyncio.Future()
            finally:
                if IS_WINDOWS:
                    control_file(port).unlink(missing_ok=True)
