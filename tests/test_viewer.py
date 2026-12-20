"""Contract tests for the viewer relay. All SDK and HTTP access stays in memory."""

import asyncio
import base64
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest

from labagent import viewer
from labagent.arm import ArmError

IDENTITY = {"server": "https://cloud.invalid", "robot": str(uuid4()), "arm": "left", "arm_id": "arm7"}
CAMERA = "host_arm7_wrist"
KEY = "sk-test-do-not-export"
PHONE = b"\xff\xd8\xff\xe0phone-reference\xff\xd9"


@pytest.fixture
def rig(monkeypatch):
    devices = [
        {"kind": "arm", "name": "left", "adapter_serial": "adapter1"},
        {"kind": "camera", "name": CAMERA, "camera_id": str(uuid4())},
    ]
    remote = {
        "id": str(uuid4()),
        "robot_id": IDENTITY["robot"],
        "recording": "record1",
        "phase": {"state": "active"},
        "devices": devices,
    }
    session = NS(**{**remote, "devices": [NS(**d) for d in devices], "phase": NS(state="active")})
    robot = NS(
        id=IDENTITY["robot"],
        can_control=True,
        arms=[NS(role="left", id="arm7", feedback_fresh=True)],
        cameras=[NS(name=CAMERA, available=True)],
    )
    state = NS(
        measured_joints=[0.0] * 5,
        gripper_opening=1.0,
        mode="holding",
        revision=1,
        interlocks=[],
        active_trip=None,
        active_command=None,
        fault=None,
        recovery_issue=None,
        tool=NS(position=[0.1, 0, 0.2], quaternion=[1, 0, 0, 0]),
        controller="ik",
    )
    device = NS(
        client=viewer.ViewerClient(),
        remote=remote,
        robot=robot,
        state=state,
        configured=False,
        key=KEY,
        current=None,
        run_id=str(uuid4()),
        http=[],
        response="Cylinder held after a 10 mm test lift.",
        outcome="completed",
        start=asyncio.Event(),
        release=asyncio.Event(),
        failure="",
        polls=0,
        stops=0,
    )
    device.release.set()

    async def read_state():
        return NS(**vars(state), sampled_unix_nano=NS(root=time.time_ns()))

    @asynccontextmanager
    async def connection():
        client = NS(
            list_robots=AsyncMock(return_value=[robot]), get_session=AsyncMock(return_value=session)
        )
        yield client, NS(state=read_state), IDENTITY, True

    async def respond(request):
        device.http.append(request)
        path = request.url.path
        if path == "/api/session":
            return httpx.Response(200, json=remote)
        if path == "/api/runs/current":
            return httpx.Response(200, content=json.dumps(device.current))
        if path == "/api/model-providers":
            return httpx.Response(200, json=[{"provider": "openai", "available": device.configured}])
        if path == f"/api/cameras/{CAMERA}":
            headers = {"content-type": "image/jpeg"}
            if device.failure == "stale":
                headers["x-captured-at-unix-ns"] = "1"
            return httpx.Response(200, headers=headers, content=b"\xff\xd8JPEG\xff\xd9")
        if path == "/api/runs":
            device.start.set()
            await device.release.wait()
            if device.failure == "conflict":
                return httpx.Response(409, json={"detail": KEY})
            device.current = {
                "id": device.run_id,
                "request": json.loads(request.content),
                "phase": {"state": "running"},
                "output": [f"Unsafe provider error {KEY}"],
            }
            history = device.current["request"]
            if images := history.pop("promptImages", []):
                history["attachmentFilenames"] = [image["filename"] for image in images]
                if device.failure == "other-photo":
                    history["attachmentFilenames"] = ["unexpected.jpg"]
            if device.failure == "unrelated":
                device.current["request"]["task"] = "A different run"
            if device.failure in {"unrelated", "lost"}:
                raise httpx.ReadTimeout(KEY)
            return httpx.Response(201, json=device.current)
        if path == f"/api/runs/{device.run_id}/stop":
            device.stops += 1
            device.current["phase"] = {"state": "stopping"}
            return httpx.Response(200, json=device.current)
        if path == f"/api/runs/{device.run_id}":
            device.polls += 1
            if device.failure == "poll":
                raise httpx.ReadError(KEY)
            if device.failure != "pending":
                device.current["phase"] = {
                    "state": "ended",
                    "outcome": {"kind": device.outcome, "detail": KEY},
                    "response": device.response,
                }
                if device.outcome == "incomplete":
                    device.current["phase"] = {
                        "state": "ended",
                        "outcome": {"kind": "incomplete", "detail": device.response},
                    }
            return httpx.Response(200, json=device.current)
        raise AssertionError(path)

    constructor = httpx.AsyncClient
    monkeypatch.setattr(viewer, "connection", connection)
    monkeypatch.setattr(viewer, "_POLL", 0.001)
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kw: constructor(transport=httpx.MockTransport(respond), **kw)
    )
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    monkeypatch.delenv("RUA_CAMERA", raising=False)
    return device


@pytest.mark.parametrize("outcome", ["completed", "incomplete", "failed", "interrupted", "stopped"])
async def test_pickup_reports_viewer_result_without_claiming_verification(rig, outcome):
    rig.outcome = outcome
    rig.response = f"Partial evidence. {KEY}"
    result = await rig.client.pickup(IDENTITY, lambda: None)
    assert result == {
        "run_id": rig.run_id,
        "outcome": outcome,
        "message": "Partial evidence. [redacted]",
        "verified": False,
    }
    assert rig.polls == 1 and rig.stops == 0
    [post] = [request for request in rig.http if request.method == "POST"]
    assert all(str(r.url).startswith("http://127.0.0.1:8793/api/") for r in rig.http)
    assert post.headers["x-model-api-key"] == KEY
    assert all("x-model-api-key" not in r.headers for r in rig.http if r != post)
    data = json.loads(post.content)
    assert KEY not in post.content.decode()
    assert data["cameras"] == [CAMERA] and data["record"] is True and data["arm"] == "left"
    assert data["settings"] == {
        "provider": "openai",
        "model": "gpt-6.3-astra",
        "reasoningEffort": "high",
        "inferenceMode": "fast",
    }
    assert data["motionLimits"] == {"max_joint_speed": 0.15}
    assert "promptImages" not in data and "attachmentFilenames" not in data
    assert "10 mm" in data["task"] and "Never open" in data["task"]


async def test_phone_photo_is_captured_once_after_preflight_and_wrist_stays_live(rig):
    def capture():
        assert rig.http[-1].url.path == f"/api/cameras/{CAMERA}"
        assert not rig.start.is_set()
        return PHONE

    frame = Mock(side_effect=capture)
    result = await rig.client.pickup(IDENTITY, lambda: None, phone_frame=frame)
    assert result["outcome"] == "completed" and result["verified"] is False
    frame.assert_called_once_with()
    [post] = [r for r in rig.http if r.method == "POST"]
    payload = json.loads(post.content)
    assert payload["cameras"] == [CAMERA]
    assert "attachmentFilenames" not in payload
    [image] = payload["promptImages"]
    assert base64.b64decode(image["jpegBase64"], validate=True) == PHONE
    assert image["jpegBase64"].startswith("/9j/")
    assert rig.current["request"]["attachmentFilenames"] == [image["filename"]]
    assert "promptImages" not in rig.current["request"]
    for phrase in (
        "static external view",
        "metric transform",
        "live wrist view",
        "fresh joint feedback",
    ):
        assert phrase in payload["task"]


@pytest.mark.parametrize("frame", [None, b"", b"invalid", b"\xff\xd8\xffbroken"])
async def test_unavailable_phone_frame_does_not_downgrade_to_wrist_only(rig, frame):
    with pytest.raises(ArmError, match="fresh phone JPEG"):
        await rig.client.pickup(IDENTITY, lambda: None, phone_frame=lambda: frame)
    assert not rig.start.is_set() and rig.stops == 0
    assert all(r.method == "GET" and "x-model-api-key" not in r.headers for r in rig.http)


@pytest.mark.parametrize("failure,stops", [("lost", 1), ("poll", 1), ("other-photo", 0)])
async def test_phone_history_must_match_before_targeted_stop(rig, failure, stops):
    rig.failure = failure
    frame = Mock(return_value=PHONE)
    with pytest.raises(ArmError):
        await rig.client.pickup(IDENTITY, lambda: None, phone_frame=frame)
    frame.assert_called_once_with()
    assert rig.stops == stops
    assert sum(r.url.path == "/api/runs" for r in rig.http) == 1


async def test_already_configured_viewer_never_receives_key(rig, monkeypatch):
    monkeypatch.setenv("RUA_CAMERA", CAMERA)
    rig.configured = True
    rig.outcome, rig.response = "failed", None
    result = await rig.client.pickup(IDENTITY, lambda: None)
    assert KEY not in str(result)
    assert all("x-model-api-key" not in r.headers for r in rig.http)


@pytest.mark.parametrize(
    "failure",
    [
        "assignment",
        "robot",
        "role",
        "serial",
        "session",
        "recording",
        "camera",
        "stale",
        "existing",
        "disabled",
        "busy",
        "guard",
        "control",
    ],
)
async def test_refuses_before_any_key_or_command(rig, failure):
    identity = IDENTITY.copy()
    if failure == "assignment":
        identity["arm_id"] = "other"
    elif failure == "robot":
        rig.remote["robot_id"] = str(uuid4())
    elif failure == "role":
        rig.remote["devices"][0]["name"] = "other"
    elif failure == "serial":
        rig.remote["devices"][0]["adapter_serial"] = "other"
    elif failure == "session":
        rig.remote["id"] = str(uuid4())
    elif failure == "recording":
        rig.remote["recording"] = None
    elif failure == "camera":
        rig.robot.cameras[0].available = False
    elif failure == "existing":
        rig.state.gripper_opening = 0.6
    elif failure == "disabled":
        rig.state.mode = "disabled"
    elif failure == "busy":
        rig.current = {"phase": {"state": "running"}}
    elif failure == "control":
        rig.robot.can_control = False
    rig.failure = failure

    def guard():
        if failure == "guard" and rig.http:
            raise ArmError("Voice disconnected")

    with pytest.raises(ArmError):
        await rig.client.pickup(identity, guard)
    assert all(r.method == "GET" and "x-model-api-key" not in r.headers for r in rig.http)


@pytest.mark.parametrize("failure,stops", [("conflict", 0), ("lost", 1), ("unrelated", 0), ("poll", 1)])
async def test_no_resubmission_and_no_unrelated_stop(rig, failure, stops):
    rig.failure = failure
    with pytest.raises(ArmError) as error:
        await rig.client.pickup(IDENTITY, lambda: None)
    assert KEY not in str(error.value)
    assert rig.stops == stops
    assert sum(r.url.path == "/api/runs" for r in rig.http) == 1


@pytest.mark.parametrize("cancel", [True, False])
async def test_stop_racing_late_admission(rig, cancel):
    rig.release.clear()
    run = asyncio.create_task(rig.client.pickup(IDENTITY, lambda: None))
    await asyncio.wait_for(rig.start.wait(), 1)
    with pytest.raises(ArmError, match="already"):
        await rig.client.pickup(IDENTITY, lambda: None)
    if cancel:
        run.cancel()
    stop = asyncio.create_task(rig.client.stop())
    await asyncio.sleep(0)
    rig.release.set()
    with pytest.raises(asyncio.CancelledError if cancel else ArmError):
        await run
    await stop
    await rig.client.stop()
    assert rig.stops == 1 and rig.polls == 0


@pytest.mark.parametrize("failure", ["guard", "timeout"])
async def test_guard_and_deadline_stop_only_owned_run(rig, failure, monkeypatch):
    rig.failure = "pending"
    monkeypatch.setattr(viewer, "_DEADLINE", 0.1)

    def guard():
        if failure == "guard" and rig.start.is_set():
            raise ArmError("Operator disconnected")

    with pytest.raises(ArmError, match="outcome unknown"):
        await rig.client.pickup(IDENTITY, guard)
    assert rig.stops == 1


@pytest.mark.parametrize("failure", ["reopened", "lifted_too_far", "tilted", "translated"])
async def test_unsafe_hold_stops_viewer_without_releasing(rig, failure, monkeypatch):
    rig.failure = "pending"
    monkeypatch.setattr(viewer, "_DEADLINE", 0.2)

    def guard():
        if not rig.start.is_set():
            return
        rig.state.gripper_opening = 0.52
        if rig.polls:
            if failure == "reopened":
                rig.state.gripper_opening = 0.65
            elif failure == "lifted_too_far":
                rig.state.tool = NS(position=[0.1, 0, 0.22], quaternion=[1, 0, 0, 0])
            elif failure == "tilted":
                rig.state.tool = NS(position=[0.1, 0, 0.2], quaternion=[0, 1, 0, 0])
            else:
                rig.state.tool = NS(position=[0.12, 0, 0.2], quaternion=[1, 0, 0, 0])

    with pytest.raises(ArmError, match="outcome unknown"):
        await rig.client.pickup(IDENTITY, guard)
    assert rig.stops == 1 and rig.polls == 1
