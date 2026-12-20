"""Run as one process bound to 127.0.0.1. The robot is never enabled or moved on startup.

LABAGENT_SIM=1 swaps the arm and phone for the simulated bench in sim.py.
"""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import tags as tagmod
from .arm import ArmError, check_state, connection
from .auto import Auto

PROJECT = Path(__file__).resolve().parent.parent


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: str
    target_ml: float | None = None


def create_app(root: Path, *, sim: bool | None = None):
    sim = os.getenv("LABAGENT_SIM") == "1" if sim is None else sim
    world = None
    if sim:
        from .sim import SIM_BENCH, SimRobot, World

        world = World()
        robot = SimRobot(world, delay=0.25)
        auto = Auto(root, lambda: robot)
        auto.bench.update(SIM_BENCH)
    else:
        from .robot import RuaRobot

        auto = Auto(root, RuaRobot)

    async def monitor():
        nonlocal arm_status
        import numpy as np

        from .robot import Pose

        while True:
            try:
                async with connection() as (_, arm, identity, _):
                    while True:
                        async with asyncio.timeout(1):
                            s = await arm.state()
                        check_state(s)
                        if not auto.busy:
                            auto.pose = Pose(
                                np.array(s.tool.position, float),
                                list(s.tool.quaternion),
                                list(s.measured_joints),
                                s.gripper_opening,
                            )
                        arm_status = f"{identity['arm']} · {s.mode}"
                        await asyncio.sleep(0.25)
            except ArmError, TimeoutError:
                if not auto.busy:
                    auto.pose = None
                arm_status = "Waiting for fresh arm feedback"

                await asyncio.sleep(1)

    # Hardware starts locked, including after a restart. Reset never starts a task.
    locked = not sim
    stopping = False
    arm_status = "Connecting to RUA" if not sim else None

    def status():
        return auto.state() | {
            "sim": sim,
            "locked": locked,
            "stopping": stopping,
            "arm_status": arm_status,
        }

    def require_unlocked():
        if locked or stopping:
            raise ValueError("Software stop engaged. Inspect the workspace before clearing it.")

    @asynccontextmanager
    async def lifespan(app):
        os.umask(0o077)
        load_dotenv(PROJECT / ".env", interpolate=False)
        load_dotenv(root / "robot.env", interpolate=False)
        load_dotenv(PROJECT / ".labagent/robot.env", interpolate=False)
        feeder = None
        if world is not None:
            from .sim import feed

            feeder = asyncio.create_task(feed(auto, world))
            auto.pose = await robot.read()
        else:
            feeder = asyncio.create_task(monitor())
        try:
            yield
        finally:
            if auto.busy:
                await auto.stop()
            if feeder:
                feeder.cancel()
                await asyncio.gather(feeder, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.auto = auto
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        h = request.headers
        if (
            h.get("origin") not in (None, f"http://{h.get('host')}")
            or h.get("sec-fetch-site") in ("cross-site", "same-site")
            or (request.method != "GET" and h.get("x-labagent") != "1")
        ):
            return JSONResponse({"detail": "Open LabAgent directly on localhost."}, 403)
        if int(h.get("content-length", 0)) > 4_000_000:
            return Response(status_code=413)
        reply = await call_next(request)
        reply.headers["Cache-Control"] = "no-store"
        reply.headers["X-Content-Type-Options"] = "nosniff"
        reply.headers["X-Frame-Options"] = "DENY"
        reply.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return reply

    @app.exception_handler(ArmError)
    @app.exception_handler(ValueError)
    async def refuse(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.get("/api/state")
    async def state():
        view = await asyncio.to_thread(auto.view_state)
        return status() | {"view": view}

    @app.post("/api/phone-frame")
    async def phone_upload(request: Request):
        data = await request.body()
        await asyncio.to_thread(auto.phone.ingest, data)
        return auto.phone.status()

    @app.get("/api/phone-frame")
    async def phone_view():
        if not auto.phone.online:
            raise ValueError("Waiting for the phone camera.")
        info = auto.phone.status()
        return Response(
            auto.phone.jpeg, media_type="image/jpeg", headers={"X-Phone-Seq": str(info["seq"])}
        )

    @app.post("/api/home/save")
    async def save_home():
        require_unlocked()
        auto.home_task(save=True)
        return status()

    @app.post("/api/home/return")
    async def return_home():
        require_unlocked()
        auto.home_task(save=False)
        return status()

    @app.post("/api/calibrate")
    async def calibrate():
        require_unlocked()
        auto.calibrate()
        return status()

    @app.post("/api/start")
    async def start(body: Start):
        require_unlocked()
        auto.start(body.preset, body.target_ml)
        return status()

    @app.post("/api/continue")
    async def proceed():
        require_unlocked()
        auto.confirm()
        return status()

    @app.post("/api/stop")
    async def stop():
        nonlocal locked, stopping
        if stopping:
            raise ValueError("Stop already in progress.")
        locked = not sim
        stopping = True
        try:
            error = await auto.stop()
        finally:
            stopping = False
        if error:
            raise ArmError(error)
        return status()

    @app.post("/api/reset")
    async def reset():
        nonlocal locked
        if stopping or auto.busy or not locked:
            raise ValueError("Reset is only available after a software stop with no active task.")
        locked = False
        auto.mode = "idle"
        auto.message = "Software stop cleared. No task resumed."
        return status()

    @app.get("/tags.svg")
    async def tag_sheet():
        ids = [auto.gripper, *auto.cylinders]
        return Response(tagmod.sheet(ids, auto.bench["tag_size_mm"]), media_type="image/svg+xml")

    app.mount("/", StaticFiles(directory=PROJECT / "static", html=True))
    return app


app = create_app(
    PROJECT / ".labagent" / ("simulation" if os.getenv("LABAGENT_SIM") == "1" else "hardware")
)
