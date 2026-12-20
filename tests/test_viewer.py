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
            list_robots=AsyncMock(return_value=[robot]),
            get_session=AsyncMock(return_value=session),
            state=AsyncMock(return_value=NS(joint_names=["pan", "lift", "elbow", "flex", "wrist_roll"])),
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
            headers = {"content-type": "image/jpeg", "x-captured-at-unix-ns": str(time.time_ns())}
            if device.failure == "stale":
                headers["x-captured-at-unix-ns"] = "1"
            elif device.failure == "missing_stamp":
                headers.pop("x-captured-at-unix-ns")
            elif device.failure == "bad_stamp":
                headers["x-captured-at-unix-ns"] = "invalid"
            elif device.failure == "missing_frame":
                raise httpx.ReadTimeout(KEY)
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


async def test_delayed_phone_reference_is_labeled_in_the_admitted_task(rig):
    result = await rig.client.task(
        IDENTITY, lambda: None, phone_frame=lambda: (PHONE, 22.51), instruction="Lift it."
    )
    assert result["outcome"] == "completed"
    request = rig.current["request"]
    assert "22.51 seconds" in request["task"] and "context only" in request["task"]
    assert request["attachmentFilenames"] == ["phone-reference.jpg"]


async def test_viewer_task_waits_for_next_phone_frame_before_posting_once(rig):
    frames = iter([None, PHONE, PHONE])
    result = await rig.client.task(
        IDENTITY, lambda: None, phone_frame=lambda: next(frames), instruction="Lift it."
    )
    assert result["outcome"] == "completed"
    assert len([r for r in rig.http if r.method == "POST"]) == 1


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
    with pytest.raises(viewer.ViewerRefused, match="fresh phone JPEG"):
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


async def test_lift_with_both_references(rig, monkeypatch):
    pose = b"\xff\xd8\xffpose\xff\xd9"
    monkeypatch.setattr(viewer.pose_reference, "snapshot", AsyncMock(return_value=pose))
    await rig.client.task(
        IDENTITY, lambda: None, instruction="Lift it up", phone_frame=lambda: (PHONE, 3.2)
    )
    [post] = [r for r in rig.http if r.method == "POST"]
    payload = json.loads(post.content)
    assert [base64.b64decode(i["jpegBase64"]) for i in payload["promptImages"]] == [PHONE, pose]
    assert payload["cameras"] == [CAMERA]
    assert rig.current["request"]["attachmentFilenames"] == ["phone-reference.jpg", "arm-3d.jpg"]
    assert "Lift it up" in payload["task"] and "3D and top views" in payload["task"]
    assert payload["settings"]["reasoningEffort"] == "medium"
    assert "Batch candidate poses" in payload["task"]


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
    assert not isinstance(error.value, viewer.ViewerRefused)
    assert rig.stops == stops
    assert sum(r.url.path == "/api/runs" for r in rig.http) == 1


@pytest.mark.parametrize(
    "failure", ["stale", "missing_stamp", "bad_stamp", "missing_frame", "clock", "arm_stamp"]
)
async def test_missing_input_is_a_local_refusal_only_before_post(rig, monkeypatch, failure):
    rig.failure = failure
    if failure == "clock":
        monkeypatch.setattr(
            viewer, "correction_ns", Mock(side_effect=viewer.ClockUnavailable("No clock"))
        )
    elif failure == "arm_stamp":
        monkeypatch.setattr(
            viewer, "_feedback", AsyncMock(side_effect=viewer._StaleFeedback("No stamp"))
        )
    with pytest.raises(viewer.ViewerRefused) as error:
        await rig.client.task(IDENTITY, lambda: None, instruction="Observe.")
    assert KEY not in str(error.value)
    assert not any(r.method == "POST" for r in rig.http)


async def test_preflight_arm_fault_still_needs_inspection(rig):
    rig.state.fault = "Arm fault"
    with pytest.raises(ArmError) as error:
        await rig.client.pickup(IDENTITY, lambda: None)
    assert not isinstance(error.value, viewer.ViewerRefused)
    assert not any(r.method == "POST" for r in rig.http)


@pytest.mark.parametrize(
    "fault, reason",
    [
        (viewer.ClockUnavailable("No clock"), "Clock synchronization lost"),
        (viewer._StaleFeedback(KEY), "Arm feedback went stale"),
    ],
)
async def test_monitor_failure_stops_once_and_reports_cause(rig, monkeypatch, fault, reason):
    monkeypatch.setattr(viewer, "_feedback", AsyncMock(side_effect=[rig.state, fault]))
    rig.state.sampled_unix_nano = NS(root=time.time_ns())
    monkeypatch.setattr(viewer, "_stationary", AsyncMock(return_value=rig.state))
    with pytest.raises(ArmError, match="outcome unknown") as exc:
        await rig.client.task(IDENTITY, lambda: None, instruction="Observe.")
    assert not isinstance(exc.value, viewer.ViewerRefused)
    assert reason in str(exc.value) and KEY not in str(exc.value)
    assert rig.stops == 1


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


MISSION = 'Pick the empty "source", tilt it right over the other cylinder, return upright and hold.'


@pytest.mark.parametrize(
    "kind, opening, photo",
    [
        ("pickup", 1, False),
        ("task", 0.6, False),
        ("task", 1, True),
        ("dry_transfer", 1, True),
        ("dry_transfer", 0.55, True),
    ],
)
async def test_operator_instruction_uses_the_same_recorded_viewer_loop(rig, kind, opening, photo):
    rig.state.gripper_opening = opening
    opts = {"phone_frame": lambda: PHONE} if photo else {}
    result = await getattr(rig.client, kind)(IDENTITY, lambda: None, instruction=MISSION, **opts)
    assert result["verified"] is False and result["run_id"] == rig.run_id
    [post] = [r for r in rig.http if r.method == "POST"]
    data = json.loads(post.content)
    assert post.url.path == "/api/runs" and data["cameras"] == [CAMERA]
    assert data["record"] and data["motionLimits"]["max_joint_speed"] == 0.15
    assert data["settings"]["model"] == "gpt-6.3-astra" and data["settings"]["inferenceMode"] == "fast"
    assert ("promptImages" in data) == photo
    if photo:
        assert base64.b64decode(data["promptImages"][0]["jpegBase64"]) == PHONE
    task = data["task"]
    assert json.dumps(MISSION) in task and "preview_pose" in task
    if kind == "dry_transfer":
        for text in ("TWO", "10 mm", "both fingers", "decreasing joint five", "HOLD", "No liquids"):
            assert text in task
    elif kind == "task":
        assert "10 mm" not in task and "Never release" in task
        assert "distance, route and angle" in task and "Tilt right" in task
        assert "opening is unclear, hold upright" in task


@pytest.mark.parametrize(
    "opening, frame, request_text",
    [
        (0.5, None, MISSION),
        (1, lambda: None, MISSION),
        (0, lambda: PHONE, MISSION),
        (0.97, lambda: PHONE, MISSION),
        (1, lambda: PHONE, " "),
    ],
)
async def test_dry_run_refuses_missing_reference_ambiguous_jaws_or_blank_mission(
    rig, opening, frame, request_text
):
    rig.state.gripper_opening = opening
    with pytest.raises(ArmError):
        await rig.client.dry_transfer(
            IDENTITY, lambda: None, phone_frame=frame, instruction=request_text
        )
    assert not any(r.method == "POST" for r in rig.http)


@pytest.mark.parametrize(
    "fault", ["opening", "collapse", "left", "revision", "limited", "unknown", "regrasp"]
)
async def test_dry_transfer_stops_only_admitted_request_on_telemetry_fault(rig, fault):
    rig.state.gripper_opening = 0.55

    def guard():
        if not rig.start.is_set():
            return
        if fault in {"opening", "collapse"}:
            rig.state.gripper_opening = 0.62 if fault == "opening" else 0.4
        elif fault == "left":
            rig.state.measured_joints = [0.0] * 4 + [0.15]
        elif fault == "revision":
            rig.state.revision = 2
        else:
            command = NS(kind="gripper" if fault == "regrasp" else "move", joint_speed=0.1)
            if fault == "limited":
                command.pose_limited = True
            phase = NS(kind="unknown" if fault == "unknown" else "pending")
            rig.state.active_command = NS(command_id="new", command=command, phase=phase)

    with pytest.raises(ArmError, match="outcome unknown"):
        await rig.client.dry_transfer(IDENTITY, guard, phone_frame=lambda: PHONE, instruction=MISSION)
    assert rig.stops == 1 and rig.polls == 0


def test_new_grasp_requires_measured_vertical_lift_before_transport(rig):
    state = rig.state
    monitor = viewer._Transfer(state)
    state.gripper_opening = 0.8
    monitor.observe(state, None, final=False)
    with pytest.raises(ArmError, match="stationary closure"):
        monitor.observe(state, None, final=True)
    state.gripper_opening = 0.5
    jaw = NS(command_id="close", command=NS(kind="gripper"), phase=NS(kind="finished"))
    monitor.observe(state, jaw, final=False)
    state.tool = NS(position=[0.12, 0, 0.2], quaternion=[1, 0, 0, 0])
    with pytest.raises(ArmError, match="verification lift"):
        monitor.observe(state, None, final=False)
    state.tool = NS(position=[0.1, 0, 0.21], quaternion=[1, 0, 0, 0])
    monitor.observe(state, None, final=False)
    state.tool = NS(position=[0.14, 0, 0.25], quaternion=[1, 0, 0, 0])
    monitor.observe(state, None, final=False)
    state.measured_joints[-1] = -0.2
    monitor.observe(state, None, final=False)
    with pytest.raises(ArmError, match="Upright"):
        monitor.observe(state, None, final=True)
    state.measured_joints[-1] = 0
    monitor.observe(state, None, final=True)


async def test_general_wrist_task_allows_travel_and_never_replays_lost_admission(rig):
    def guard():
        if rig.start.is_set():
            rig.state.tool = NS(position=[0.13, 0, 0.2], quaternion=[1, 0, 0, 0])

    result = await rig.client.task(IDENTITY, guard, instruction="Move 30 millimeters sideways.")
    assert not result["verified"]
    rig.failure = "lost"
    with pytest.raises(ArmError, match="outcome unknown"):
        await rig.client.task(IDENTITY, guard, instruction="Inspect the bench.")
    assert rig.stops == 1 and sum(r.url.path == "/api/runs" for r in rig.http) == 2
