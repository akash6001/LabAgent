"""A temporary Unix socket and a fake supervisor. No running console or robot."""

import asyncio
import json
import stat
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from labagent import trial_cli

unix = pytest.mark.skipif(not trial_cli._UNIX, reason="Unix socket required")


@unix
async def test_private_socket_one_request_per_command_and_cleanup(tmp_path):
    root = tmp_path / "private"
    path = root / "trial.sock"
    supervisor = SimpleNamespace(command=AsyncMock(side_effect=lambda verb: {"verb": verb}))
    async with trial_cli.serve(root, supervisor):
        assert path.is_socket() and stat.S_IMODE(path.stat().st_mode) == 0o600
        for verb in ("watch", "pause", "status", "check", "pick", "stop"):
            assert await trial_cli._request(root, verb) == {"verb": verb}
        assert supervisor.command.await_count == 6
        for invalid in ("", "PICK", "pick again", "release", "x" * 100):
            assert "error" in await trial_cli._request(root, invalid)
        assert supervisor.command.await_count == 6
    assert not path.exists()
    assert "error" in await trial_cli._request(root, "status")


@unix
async def test_disconnected_pick_is_cancelled_and_stop_is_not_serialized(tmp_path):
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def command(verb):
        if verb == "pick":
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                await asyncio.sleep(0)
                cancelled.set()
                raise
        return {"verb": verb}

    supervisor = SimpleNamespace(command=AsyncMock(side_effect=command))
    async with asyncio.timeout(3), trial_cli.serve(tmp_path, supervisor):
        pick = asyncio.create_task(trial_cli._request(tmp_path, "pick"))
        await started.wait()
        assert await trial_cli._request(tmp_path, "stop") == {"verb": "stop"}
        assert not pick.done()
        pick.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pick
        await cancelled.wait()
        assert [c.args for c in supervisor.command.await_args_list] == [("pick",), ("stop",)]


@unix
async def test_shutdown_joins_handlers_and_closes_idle_connections(tmp_path):
    active, cleaned = set(), set()

    async def command(verb):
        active.add(verb)
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.add(verb)

    async with asyncio.timeout(3):
        async with trial_cli.serve(tmp_path, SimpleNamespace(command=command)):
            reader, writer = await asyncio.open_unix_connection(tmp_path / "trial.sock")
            pending = [
                asyncio.create_task(trial_cli._request(tmp_path, verb)) for verb in ("pick", "check")
            ]
            while len(active) < 2:
                await asyncio.sleep(0)
        assert cleaned == {"pick", "check"}
        assert await reader.read() == b""
        writer.close()
        await writer.wait_closed()
        assert all("error" in reply for reply in await asyncio.gather(*pending))


@unix
async def test_failed_pick_is_never_reissued(tmp_path):
    command = AsyncMock(side_effect=RuntimeError("private diagnostic"))
    async with trial_cli.serve(tmp_path, SimpleNamespace(command=command)):
        result = await trial_cli._request(tmp_path, "pick")
        assert "error" in result and "private diagnostic" not in str(result)
        command.assert_awaited_once_with("pick")


async def test_missing_unix_support_does_not_block_app(tmp_path, monkeypatch):
    monkeypatch.setattr(trial_cli, "_UNIX", False)
    async with trial_cli.serve(tmp_path, None):
        assert "error" in await trial_cli._request(tmp_path, "pick")
        assert not (tmp_path / "trial.sock").exists()


@pytest.mark.parametrize("result,exit_code", [({"attempts": 0}, 0), ({"error": "Blocked"}, 1)])
def test_cli_prints_json_and_exit_status(monkeypatch, capsys, result, exit_code):
    request = AsyncMock(return_value=result)
    monkeypatch.setattr(trial_cli, "_request", request)
    assert trial_cli.main(["status"]) == exit_code
    request.assert_awaited_once_with(trial_cli._ROOT, "status")
    assert json.loads(capsys.readouterr().out) == result
