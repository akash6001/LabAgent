"""Read-only, allowlisted metadata from the local RUA viewer's latest task."""

import asyncio
import copy
import json
import time
from uuid import UUID

import httpx

_URL = "http://127.0.0.1:8793/api/runs/current"
_TOOLS = {"run_job", "preview_pose", "observe_robot", "rehome", "stop"}
_MODELS = {
    "gpt-6.3-astra",
    "gpt-6.2-astra",
    "gpt-6-astra",
    "gpt-6.2-sol",
    "gpt-6.1-sol",
    "gemini-4-neon",
    "gemini-4-hydrogen",
    "gemini-4-carbon",
    "claude-fable-5-2",
    "claude-mythos-5-2",
    "claude-opus-5-5",
}
_MESSAGES = {
    "completed": "Viewer task ended. Verify the physical result.",
    "incomplete": "Task incomplete. Check the arm before continuing.",
    "stopped": "Viewer task stopped. Check the arm and any held object.",
    "interrupted": "Viewer task interrupted. Inspect the arm.",
    "failed": "Viewer task failed. Inspect the arm and viewer.",
}
_lock = asyncio.Lock()
_expires = 0.0
_cached = {"state": "offline"}


def _status(result: dict) -> str:
    if result.get("status") == "refused":
        return "refused"
    if result.get("error"):
        return "failed"
    phase = result.get("phase")
    completion = result.get("completion")
    if isinstance(phase, dict):
        return {"completed": "completed", "stopped": "stopped", "canceled": "stopped"}.get(
            phase.get("state"), "unknown"
        )
    if isinstance(completion, dict):
        return "completed" if completion.get("outcome") == "completed" else "failed"
    return "returned"


def _tools(lines: list) -> list[dict]:
    # execution.ts emits one line after each tool returns. Arguments can contain
    # the literal separator. Never expose either side of the logged payload.
    tools = []
    decoder = json.JSONDecoder()
    for line in reversed(lines):
        name, _, text = line.partition(" ")
        if name not in _TOOLS:
            continue
        try:
            args, end = decoder.raw_decode(text)
        except ValueError:
            continue
        if not isinstance(args, dict) or not text.startswith(" -> ", end):
            continue
        try:
            result = json.loads(text[end + 4 :])
            status = _status(result) if isinstance(result, dict) else "unknown"
        except ValueError:
            status = "unknown"
        tools.append({"name": name, "status": status})
        if len(tools) == 6:
            break
    return tools[::-1]


def _summary(run: dict | None) -> dict:
    if run is None:
        return {"state": "idle"}
    phase, settings = run["phase"], run["request"]["settings"]
    state, started = phase["state"], phase["startedAt"]
    if state not in {"running", "stopping", "ended"}:
        raise ValueError
    if started is not None and (type(started) is not int or not 0 <= started < 2**53):
        raise ValueError
    outcome = phase["outcome"]["kind"] if state == "ended" else None
    if state == "ended" and outcome not in _MESSAGES:
        raise ValueError
    lines = run["output"]
    if not isinstance(lines, list):
        raise TypeError
    # RunManager appends the model's final free-text answer after its usage line.
    if state == "ended" and run.get("usage") is not None:
        lines = lines[:-1]
    model, mode = settings["model"], settings["inferenceMode"]
    return {
        "state": state,
        "id": str(UUID(run["id"])),
        "started_at_ms": started,
        "model": model if model in _MODELS else None,
        "mode": mode if mode in {"standard", "fast", "ultrafast"} else None,
        "tools": _tools(lines),
        "outcome": outcome,
        "message": _MESSAGES.get(outcome),
    }


async def current_task() -> dict:
    """Share a short-lived sanitized snapshot across concurrent dashboard reads."""
    global _cached, _expires
    async with _lock:
        if time.monotonic() >= _expires:
            try:
                async with (
                    asyncio.timeout(1),
                    httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=0.8) as client,
                ):
                    response = await client.get(_URL)
                    _cached = _summary(response.raise_for_status().json())
            except (
                httpx.HTTPError,
                TimeoutError,
                ValueError,
                KeyError,
                AttributeError,
                TypeError,
                RecursionError,
            ):
                _cached = {"state": "offline"}
            _expires = time.monotonic() + 0.8
        return copy.deepcopy(_cached)
