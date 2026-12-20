"""No viewer or network access. The local run endpoint is replaced in memory."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest

from labagent import runner

SECRET = "sk-private-do-not-echo"


@pytest.fixture
def run():
    return {
        "id": str(uuid4()),
        "request": {
            "settings": {"model": "gpt-6.3-astra", "inferenceMode": "fast"},
            "task": SECRET,
        },
        "phase": {"state": "running", "startedAt": 123456789},
        "output": [
            f'run_job {{"purpose":"{SECRET} -> hidden"}} -> {{"phase":{{"state":"completed"}}}}',
            'preview_pose {} -> {"results":[]}',
            'stop {} -> {"status":"refused"}',
            f'update_plan {{}} -> {{"note":"{SECRET}"}}',
            f'observe_robot {{}} -> {{"details":"{SECRET}"}}',
        ],
    }


@pytest.fixture
def viewer(monkeypatch):
    calls = []
    original = httpx.AsyncClient
    monkeypatch.setattr(runner, "_expires", 0)
    monkeypatch.setattr(runner, "_cached", {})
    monkeypatch.setattr(runner, "_lock", asyncio.Lock())

    def install(response):
        async def handler(request):
            calls.append(request)
            assert request.method == "GET"
            assert str(request.url) == "http://127.0.0.1:8793/api/runs/current"
            assert "authorization" not in request.headers
            if isinstance(response, Exception):
                raise response
            return response

        def client(**kwargs):
            assert not kwargs["trust_env"] and not kwargs["follow_redirects"]
            return original(transport=httpx.MockTransport(handler), **kwargs)

        monkeypatch.setattr(runner.httpx, "AsyncClient", client)
        return calls

    return install


async def test_only_safe_metadata_and_one_poll_per_interval(run, viewer, monkeypatch):
    calls = viewer(httpx.Response(200, json=run))
    first, second = await asyncio.gather(runner.current_task(), runner.current_task())
    assert len(calls) == 1
    assert (
        first
        == second
        == {
            "state": "running",
            "id": run["id"],
            "model": "gpt-6.3-astra",
            "mode": "fast",
            "started_at_ms": 123456789,
            "tools": [
                {"name": "run_job", "status": "completed"},
                {"name": "preview_pose", "status": "returned"},
                {"name": "stop", "status": "refused"},
                {"name": "observe_robot", "status": "returned"},
            ],
            "outcome": None,
            "message": None,
        }
    )
    first["tools"].clear()
    assert len((await runner.current_task())["tools"]) == 4
    monkeypatch.setattr(runner, "_expires", 0)
    await runner.current_task()
    assert len(calls) == 2


@pytest.mark.parametrize("outcome", ["completed", "failed", "interrupted", "incomplete", "stopped"])
async def test_terminal_message_never_echoes_viewer_text(run, viewer, outcome):
    run["request"]["settings"].update(model=SECRET, inferenceMode=SECRET)
    run["phase"].update(state="ended", outcome={"kind": outcome, "detail": SECRET}, response=SECRET)
    run["usage"] = {"turns": 7}
    run["output"].extend(['rehome {} -> {"completion":{"outcome":"failed"}}'] * 6)
    run["output"].append('run_job {} -> {"phase":{"state":"completed"}}')
    viewer(httpx.Response(200, json=run))
    result = await runner.current_task()
    assert result["outcome"] == outcome and result["message"]
    assert SECRET not in json.dumps(result)
    assert result["tools"] == [{"name": "rehome", "status": "failed"}] * 6


async def test_idle(viewer):
    viewer(httpx.Response(200, content=b"null"))
    assert await runner.current_task() == {"state": "idle"}


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"Location": "https://example.invalid"}),
        httpx.Response(503, text=SECRET),
        httpx.Response(200, json={"error": SECRET}),
        httpx.Response(200, text=SECRET),
        httpx.ConnectError(SECRET),
    ],
)
async def test_unavailable_or_malformed(viewer, response):
    calls = viewer(response)
    assert await runner.current_task() == {"state": "offline"}
    assert await runner.current_task() == {"state": "offline"}
    assert len(calls) == 1
