"""Phone-view beaker level, tilt and the /api/beaker panel, on synthetic side views."""

import cv2
import httpx
import numpy as np
import pytest

from labagent import app, beaker
from labagent.bench import PHONE_SECONDS, Bench

LOCAL = {"x-labagent": "1"}
W, H = 960, 720
X0, X1, YB, YTOP = 420, 540, 600, 220
ROI = [[X0 + 8, YTOP], [X1 - 8, YTOP], [X1 - 8, YB], [X0 + 8, YB]]


def scene(level_y, liquid="blue", background="plain", tag=None, angle=0.0, seed=0):
    rng = np.random.default_rng(seed)
    if background == "stripes":
        bg = np.where((np.arange(W) // 10) % 2 == 0, 30, 225).astype(np.uint8)
        img = np.repeat(np.repeat(bg[None, :, None], H, 0), 3, 2).copy()
    else:
        img = np.full((H, W, 3), (200, 205, 210), np.uint8)
    c = (X0 + X1) / 2
    if liquid and level_y < YB:
        ys = slice(int(level_y), YB)
        if background == "stripes":  # the filled beaker flips and magnifies the stripes
            xs = np.arange(X0, X1)
            img[ys, X0:X1] = img[ys][:, np.clip((c - (xs - c) / 1.6).round().astype(int), 0, W - 1)]
        if liquid == "blue":
            img[ys, X0:X1] = (img[ys, X0:X1] * np.array([0.9, 0.55, 0.35])).astype(np.uint8)
        else:
            img[ys, X0:X1] = np.clip(img[ys, X0:X1].astype(int) - 3, 0, 255).astype(np.uint8)
    cv2.rectangle(img, (X0 - 4, 120), (X1 + 4, YB + 4), (150, 150, 150), 2)
    if tag is not None:
        d = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
        m = cv2.copyMakeBorder(
            cv2.aruco.generateImageMarker(d, tag, 60), 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255
        )
        img[130:210, 440:520] = m[..., None]
    img = np.clip(img.astype(np.float32) + rng.normal(0, 3, img.shape), 0, 255).astype(np.uint8)
    if angle:
        r = cv2.getRotationMatrix2D((c, (120 + YB) / 2), -angle, 1.0)
        img = cv2.warpAffine(img, r, (W, H), borderValue=(200, 205, 210))
    return img


def truth(y):
    return 100.0 * (YB - y) / (YB - YTOP)


def jpeg(img):
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes()


def read(meter, img):
    meter.history.clear()
    return meter.measure(img, beaker.vision._detect(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)))


@pytest.mark.parametrize(
    ("mode", "liquid", "background"),
    [
        ("plain", "blue", "plain"),
        ("stripes", "clear", "stripes"),
    ],
)
def test_level_within_one_ml(mode, liquid, background):
    meter = beaker.Meter(dict(beaker.DEFAULTS, mode=mode, beaker_tag_id=None))
    meter.set_roi(ROI, {}, (W, H))
    for y in (560, 480, 400, 330, 270):
        r = read(meter, scene(y, liquid, background))
        assert r["ok"] and abs(r["ml"] - truth(y)) < 1.0


def test_empty_beaker_is_refused():
    for mode, background in (("plain", "plain"), ("stripes", "stripes")):
        meter = beaker.Meter(dict(beaker.DEFAULTS, mode=mode, beaker_tag_id=None))
        meter.set_roi(ROI, {}, (W, H))
        r = read(meter, scene(YB, None, background))
        assert r["ml"] is None and not r["ok"] and "No clear level" in r["note"]


def test_box_follows_the_marker_and_flags_tilt():
    meter = beaker.Meter(dict(beaker.DEFAULTS))
    upright = scene(400, tag=5)
    tags = beaker.vision._detect(cv2.cvtColor(upright, cv2.COLOR_BGR2GRAY))
    meter.set_roi(ROI, tags, (W, H))
    assert read(meter, upright)["ok"]
    for angle in (12, -25):
        r = read(meter, scene(400, tag=5, angle=angle))
        assert abs(r["tilt_deg"] - angle) < 1.0
        assert not r["ok"] and "tilted" in r["note"]


def test_resized_frames_rescale_the_box():
    meter = beaker.Meter(dict(beaker.DEFAULTS, beaker_tag_id=None))
    meter.set_roi(ROI, {}, (W, H))
    r = read(meter, cv2.resize(scene(400), (W // 2, H // 2), interpolation=cv2.INTER_AREA))
    assert r["ok"] and abs(r["ml"] - truth(400)) < 1.5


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


async def test_panel_reads_phone_frames_and_records_measurements(client, bench, tmp_path):
    assert (await client.post("/api/beaker", json={"action": "initial"})).status_code == 403
    state = (await client.get("/api/beaker")).json()
    assert not state["online"] and state["reading"] is None
    assert (
        await client.post("/api/beaker", headers=LOCAL, json={"action": "initial"})
    ).status_code == 409
    box = {"action": "box", "quad": ROI, "size": [W, H]}
    assert (await client.post("/api/beaker", headers=LOCAL, json=box)).status_code == 409

    await client.post("/api/phone-frame", headers=LOCAL, content=jpeg(scene(300)))
    state = (await client.get("/api/beaker")).json()
    assert state["online"] and state["size"] == [W, H] and not state["has_box"]
    wrong = box | {"size": [W // 2, H // 2]}
    assert (await client.post("/api/beaker", headers=LOCAL, json=wrong)).status_code == 409
    state = (await client.post("/api/beaker", headers=LOCAL, json=box)).json()
    assert state["has_box"] and abs(state["reading"]["ml"] - truth(300)) < 1.0
    assert state["reading"]["tilt_deg"] is None

    state = (await client.post("/api/beaker", headers=LOCAL, json={"action": "initial"})).json()
    assert abs(state["last"]["initial"]["ml"] - truth(300)) < 1.0
    await client.post("/api/phone-frame", headers=LOCAL, content=jpeg(scene(500, seed=1)))
    state = (await client.post("/api/beaker", headers=LOCAL, json={"action": "final"})).json()
    assert abs(state["poured"] - (truth(300) - truth(500))) < 1.5
    levels = [e for e in bench.book.entries() if e["kind"] == "level"]
    assert len(levels) == 2 and "final level" in levels[0]["message"]
    assert (tmp_path / "beaker_measurements.csv").read_text().count("\n") == 3

    bench.phone_time -= PHONE_SECONDS
    state = (await client.get("/api/beaker")).json()
    assert not state["online"] and state["tags"] == {} and state["reading"] is None


async def test_stage_tracker_and_settings_persist(client, tmp_path):
    async def post(**body):
        return await client.post("/api/beaker", headers=LOCAL, json=body)

    for ok in (True, False, True, True):
        state = (await post(action="trial", ok=ok)).json()
    first = state["stages"][0]
    assert (first["n"], first["ok"], first["streak"], first["consistent"]) == (4, 3, 2, False)
    state = (await post(action="settings", stage=4)).json()
    assert state["stage"] == 4 and state["settings"]["mode"] == "stripes"
    assert (await post(action="settings", ml_bottom=50, ml_top=20)).status_code == 409
    assert (await post(action="settings", mode="neon")).status_code == 409
    assert (await post(action="move")).status_code == 409
    state = (await post(action="settings", ml_top=250, beaker_tag_id=None)).json()
    assert state["settings"]["ml_top"] == 250 and state["settings"]["beaker_tag_id"] is None
    again = beaker.Beaker(tmp_path).status(False)
    assert again["stage"] == 4 and again["settings"]["ml_top"] == 250
    assert again["stages"][0]["n"] == 4
