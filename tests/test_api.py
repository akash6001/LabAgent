"""In-process HTTP coverage. Skip the application lifespan so no device probe runs."""

import asyncio
import io
import time
import zipfile
from unittest.mock import AsyncMock
from uuid import uuid4

import cv2
import httpx
import numpy as np
import pytest

from labagent import app
from labagent.bench import FRESH_SECONDS, PAIR_SECONDS, PHONE_SECONDS, Bench

LOCAL = {"x-labagent": "1"}
FRAME = cv2.imencode(".jpg", np.full((100, 120), 150, np.uint8))[1].tobytes()
PHONE = cv2.imencode(".jpg", np.full((90, 160), 55, np.uint8))[1].tobytes()


@pytest.fixture
def bench(tmp_path):
    instance = Bench(tmp_path)
    try:
        yield instance
    finally:
        instance.book.db.close()


@pytest.fixture
async def client(bench, tmp_path):
    api = app.create_app(tmp_path)
    api.state.bench = bench
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1:8010"
    ) as http:
        yield http


async def test_local_access_controls(client):
    assert (await client.get("/api/state", headers={"host": "other.example"})).status_code == 400
    assert (
        await client.get("/api/state", headers={"origin": "https://other.example"})
    ).status_code == 403
    assert (await client.get("/api/state", headers={"sec-fetch-site": "cross-site"})).status_code == 403
    assert (await client.post("/api/command", json={"action": "stop"})).status_code == 403
    response = await client.get("/api/state", headers={"origin": "http://127.0.0.1:8010"})
    assert response.status_code == 200 and not response.json()["latched"]
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-frame-options"] == "DENY"


async def test_operator_confirmation_and_latch(client):
    async def command(action, **fields):
        return await client.post("/api/command", headers=LOCAL, json={"action": action, **fields})

    assert (await command("approve", source="panel")).status_code == 409
    assert (await command("approve", source="panel", operation="lift", checked=True)).status_code == 409
    assert (await command("pour")).status_code == 409
    assert (await command("stop")).status_code == 200
    assert (await command("reset")).status_code == 409
    assert (await command("reset", checked=True)).json()["approved"] == 0
    assert (await command("new", mass=-2)).status_code == 422


async def test_viewer_progress_is_read_only(client, bench, monkeypatch):
    progress = {"state": "running", "tools": [{"name": "observe_robot", "status": "returned"}]}
    snapshot = AsyncMock(return_value=progress)
    monkeypatch.setattr(app, "current_task", snapshot)
    bench._request_motion = AsyncMock()
    response = await client.get("/api/viewer-run")
    assert response.json() == progress
    assert response.headers["cache-control"] == "no-store"
    snapshot.assert_awaited_once_with()
    bench._request_motion.assert_not_awaited()


async def test_viewer_submission_validates_before_reserving(client, bench):
    route = "/api/viewer-task"
    data = {"request_id": str(uuid4()), "instruction": "  Inspect the workspace, then stop.  "}
    result = {"message": "Viewer task ended.", "verified": False}
    bench._request_motion = AsyncMock(return_value=result)
    assert (await client.post(route, json=data)).status_code == 403
    for extra in (
        {"instruction": " \t "},
        {"instruction": "x" * 1501},
        {"instruction": 42},
        {"request_id": "bad"},
        {"source": "voice"},
    ):
        assert (await client.post(route, headers=LOCAL, json=data | extra)).status_code == 422
    assert (await client.post(route, headers=LOCAL, json=data)).json() == result
    bench._request_motion.assert_awaited_once_with(
        "viewer_task", {"instruction": data["instruction"].strip()}, source="terminal"
    )


async def test_viewer_duplicate_blocked_inflight_and_after_failure(client, bench):
    started, finish = asyncio.Event(), asyncio.Event()

    async def uncertain(*args, **kwargs):
        started.set()
        await finish.wait()
        raise app.ArmError("Result uncertain.")

    bench._request_motion = AsyncMock(side_effect=uncertain)
    data = {"request_id": str(uuid4()), "instruction": "Inspect the workspace."}
    route = "/api/viewer-task"
    pending = asyncio.create_task(client.post(route, headers=LOCAL, json=data))
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        duplicate = data | {"request_id": data["request_id"].upper(), "instruction": "Different task"}
        response = await asyncio.wait_for(client.post(route, headers=LOCAL, json=duplicate), timeout=2)
        assert response.status_code == 409 and "already received" in response.json()["detail"]
    finally:
        finish.set()
    assert (await pending).json()["detail"] == "Result uncertain."
    assert (await client.post(route, headers=LOCAL, json=data)).status_code == 409
    bench._request_motion.assert_awaited_once()


@pytest.mark.parametrize(
    "instruction", ["STOP!", "Please stop now.", "halt", "abort", "cancel", "pause"]
)
async def test_viewer_stop_bypasses_motion_dispatch(client, bench, instruction):
    bench._request_motion = AsyncMock()
    data = {"request_id": str(uuid4()), "instruction": instruction}
    response = await client.post("/api/viewer-task", headers=LOCAL, json=data)
    assert response.status_code == 200 and bench.latched
    bench._request_motion.assert_not_awaited()


async def test_frame_mode_changes_clear_baseline(client):
    assert (await client.get("/api/snapshot")).status_code == 409
    assert (await client.post("/api/frame", headers=LOCAL, content=b"oops")).status_code == 409
    assert (await client.post("/api/frame", headers=LOCAL, content=FRAME)).status_code == 200
    assert (await client.get("/api/snapshot")).content == FRAME
    assert (await client.get("/api/state")).json()["camera_source"] == "usb"
    await client.post("/api/command", headers=LOCAL, json={"action": "observe"})
    assert (await client.get("/api/state")).json()["baseline"]
    for source, code in [("unknown", 409), ("wrist", 200)]:
        response = await client.post(
            "/api/frame", headers=LOCAL | {"x-camera-source": source}, content=FRAME
        )
        assert response.status_code == code
    state = (await client.get("/api/state")).json()
    assert state["camera_source"] == "wrist" and not state["baseline"]
    response = await client.post("/api/command", headers=LOCAL, json={"action": "calibrate"})
    assert response.status_code == 409 and "USB" in response.json()["detail"]


async def test_close_camera_invalidates_motion_input_until_new_upload(client, bench):
    headers = LOCAL | {"x-camera-source": "wrist"}
    assert (
        await client.post("/api/frame", headers=headers, content=b"\xff\xd8invalid")
    ).status_code == 409
    assert bench.input is None
    await client.post("/api/frame", headers=headers, content=FRAME)
    assert bench.fresh
    assert (await client.delete("/api/frame")).status_code == 403
    assert (await client.delete("/api/frame", headers=LOCAL)).status_code == 200
    assert bench.input is None and not bench.fresh
    assert (await client.get("/api/snapshot")).status_code == 409
    await client.post("/api/frame", headers=headers, content=FRAME)
    assert bench.input == "wrist" and bench.fresh


async def test_frame_switch_preserves_inflight_or_calibrated_usb_input(client, bench):
    await client.post("/api/frame", headers=LOCAL, content=FRAME)
    headers = LOCAL | {"x-camera-source": "wrist"}
    async with bench._frames:
        assert (await client.post("/api/frame", headers=headers, content=FRAME)).status_code == 409
    assert bench.input == "usb"
    bench.camera = object()
    assert (await client.post("/api/frame", headers=headers, content=FRAME)).status_code == 409
    assert bench.input == "usb" and bench.frame == FRAME


async def test_latest_phone_reference_survives_gap_without_faking_liveness(client, bench):
    await bench.ingest_phone(PHONE)
    bench.phone_time -= 15
    assert not bench.phone_frame() and not bench.paired_phone()
    res = await client.get("/api/phone-frame?latest=true")
    assert res.content == PHONE and int(res.headers["x-phone-age-ms"]) >= 15000
    await bench.ingest_phone(FRAME)
    assert bench.phone_reference()[0] == FRAME


async def test_phone_ingestion_has_independent_frames_sequence_and_expiry(client, bench):
    path = "/api/phone-frame"
    assert (await client.get(path)).status_code == 409
    assert (await client.post(path, content=PHONE)).status_code == 403
    assert (await client.get("/api/state")).json()["phone"] == {
        "online": False,
        "seq": 0,
        "age_ms": None,
    }
    await client.post("/api/frame", headers=LOCAL | {"x-camera-source": "wrist"}, content=FRAME)
    wrist_stamp = bench.sighted
    upload = await client.post(path, headers=LOCAL, content=PHONE)
    assert upload.status_code == 200 and upload.json()["online"] and upload.json()["seq"] == 1
    for bad in (
        b"not a JPEG",
        b"\xff\xd8\xffbroken\xff\xd9",
        PHONE[:-2],
        b"\xff\xd8\xff" + b"x" * 2_097_152 + b"\xff\xd9",
    ):
        assert (await client.post(path, headers=LOCAL, content=bad)).status_code == 409
    response = await client.get(path)
    assert response.content == PHONE and response.headers["content-type"] == "image/jpeg"
    assert response.headers["x-phone-seq"] == "1"
    assert 0 <= int(response.headers["x-phone-age-ms"]) < PHONE_SECONDS * 1000
    assert response.headers["cache-control"] == "no-store"
    assert bench.sighted == wrist_stamp and bench.input == "wrist"
    assert (await client.get("/api/snapshot")).content == FRAME
    bench.phone_time -= PHONE_SECONDS
    assert (await client.get(path)).status_code == 409
    assert not (await client.get("/api/state")).json()["phone"]["online"]
    assert (await client.post(path, headers=LOCAL, content=PHONE)).json()["seq"] == 2


async def test_compare_views_requires_a_fresh_wrist_phone_pair(client, bench, monkeypatch):
    describe = AsyncMock(return_value="Both images show the cylinder.")
    monkeypatch.setattr("labagent.bench.describe", describe)
    original = bench.book.entries()

    async def compare():
        return await client.post("/api/command", headers=LOCAL, json={"action": "compare_views"})

    await client.post("/api/frame", headers=LOCAL, content=FRAME)
    await client.post("/api/phone-frame", headers=LOCAL, content=PHONE)
    assert (await compare()).status_code == 409  # USB does not substitute for the wrist.
    await client.post("/api/frame", headers=LOCAL | {"x-camera-source": "wrist"}, content=FRAME)
    for wrist_age, phone_age in (
        (PAIR_SECONDS + 0.05, 0),
        (0, PAIR_SECONDS + 0.05),
        (PHONE_SECONDS - 0.1, PHONE_SECONDS + 0.05),
        (FRESH_SECONDS + 0.05, PHONE_SECONDS - 0.1),
    ):
        now = time.monotonic()
        bench.sighted, bench.phone_time = now - wrist_age, now - phone_age
        assert (await compare()).status_code == 409
    describe.assert_not_awaited()
    assert bench.book.entries() == original

    bench.sighted = bench.phone_time = time.monotonic()
    response = await compare()
    assert response.status_code == 200
    assert response.json()["views"] == ["wrist", "phone"] and response.json()["verified"] is False
    describe.assert_awaited_once_with(FRAME, phone=PHONE)
    vision, reference = (await client.get("/api/notebook")).json()["entries"][:2]
    assert vision["kind"] == "vision" and reference["kind"] == "reference"
    assert (await client.get(f"/api/evidence/{vision['image']}")).content == FRAME
    assert (await client.get(f"/api/evidence/{reference['image']}")).content == PHONE


async def test_notebook_and_evidence_download(client):
    await client.post("/api/frame", headers=LOCAL, content=FRAME)
    await client.post("/api/command", headers=LOCAL, json={"action": "observe"})
    notebook = (await client.get("/api/notebook")).json()
    image = notebook["entries"][0]["image"]
    assert (await client.get(f"/api/evidence/{image}")).content == FRAME
    assert (await client.get("/api/evidence/unknown.jpg")).status_code == 404
    assert (await client.get("/api/reports/999")).status_code == 404
    rid = (await client.post("/api/command", headers=LOCAL, json={"action": "report"})).json()[
        "report_id"
    ]
    report = await client.get(f"/api/reports/{rid}")
    assert image in report.text
    download = await client.get(f"/api/reports/{rid}?download=true")
    assert download.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(download.content)) as archive:
        assert archive.read("report.md") == report.content
        assert archive.read("evidence/" + image) == FRAME


@pytest.fixture
def cameras(monkeypatch, client):
    monkeypatch.setenv("RUA_API_URL", "https://example.test")
    monkeypatch.setenv("RUA_ROBOT", "arm-1")
    monkeypatch.delenv("RUA_CAMERA", raising=False)
    monkeypatch.setattr(app, "_token", AsyncMock(return_value="robot-grant"))
    rooms = [{"name": "left-wrist", "server_url": "wss://test.livekit.cloud", "token": "media-grant"}]

    def grant(request):
        assert str(request.url) == "https://example.test/v1/robots/arm-1/media/access-token"
        assert request.headers["Authorization"] == "Bearer robot-grant"
        return httpx.Response(200, json={"shared_cameras": rooms, "other": "ignored"})

    original = httpx.AsyncClient
    monkeypatch.setattr(
        app.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(grant), **kw)
    )
    return rooms


async def test_wrist_grant_scope(client, cameras, monkeypatch):
    assert (await client.get("/api/rua-camera")).status_code == 403
    app._token.assert_not_awaited()
    result = await client.get("/api/rua-camera", headers=LOCAL)
    assert result.json() == cameras[0] and "robot-grant" not in result.text
    cameras.append({**cameras[0], "name": "right-wrist", "token": "second-grant"})
    assert (await client.get("/api/rua-camera", headers=LOCAL)).status_code == 409
    monkeypatch.setenv("RUA_CAMERA", "right-wrist")
    assert (await client.get("/api/rua-camera", headers=LOCAL)).json() == cameras[1]


async def test_wrist_rejects_unexpected_origin_and_missing_grant(client, cameras):
    for url in ("ws://test.livekit.cloud", "wss://other.example", "wss://user@test.livekit.cloud"):
        cameras[0]["server_url"] = url
        response = await client.get("/api/rua-camera", headers=LOCAL)
        assert response.status_code == 409 and "media-grant" not in response.text
    cameras[0]["server_url"] = "wss://test.livekit.cloud"
    for bad_token in ("", "  ", None):
        cameras[0]["token"] = bad_token
        assert (await client.get("/api/rua-camera", headers=LOCAL)).status_code == 409
    del cameras[0]["token"]
    assert (await client.get("/api/rua-camera", headers=LOCAL)).status_code == 409


async def test_old_console_must_refresh_before_direct_voice(client, bench):
    bench.live.connect = AsyncMock(return_value="sdp-answer")
    await client.post("/api/frame", headers=LOCAL, content=FRAME)
    old = await client.post("/api/live", headers=LOCAL, content="sdp-offer")
    assert old.status_code == 409 and "Refresh" in old.json()["detail"]
    bench.live.connect.assert_not_awaited()
    headers = LOCAL | {"x-labagent-voice": "astra-v4"}
    new = await client.post("/api/live", headers=headers, content="sdp-offer")
    assert new.text == "sdp-answer"
    bench.live.connect.assert_awaited_once_with("sdp-offer")


async def test_notebook_measurements_and_edit_history(client):
    async def command(action, **fields):
        return await client.post("/api/command", headers=LOCAL, json={"action": action, **fields})

    async def book():
        return (await client.get("/api/notebook")).json()

    assert (await book())["points"] == []
    assert (await command("new", bubbles=0.5)).status_code == 422
    assert (await command("new", vinegar_ml=-1)).status_code == 422
    await command("new", title="Blank", vinegar_ml=0, bubbles=0)
    rid = (await command("report")).json()["report_id"]
    path = f"/api/reports/{rid}"
    chart = await client.get(path + "/chart.svg")
    assert chart.status_code == 200 and chart.headers["content-type"] == "image/svg+xml"
    assert "vinegar-bubbles.svg" in (await client.get(path)).text
    current = (await book())["current"]
    await command("update_trial", trial=current, title="A", vinegar_ml=11.5, bubbles=20, mass=2)
    assert (await book())["points"] == [{"id": current, "title": "A", "vinegar_ml": 11.5, "bubbles": 20}]
    with zipfile.ZipFile(io.BytesIO((await client.get(path + "?download=true")).content)) as archive:
        assert archive.read("vinegar-bubbles.svg") == chart.content
    note = (await command("note", trial=current, note="First")).json()["entry_id"]
    await command("update_note", entry_id=note, note="Revised")
    assert (await book())["entries"][0]["message"] == "Revised"
    await command("delete_note", entry_id=note)
    assert not any(e["id"] == note for e in (await book())["entries"])
    log = (await book())["entries"][-1]["id"]
    assert (await command("delete_note", entry_id=log)).status_code == 409
    await command("archive", trial=current)
    assert not (await book())["points"]
    assert (await command("note", trial=current, note="Hidden")).status_code == 409
    await command("restore", trial=current)
    assert (await book())["points"][0]["bubbles"] == 20
