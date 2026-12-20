"""Calibration and preset runs on the simulated bench: real ArUco rendering and detection."""

import asyncio
import json
import math

import cv2
import httpx
import numpy as np
import pytest

from labagent import app, tags
from labagent.auto import Auto, Halt
from labagent.sim import CAMERA, R_CAM, SIM_BENCH, SimRobot, World, feed

LOCAL = {"x-labagent": "1"}


def test_umeyama_recovers_a_similarity():
    rng = np.random.default_rng(1)
    r, _ = np.linalg.qr(rng.normal(size=(3, 3)))
    r *= np.sign(np.linalg.det(r))
    src = rng.normal(size=(8, 3))
    dst = (1.3 * (r @ src.T)).T + [0.1, -0.2, 0.3]
    s, r2, t, rms = tags.umeyama(src, dst)
    assert abs(s - 1.3) < 1e-9 and np.allclose(r2, r) and np.allclose(t, [0.1, -0.2, 0.3]) and rms < 1e-9


def test_detection_gives_relative_positions_within_millimetres():
    world = World()
    img = cv2.imdecode(np.frombuffer(world.render(), np.uint8), cv2.IMREAD_GRAYSCALE)
    found = tags.detect(img, {16: 20, 18: 20, 19: 20}, 66)
    assert set(found) == {16, 18, 19}
    truth = {i: R_CAM.T @ (world.tag_pose(i)[0] - CAMERA) for i in found}
    for a, b in ((16, 18), (18, 19)):
        err = (found[a].position - found[b].position) - (truth[a] - truth[b])
        assert np.linalg.norm(err) < 0.004
    assert abs(found[18].angle) < 1


def test_tag_sheet_is_svg():
    svg = tags.sheet([16, 18, 19], {16: 20, 18: 20, 19: 20})
    assert svg.startswith("<svg") and "ID 16" in svg and "ID 19" in svg


async def bench(tmp_path):
    world = World()
    robot = SimRobot(world)
    auto = Auto(tmp_path, lambda: robot)
    auto.bench.update(SIM_BENCH)
    auto.bench["camera_delay_s"] = 0.12
    auto.bench["pour"]["settle_s"] = 0.3
    task = asyncio.create_task(feed(auto, world, fps=40))
    await asyncio.sleep(0.2)
    return world, robot, auto, task


async def finish(auto, confirm=True, timeout=120):
    async with asyncio.timeout(timeout):
        while auto.busy:
            if confirm and auto.prompt and auto.prompt.get("action"):
                auto.confirm()
            await asyncio.sleep(0.05)


async def test_calibrate_then_pour_on_the_simulated_bench(tmp_path):
    world, robot, auto, task = await bench(tmp_path)
    try:
        auto.calibrate()
        await finish(auto)
        assert auto.mode == "done", auto.message
        assert auto.cal.data["residual_mm"] < 2
        assert [s["status"] for s in auto.steps] == ["done"] * 6
        assert (tmp_path / "calibration.json").is_file()
        assert max(np.linalg.norm(b - a) for _, a, b in robot.moves) <= 0.0251

        home = world.cylinders[18].copy()
        poured_at = {}
        roll_to = robot.roll_to

        async def watch_roll(radians, label="wrist roll"):
            if label == "pour burst 1":
                poured_at["source"] = world.cylinders[18].copy()
            await roll_to(radians, label)

        robot.roll_to = watch_roll
        robot.moves.clear()
        auto.start("pour_1_to_2")
        await finish(auto, confirm=False)
        assert auto.mode == "done", auto.message
        assert [s["status"] for s in auto.steps] == ["done"] * 6
        assert max(np.linalg.norm(b - a) for _, a, b in robot.moves) <= 0.0251
        # Poured above the target with the configured height and side offset.
        over = poured_at["source"] - world.cylinders[19]
        assert 0.128 < over[2] < 0.142 and abs(math.hypot(*over[:2]) - 0.035) < 0.006
        # Poured to the target volume, read from the target's level.
        assert abs(world.ml[19] - 20) < 2.5, world.ml
        assert abs(auto.poured["final_ml"] - 20) < 1.5, auto.poured
        assert any(t.startswith("Move gripper") for t in robot.sent)
        # One run log per Start, with what's needed to troubleshoot the run.
        logs = list((tmp_path / "runs").glob("*_pour_1_to_2.jsonl"))
        assert len(logs) == 1
        events = [json.loads(line) for line in logs[0].read_text().splitlines()]
        kinds = {e["kind"] for e in events}
        assert {"start", "step", "align", "rua", "level", "end"} <= kinds
        assert events[0]["target_ml"] == 20 and events[0]["calibration"]["camera_to_arm"]
        assert events[-1]["kind"] == "end" and events[-1]["outcome"] == "done"
        assert np.linalg.norm(world.cylinders[18] - home) < 0.006 and world.held is None
        assert world.roll == 0
    finally:
        task.cancel()


def test_level_reads_the_simulated_cylinder():
    from labagent import level

    world = World()
    world.ml[19] = 20.0
    img = cv2.imdecode(np.frombuffer(world.render(), np.uint8), cv2.IMREAD_COLOR)
    found = tags.detect(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), {19: 20}, 66)
    spec = {"zero_mm": 15, "top_mm": 95, "half_width_mm": 7, "ml_per_mm": 0.5}
    got = level.measure(img, found[19].corners, 20, spec)
    assert got["ml"] is not None and abs(got["ml"] - 20) < 1.5, got
    world.ml[19] = 0.0
    img = cv2.imdecode(np.frombuffer(world.render(), np.uint8), cv2.IMREAD_COLOR)
    empty = level.measure(img, found[19].corners, 20, spec)["ml"]
    assert empty is None or empty < 2.5


async def test_lost_tag_halts_without_further_motion(tmp_path):
    world, _robot, auto, task = await bench(tmp_path)
    try:
        auto.calibrate()
        await finish(auto)
        world.hidden.add(18)
        auto.start("pour_1_to_2")
        await finish(auto, confirm=False)
        assert auto.mode == "error" and "cylinder 1 (tag 18)" in auto.message
        assert auto.steps[0]["status"] == "failed"
    finally:
        task.cancel()


async def test_stop_halts_a_run_and_the_arm(tmp_path):
    _world, robot, auto, task = await bench(tmp_path)
    try:
        auto.calibrate()
        await finish(auto)
        robot.delay = 0.05
        robot.moves.clear()
        auto.start("pour_1_to_2")
        async with asyncio.timeout(30):
            while len(robot.moves) < 3:
                await asyncio.sleep(0.02)
        await auto.stop()
        count = len(robot.moves)
        await asyncio.sleep(0.5)
        assert auto.mode == "stopped" and robot.stopped and len(robot.moves) == count
        log = next((tmp_path / "runs").glob("*.jsonl")).read_text().splitlines()
        assert json.loads(log[-1])["outcome"] == "stopped"
    finally:
        task.cancel()


async def test_jumping_readings_halt(tmp_path):
    world, _robot, auto, task = await bench(tmp_path)
    try:
        auto.bench["max_spread_mm"] = 0.01
        with pytest.raises(Halt, match="jumping|Lost"):
            world.tcp = world.tcp.copy()

            async def wobble():
                while True:
                    world.tcp = world.tcp + np.array([0.004, 0, 0]) * (
                        1 if np.random.rand() > 0.5 else -1
                    )
                    await asyncio.sleep(0.02)

            w = asyncio.create_task(wobble())
            try:
                await auto.observe([16], frames=6)
            finally:
                w.cancel()
    finally:
        task.cancel()


async def test_api_controls(tmp_path):
    api = app.create_app(tmp_path, sim=True)
    auto = api.state.auto
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://127.0.0.1:8810"
    ) as c:
        assert (await c.post("/api/stop")).status_code == 403
        assert (await c.get("/api/state", headers={"origin": "https://evil.example"})).status_code == 403
        state = (await c.get("/api/state")).json()
        assert state["mode"] == "idle" and not state["calibrated"] and len(state["presets"]) == 2
        assert (
            await c.post("/api/start", headers=LOCAL, json={"preset": "pour_1_to_2"})
        ).status_code == 409
        assert (await c.post("/api/phone-frame", headers=LOCAL, content=b"nope")).status_code == 409
        frame = World().render()
        assert (await c.post("/api/phone-frame", headers=LOCAL, content=frame)).json()["online"]
        view = (await c.get("/api/state")).json()["view"]
        assert sorted(t["id"] for t in view["tags"]) == [16, 18, 19]
        assert (await c.get("/api/phone-frame")).content == frame
        assert (await c.post("/api/continue", headers=LOCAL)).status_code == 409
        assert (await c.post("/api/stop", headers=LOCAL)).json()["mode"] == "stopped"
        assert (await c.get("/tags.svg")).text.startswith("<svg")
        assert auto.phone.online
