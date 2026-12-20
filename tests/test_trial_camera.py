"""Offline trial capture tests using an in-memory HTTP transport."""

from types import SimpleNamespace

import cv2
import httpx
import numpy as np
import pytest

from labagent import trial_camera
from labagent.arm import ArmError
from labagent.trial_camera import TrialCamera


def jpeg(value):
    return cv2.imencode(".jpg", np.full((16, 16), value, dtype=np.uint8))[1].tobytes()


@pytest.fixture
async def feed(monkeypatch):
    monkeypatch.delenv("RUA_CAMERA", raising=False)
    now = 1_900_000_000_000_000_000
    monkeypatch.setattr(
        trial_camera, "time", SimpleNamespace(time_ns=lambda: now, monotonic=lambda: 20.0)
    )
    bench = SimpleNamespace(phone_time=19.9)
    current = SimpleNamespace(
        bench=bench,
        link={
            "online": True,
            "arm": "left",
            "robot": "assigned",
            "mode": "disabled",
            "can_control": False,
            "age_ms": 35,
            "clock_offset_ms": 275,
        },
        session={
            "id": "session",
            "robot_id": "assigned",
            "recording": "recording",
            "phase": {"state": "active"},
            "devices": [{"kind": "arm", "name": "left"}, {"kind": "camera", "name": "wrist_cam"}],
        },
        corrected=now + 275_000_000,
        stamp=now + 175_000_000,
        phone=jpeg(100),
        wrist=jpeg(120),
        requests=[],
        status=200,
        switch=False,
    )
    bench.phone_frame = lambda: current.phone

    def handle(request):
        assert request.method == "GET"
        current.requests.append(request.url.path)
        if request.url.path == "/api/session":
            return httpx.Response(200, json=current.session)
        assert request.url.path == "/api/cameras/wrist_cam"
        if current.switch:
            current.session["id"] = "other"
        headers = {"Content-Type": "image/jpeg"}
        if current.stamp is not None:
            headers["x-captured-at-unix-ns"] = str(current.stamp)
        return httpx.Response(current.status, headers=headers, content=current.wrist)

    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:8793", transport=httpx.MockTransport(handle), trust_env=False
    ) as viewer:
        current.camera = TrialCamera(
            viewer, bench, SimpleNamespace(snapshot=lambda: current.link.copy())
        )
        yield current


async def test_browser_gap_uses_acquisition_time_and_rejects_replayed_frame(feed):
    from unittest.mock import AsyncMock

    bench = feed.bench
    bench.input, bench.camera, bench.latched = "wrist", None, False
    bench.sighted = 18.5
    bench.ingest = AsyncMock()
    assert await feed.camera.refresh_wrist()
    bench.ingest.assert_awaited_once_with(feed.wrist, "wrist", captured=pytest.approx(19.9))
    bench.sighted = 19.95
    assert not await feed.camera.refresh_wrist()
    bench.sighted = 18.5
    feed.switch = True
    assert not await feed.camera.refresh_wrist()
    bench.ingest.assert_awaited_once()


async def test_recovery_requires_connected_wrist_and_never_overrides_off_or_usb(feed):
    from unittest.mock import AsyncMock

    bench = feed.bench
    bench.input, bench.camera, bench.latched = None, None, True
    bench.sighted = 0
    bench.ingest = AsyncMock()
    assert not await feed.camera.refresh_wrist()
    assert not feed.requests
    bench.input = "wrist"
    assert await feed.camera.refresh_wrist()
    assert bench.latched
    bench.input = "usb"
    assert not await feed.camera.refresh_wrist()
    bench.ingest.assert_awaited_once_with(feed.wrist, "wrist", captured=pytest.approx(19.9))


async def test_read_only_disabled_arm_accepts_clock_corrected_pair(feed):
    assert await feed.camera.sample() == (feed.wrist, feed.phone, feed.session, feed.link)
    assert feed.requests == ["/api/session", "/api/cameras/wrist_cam", "/api/session"]


async def test_timestamps_must_both_advance_but_static_scenes_are_valid(feed):
    await feed.camera.sample()
    feed.stamp += 10_000_000
    with pytest.raises(ArmError, match="newer"):
        await feed.camera.sample()
    feed.bench.phone_time += 0.01
    await feed.camera.sample()
    feed.bench.phone_time += 0.01
    with pytest.raises(ArmError, match="newer"):
        await feed.camera.sample()
    feed.stamp += 10_000_000
    await feed.camera.sample()


@pytest.mark.parametrize("age", [-0.1, 1.5, 0.9])
@pytest.mark.parametrize("source", ["wrist", "phone"])
async def test_stale_future_and_misaligned_frames_refused(feed, age, source):
    if source == "wrist":
        feed.stamp = feed.corrected - int(age * 1e9)
    else:
        feed.bench.phone_time = 20 - age
    with pytest.raises(ArmError, match="stale|far apart"):
        await feed.camera.sample()


@pytest.mark.parametrize(
    "case", ["duplicate", "invalid", "missing", "session_change", "http", "no_stamp"]
)
async def test_invalid_images_and_viewer_failures_are_sanitized(feed, case):
    if case == "duplicate":
        feed.phone = feed.wrist
    elif case == "invalid":
        feed.wrist = b"\xff\xd8\xffsecret\xff\xd9"
    elif case == "missing":
        feed.phone = None
    elif case == "session_change":
        feed.switch = True
    elif case == "http":
        feed.status, feed.wrist = 401, b"private secret"
    else:
        feed.stamp = None
    with pytest.raises(ArmError) as error:
        await feed.camera.sample()
    assert "secret" not in str(error.value)


@pytest.mark.parametrize(
    "case", ["offline", "stale", "robot", "arm", "camera", "duplicate_arm", "recording", "phase", "path"]
)
async def test_invalid_assignment_prevents_camera_request(feed, case):
    devices = feed.session["devices"]
    if case == "offline":
        feed.link["online"] = False
    elif case == "stale":
        feed.link["age_ms"] = 751
    elif case == "robot":
        feed.session["robot_id"] = "other"
    elif case == "arm":
        feed.link["arm"] = "right"
    elif case == "camera":
        devices.append({"kind": "camera", "name": "second_wrist"})
    elif case == "duplicate_arm":
        devices.append(devices[0])
    elif case == "recording":
        feed.session["recording"] = None
    elif case == "phase":
        feed.session["phase"]["state"] = "ended"
    else:
        devices[1]["name"] = "wrist/../../other"
    with pytest.raises(ArmError):
        await feed.camera.sample()
    assert feed.requests == ["/api/session"]


async def test_explicit_wrist_selection_disambiguates_cameras(feed, monkeypatch):
    feed.session["devices"].append({"kind": "camera", "name": "second_wrist"})
    monkeypatch.setenv("RUA_CAMERA", "wrist_cam")
    await feed.camera.sample()
