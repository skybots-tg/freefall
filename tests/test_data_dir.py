"""~/.freefall holds the brain's control socket, so it must stay private (0700).

On Windows privacy comes from the profile's NTFS ACLs, not mode bits, and the
control channel is a token-guarded loopback port described in control-<port>.json.
"""

import asyncio
import json
import sys

import pytest

from freefall.server import control_file, open_control, socket_path
from freefall.tasks import TaskStore

posix_modes = pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits; Windows uses NTFS ACLs")


def mode(path):
    return path.stat().st_mode & 0o777


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what ~ means on Windows
    return tmp_path


@posix_modes
def test_task_store_creates_a_private_data_dir(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert mode(home / ".freefall") == 0o700


def test_cli_then_brain_works_on_a_fresh_home(home):
    TaskStore(home / ".freefall" / "tasks.sqlite").close()
    assert socket_path(8765) == home / ".freefall" / "control-8765.sock"


@posix_modes
def test_brain_tightens_a_dir_others_could_only_read(home):
    (home / ".freefall").mkdir(mode=0o755)
    (home / ".freefall").chmod(0o755)
    socket_path(8765)
    assert mode(home / ".freefall") == 0o700


@posix_modes
@pytest.mark.parametrize("unsafe", [0o775, 0o777, 0o757])
def test_brain_still_refuses_a_dir_others_could_write(home, unsafe):
    (home / ".freefall").mkdir()
    (home / ".freefall").chmod(unsafe)
    with pytest.raises(PermissionError):
        socket_path(8765)
    assert mode(home / ".freefall") == unsafe


@pytest.mark.skipif(sys.platform != "win32", reason="Windows control channel")
def test_windows_control_channel_needs_the_token(home):
    from freefall.server import Hub, _start_control

    class FakeHub(Hub):
        def __init__(self):
            self.sessions = set()

    async def scenario():
        server = await _start_control(FakeHub(), 8765)
        async with server:
            info = json.loads(control_file(8765).read_text(encoding="utf-8"))
            assert len(info["token"]) == 64 and info["port"] > 0
            # With the token: a real answer (no app connected).
            reader, writer = await open_control(8765)
            writer.write(b'{"op": "observe"}\n')
            await writer.drain()
            assert json.loads(await reader.readline()) == {"offline": True}
            writer.close()
            # Without it: closed with no answer.
            reader, writer = await asyncio.open_connection("127.0.0.1", info["port"])
            writer.write(b"0" * 64 + b"\n" + b'{"op": "observe"}\n')
            await writer.drain()
            assert await reader.readline() == b""
            writer.close()

    asyncio.run(scenario())
