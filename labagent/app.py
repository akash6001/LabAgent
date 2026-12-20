"""Run as one process bound to 127.0.0.1. The robot is never enabled on startup."""

import asyncio
import io
import os
import re
import zipfile
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .arm import ArmError, _token
from .beaker import Beaker
from .bench import Bench
from .runner import current_task
from .telemetry import Telemetry
from .timebase import maintain
from .trial_cli import serve
from .trials import TrialSupervisor

PROJECT = Path(__file__).resolve().parent.parent


async def wrist_access():
    """Return a short-lived media grant, never the RUA access token."""
    server = os.environ.get("RUA_API_URL", "").rstrip("/")
    robot = os.environ.get("RUA_ROBOT", "")
    if not server.startswith("https://") or not re.fullmatch(r"[a-zA-Z0-9_-]+", robot):
        raise ArmError("Select the assigned robot first.")
    headers = {"Authorization": "Bearer " + await _token(server), "X-Rua-Client-Version": "0.3.0"}
    try:
        async with httpx.AsyncClient(timeout=7) as client:
            response = await client.get(
                f"{server}/v1/robots/{robot}/media/access-token", headers=headers
            )
        response.raise_for_status()
        rooms = response.json()["shared_cameras"]
        name = os.getenv("RUA_CAMERA")
        candidates = (
            [r for r in rooms if r["name"] == name]
            if name
            else [r for r in rooms if "wrist" in r["name"].lower()]
        )
        if len(candidates) != 1:
            raise ArmError("Choose the published wrist camera with RUA_CAMERA and restart.")
        camera = candidates[0]
        url = urlsplit(camera["server_url"])
        if not isinstance(camera["token"], str) or not camera["token"].strip():
            raise ArmError("Empty LiveKit camera grant. Reconnect RUA.")
        if (
            url.scheme != "wss"
            or url.username is not None
            or not (url.hostname or "").endswith(".livekit.cloud")
        ):
            raise ArmError("Unexpected LiveKit media origin.")
        return {key: camera[key] for key in ("name", "server_url", "token")}
    except (KeyError, TypeError, ValueError, httpx.HTTPError) as exc:
        raise ArmError(
            "Cannot access the wrist camera. Check RUA Cloud sign-in and the published feed."
        ) from exc


class ViewerTask(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    instruction: str = Field(strict=True, min_length=1, max_length=1500)
    request_id: UUID


class Command(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    action: str
    source: str = ""
    operation: str = "pour"
    checked: bool = False
    pose: str = ""
    close: float | None = None
    held_min: float | None = None
    held_max: float | None = None
    note: str = Field(default="", max_length=2000)
    mass: float | None = Field(default=None, gt=0)
    trial: int | None = Field(default=None, gt=0)
    entry_id: int | None = Field(default=None, gt=0)
    title: str = Field(default="", max_length=160)
    vinegar_ml: float | None = Field(default=None, ge=0)
    bubbles: int | None = Field(default=None, strict=True, ge=0)


class BeakerCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    action: str
    quad: list[list[float]] | None = None
    size: list[int] | None = None
    mode: str | None = None
    ml_bottom: float | None = Field(default=None, ge=0)
    ml_top: float | None = Field(default=None, gt=0)
    beaker_tag_id: int | None = None
    stage: int | None = None
    ok: bool | None = None
    actual_ml: float | None = Field(default=None, ge=0)


def create_app(root: Path):
    @asynccontextmanager
    async def lifespan(app):
        os.umask(0o077)
        load_dotenv(PROJECT / ".env", interpolate=False)
        load_dotenv(root / "robot.env", interpolate=False)
        bench = app.state.bench = Bench(root)
        app.state.telemetry = Telemetry()
        trials = app.state.trials = TrialSupervisor(bench, app.state.telemetry)
        bench.refresh_wrist = trials.camera.refresh_wrist
        wrist_watch = asyncio.create_task(bench.wrist_watch())
        clock = asyncio.create_task(maintain()) if os.getenv("LABAGENT_WSL_CHRONY") == "1" else None
        stream = asyncio.create_task(app.state.telemetry.run())
        watchdog = asyncio.create_task(bench.monitor())
        first = asyncio.create_task(bench.probe())
        try:
            async with serve(root, trials):
                yield
        finally:
            await trials.close()
            if bench.busy:
                try:
                    await bench.stop("Console closing.")
                finally:
                    await asyncio.gather(bench.motion, return_exceptions=True)
            await bench.live.close()
            tasks = [watchdog, first, stream, wrist_watch]
            if clock:
                tasks.append(clock)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            bench.book.db.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.beaker = Beaker(root)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    viewer_requests: set[UUID] = set()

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
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; media-src 'self' blob:; "
            "worker-src 'self' blob:; connect-src 'self' wss://*.livekit.cloud https://*.livekit.cloud; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        )
        return reply

    @app.exception_handler(ArmError)
    @app.exception_handler(ValueError)
    async def refuse(request, exc):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.get("/api/state")
    async def status():
        b = app.state.bench
        link = getattr(app.state, "telemetry", None)
        trials = getattr(app.state, "trials", None)
        return b.status() | {
            "dry_trial": trials.state if trials else {"enabled": False},
            "entries": b.book.entries(limit=12),
            "link": link.snapshot() if link else None,
        }

    @app.get("/api/scene")
    async def scene():
        return app.state.telemetry.scene()

    @app.get("/api/viewer-run")
    async def viewer_run():
        return await current_task()

    @app.post("/api/viewer-task")
    async def viewer_task(task: ViewerTask):
        # Reserve before the first await. Even an uncertain result must never trigger a replay.
        if task.request_id in viewer_requests:
            raise HTTPException(409, "Request already received. Check the arm and viewer.")
        viewer_requests.add(task.request_id)
        b = app.state.bench
        if re.match(
            r"^(?:please[\s,]+)?(?:emergency\s+)?(?:stop|halt|abort|cancel|pause)\b",
            task.instruction,
            re.IGNORECASE,
        ):
            return await b.stop("Operator requested stop from the terminal.")
        return await b._request_motion(
            "viewer_task", {"instruction": task.instruction}, source="terminal"
        )

    @app.get("/model/{arm}/{asset:path}")
    async def model(arm: str, asset: str):
        """Load the assigned viewer model and its meshes, never arbitrary viewer URLs."""
        if (
            not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", arm)
            or arm != app.state.telemetry.snapshot()["arm"]
            or not re.fullmatch(r"robot\.urdf|(?:soft-gripper-camera/)?[A-Za-z0-9_-]+\.stl", asset)
        ):
            raise HTTPException(404)
        if asset.endswith(".stl"):
            mesh = PROJECT / ".tools/rua/robots/so101" / asset
            if not mesh.is_file():
                raise HTTPException(404)
            return FileResponse(mesh, media_type="model/stl")
        # RUA selects the gripper and camera assembly for the physical arm.
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=6) as client:
                res = await client.get(f"http://127.0.0.1:8793/model/{arm}/robot.urdf")
            res.raise_for_status()
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Start the assigned RUA viewer on port 8793.") from exc
        return Response(res.content, media_type="application/xml")

    bundle = PROJECT / ".tools/labagent-scene"
    if bundle.is_dir():
        app.mount("/scene-assets", StaticFiles(directory=bundle), name="scene-assets")

    @app.get("/api/rua-camera")
    async def camera(request: Request):
        if request.headers.get("x-labagent") != "1":
            raise HTTPException(403)
        return await wrist_access()

    @app.get("/vendor/livekit.js")
    async def sdk():
        bundle = PROJECT / ".tools/rua/node_modules/livekit-client/dist/livekit-client.esm.mjs"
        if not bundle.exists():
            raise HTTPException(503, "Build the RUA viewer first.")
        return FileResponse(bundle, media_type="text/javascript")

    @app.get("/api/notebook")
    async def notebook(trial: int | None = None):
        book = app.state.bench.book
        trials = book.trials()
        if trial is not None and not any(row["id"] == trial for row in trials):
            raise HTTPException(404, "Trial is archived or unavailable.")
        return {
            "current": book.trial,
            "trials": trials,
            "archived": book.trials(archived=True),
            "entries": book.entries(trial),
            "points": book.chart_data(),
        }

    @app.get("/api/reports/{rid}/chart.svg")
    async def chart(rid: int):
        book = app.state.bench.book
        if not book.get_report(rid) or not (svg := book.get_chart(rid)):
            raise HTTPException(404, "Chart not found.")
        return Response(svg, media_type="image/svg+xml")

    @app.get("/api/reports/{rid}")
    async def report(rid: int, download: bool = False):
        book = app.state.bench.book
        body = book.get_report(rid)
        if body is None:
            raise HTTPException(404, "Report not found.")
        if not download:
            return PlainTextResponse(body)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("report.md", body)
            if svg := book.get_chart(rid):
                archive.writestr("vinegar-bubbles.svg", svg)
            for name in set(re.findall(r"\(evidence/([a-f0-9]{32}\.jpg)\)", body)):
                archive.write(book.media / name, "evidence/" + name)
        return Response(
            buf.getvalue(),
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="labagent-{rid}.zip"'},
        )

    @app.get("/api/evidence/{filename}")
    async def evidence(filename: str):
        path = app.state.bench.book.media / filename
        if not re.fullmatch(r"[a-f0-9]{32}\.jpg", filename) or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/api/snapshot")
    async def snapshot():
        b = app.state.bench
        b.check_camera()
        return Response(b.frame, media_type="image/jpeg")

    @app.post("/api/phone-frame")
    async def phone_upload(request: Request):
        b = app.state.bench
        await b.ingest_phone(await request.body())
        return b.phone_status()

    @app.get("/api/phone-frame")
    async def phone_view(latest: bool = False):
        b = app.state.bench
        reference = b.phone_reference() if latest else None
        jpeg = reference[0] if reference else b.phone_frame()
        if not jpeg:
            raise ArmError("Waiting for a live phone camera.")
        info = b.phone_status()
        return Response(
            jpeg,
            media_type="image/jpeg",
            headers={"X-Phone-Seq": str(info["seq"]), "X-Phone-Age-Ms": str(info["age_ms"])},
        )

    def phone_sample():
        b = app.state.bench
        jpeg = b.phone_frame()
        return (jpeg, b.phone_seq) if jpeg else None

    @app.get("/api/beaker")
    async def beaker_state():
        """Level and tilt read from the latest phone frame. Read-only; never moves the arm."""
        k = app.state.beaker
        sample = phone_sample()
        if sample:
            await asyncio.to_thread(k.analyse, *sample)
        else:
            k.clear()
        return k.status(bool(sample))

    @app.post("/api/beaker")
    async def beaker_command(cmd: BeakerCommand):
        k = app.state.beaker
        if cmd.action == "box":
            if cmd.quad is None or cmd.size is None or len(cmd.size) != 2:
                raise ValueError("The beaker box needs four corner points and the frame size.")
            sample = phone_sample()
            if not sample:
                raise ValueError("Waiting for a live phone camera.")
            await asyncio.to_thread(k.analyse, *sample)
            k.set_roi(cmd.quad, cmd.size)
        elif cmd.action == "settings":
            fields = cmd.model_dump(include={"mode", "ml_bottom", "ml_top", "stage"}, exclude_none=True)
            if "beaker_tag_id" in cmd.model_fields_set:
                fields["beaker_tag_id"] = cmd.beaker_tag_id
            k.configure(**fields)
        elif cmd.action in ("initial", "final"):
            row = await k.measure(cmd.action, phone_sample, cmd.actual_ml)
            b = app.state.bench
            text = (
                f"Phone camera {cmd.action} level {row['ml']:.1f} mL ({row['mode']})."
                if row["ml"] is not None
                else f"Phone camera {cmd.action} level unavailable. {row['note']}"
            )
            sample = phone_sample()
            b.book.add("level", text, row, image=sample[0] if sample else None)
        elif cmd.action == "trial" and cmd.ok is not None:
            k.trial(cmd.ok)
        elif cmd.action == "reset_trials":
            k.reset_trials()
        else:
            raise ValueError("Unavailable beaker action.")
        sample = phone_sample()
        if sample:
            await asyncio.to_thread(k.analyse, *sample)
        return k.status(bool(sample))

    @app.post("/api/frame")
    async def frame(request: Request):
        b = app.state.bench
        data = await request.body()
        if not data.startswith(b"\xff\xd8") or len(data) > 4_000_000:
            raise ValueError("Expected a JPEG frame up to 4 MB.")
        await b.ingest(data, request.headers.get("x-camera-source", "usb"))
        return {"tags": b.tags, "issue": b.issue}

    @app.post("/api/live")
    async def connect(request: Request):
        if request.headers.get("x-labagent-voice") != "astra-v4":
            raise HTTPException(409, "Refresh LabAgent for two-way voice control.")
        b = app.state.bench
        b.idle()
        # Voice and stop remain available during video recovery. Motion has its own fresh-frame guard.
        try:
            answer = await b.live.connect((await request.body()).decode())
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc
        return PlainTextResponse(answer)

    @app.delete("/api/live")
    async def disconnect():
        b = app.state.bench
        if b.source == "voice":
            await b.interrupt("Operator ended the voice session.")
        await b.live.close()
        return {"closed": True}

    @app.post("/api/command")
    async def command(cmd: Command):
        b = app.state.bench
        action = cmd.action
        if action == "stop":
            return await b.stop("Operator pressed Stop.")
        if action == "probe":
            await b.probe()
            return b.device
        if action == "observe":
            return b.observe()
        if action == "compare_views":
            return await b.inspect_views(both=True)
        if action == "report":
            return {"report_id": b.book.report(cmd.trial)}
        if action == "note" and cmd.note.strip():
            if cmd.trial is not None and not any(t["id"] == cmd.trial for t in b.book.trials()):
                raise ValueError("Select an active trial.")
            entry = b.book.add("note", cmd.note.strip(), trial=cmd.trial)
            return {"message": "Observation saved.", "entry_id": entry}
        if action in {"update_note", "delete_note"} and cmd.entry_id:
            if action == "update_note":
                b.book.update_note(cmd.entry_id, cmd.note.strip())
            else:
                b.book.delete_note(cmd.entry_id)
            return {"message": "Note updated." if action == "update_note" else "Note deleted."}
        if action == "pour":
            b.start("panel")
            return {"message": "Starting the taught sequence."}
        if action == "approve" and cmd.checked and cmd.source == "panel" and not b.live.connected:
            await b.approve(cmd.source, cmd.operation)
            return {"message": f"Authorized one {cmd.source} {cmd.operation}."}
        b.idle()
        if action == "reset" and cmd.checked and b.latched:
            b.latched = False
            b.phase = "Idle"
            b.book.add("reset", "Operator cleared the software stop. Waiting for a new command.")
        elif action in {"new", "update_trial", "archive", "restore"}:
            previous = b.book.trial
            fields = {
                "title": cmd.title.strip(),
                "mass": cmd.mass,
                "vinegar_ml": cmd.vinegar_ml,
                "bubbles": cmd.bubbles,
            }
            if action == "new":
                b.book.new(**fields)
            elif cmd.trial is None:
                raise ValueError("Select a trial.")
            elif action == "update_trial":
                b.book.update_trial(cmd.trial, **fields)
            else:
                b.book.archive(cmd.trial, archived=action == "archive")
            if b.book.trial != previous:
                b.baseline = None
                b.analysis = {}
                b.levels.clear()
        elif action == "calibrate":
            b.calibrate()
        elif action == "record":
            b.teaching = True
            try:
                await b.teacher.record(cmd.pose)
                b.book.add("setup", f"Recorded {cmd.pose} from RUA feedback.")
            finally:
                b.teaching = False
        elif action == "discard":
            b.teacher.reset()
        elif action == "save" and cmd.checked:
            if None in (cmd.close, cmd.held_min, cmd.held_max):
                raise ValueError("All three jaw values are required.")
            b.teacher.save(cmd.close, cmd.held_min, cmd.held_max)
            b.book.add("setup", "Reviewed path saved. Waiting for a new command.")
        else:
            raise ValueError("Unavailable action or missing operator check.")
        return b.status()

    @app.get("/markers.svg")
    async def markers():
        return FileResponse(PROJECT / "docs/markers.svg", media_type="image/svg+xml")

    app.mount("/", StaticFiles(directory=PROJECT / "static", html=True))
    return app


app = create_app(PROJECT / ".labagent")
