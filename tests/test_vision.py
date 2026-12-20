"""Unit tests with static marker, contrast-edge and exposure test cards."""

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

import cv2
import numpy as np

from labagent.vision import (
    Vision,
    _marker_sheet,
    _set_regions,
    detect_markers,
    precision_stats,
    teach,
)


def card(
    *,
    dx=0,
    dy=0,
    hide=(),
    rotate=False,
    glare=False,
    line=None,
    extra_line=None,
    changed=False,
    shift_table=0,
    duplicate=False,
    shade=0,
    warp=False,
):
    frame = np.full((480, 640), 220 - shade, np.uint8)
    tags = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    for i, (x, y) in enumerate(
        [
            (40 + shift_table, 40),
            (540, 40),
            (540, 380),
            (40, 380),
            (150 + dx, 150 + dy),
            (400, 150),
            (240, 280),
        ]
    ):
        if i not in hide:
            marker = cv2.aruco.generateImageMarker(tags, i, 60)
            frame[y : y + 60, x : x + 60] = np.rot90(marker) if i == 4 and rotate else marker
    if glare:
        frame[150:210, 150:210] = 255
    if duplicate:
        frame[290:350, 390:450] = cv2.aruco.generateImageMarker(tags, 4, 60)
    if line:
        frame[line:242, 252:288] = 135
    if extra_line:
        frame[extra_line:242, 252:288] = 45
    if changed:
        frame[240:260, 400:420] = 110
    if warp:
        matrix = cv2.getPerspectiveTransform(
            np.float32([[0, 0], [640, 0], [640, 480], [0, 480]]),
            np.float32([[60, 0], [580, 0], [635, 475], [0, 475]]),
        )
        frame = cv2.warpPerspective(frame, matrix, (640, 480), borderValue=220)
    return cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 92])[1].tobytes()


def calibrated():
    return {
        **teach(card()),
        "scale": {"x": [255, 285], "marks": [[220, 10], [120, 30]]},
        "reaction_roi": [390, 235, 80, 40],
    }


class TestVision(unittest.TestCase):
    def test_print_and_detect(self):
        root = ElementTree.fromstring(_marker_sheet())
        self.assertEqual(root.attrib["width"], "210mm")
        self.assertEqual(len(root.findall(".//{*}path")), 8)
        self.assertAlmostEqual(detect_markers(card())["4"]["center"][0], 180, delta=1)

    def test_positions_require_reference_and_current_frame(self):
        ref = teach(card(hide=[6]))
        vision = Vision(json.loads(json.dumps(ref)))
        positions = vision.inspect(card())["vessels"]
        self.assertTrue(positions["vinegar"]["ok"])
        self.assertTrue(positions["beaker"]["ok"])
        self.assertFalse(positions["cylinder"]["ok"])
        self.assertFalse(vision.inspect(card())["level"]["ok"])
        self.assertFalse(vision.inspect(card(glare=True))["vessels"]["vinegar"]["ok"])

    def test_anchor_and_vessel_failures(self):
        vision = Vision(teach(card()))
        for args in (
            {"duplicate": True},
            {"hide": [3]},
            {"hide": [5]},
            {"shift_table": 40},
        ):
            with self.assertRaises(ValueError):
                teach(card(**args))
            self.assertFalse(vision.inspect(card(**args))["vessels"]["beaker"]["ok"])
        with self.assertRaises(ValueError):
            vision.inspect(b"")
        with self.assertRaises(ValueError):
            teach(card(), max_shift_mm=float("nan"))

    def test_displacement_in_table_coordinates(self):
        for warp in (False, True):
            vision = Vision(teach(card(warp=warp)))
            item = vision.inspect(card(dx=2, dy=-2, warp=warp))["vessels"]["vinegar"]
            self.assertTrue(item["ok"], item)
            self.assertAlmostEqual(item["dx_mm"], 2 * 50 / 60, delta=0.6)
            self.assertAlmostEqual(item["dy_mm"], -2 * 50 / 60, delta=0.6)
            for args in ({"dx": 10}, {"rotate": True}):
                item = vision.inspect(card(warp=warp, **args))["vessels"]["vinegar"]
                self.assertFalse(item["ok"], item)

    def test_camera_jitter_cannot_hide_out_of_bounds_tube(self):
        vision = Vision(teach(card()))
        shifted = cv2.imdecode(np.frombuffer(card(dx=5), np.uint8), cv2.IMREAD_GRAYSCALE)
        shifted = np.roll(shifted, -2, axis=1)
        frame = cv2.imencode(".jpg", shifted)[1].tobytes()
        item = vision.inspect(frame)["vessels"]["vinegar"]
        self.assertFalse(item["ok"], item)
        self.assertAlmostEqual(item["dx_mm"], 5 * 50 / 60, delta=0.4)

    def test_scale_and_ambiguity(self):
        vision = Vision(calibrated())
        level = vision.inspect(card(line=170))["level"]
        self.assertTrue(level["ok"])
        self.assertAlmostEqual(level["ml"], 20, delta=level["uncertainty_ml"])
        for args in (
            {},
            {"line": 160, "extra_line": 181},
            {"line": 170, "hide": [6]},
            {"line": 120},
        ):
            level = vision.inspect(card(**args))["level"]
            self.assertFalse(level["ok"])
            self.assertIsNone(level["ml"])
        for marks in (
            [[120, 10], [220, 30]],
            [[120, 40], [121, 10]],
            [[30, float("nan")], [80, 5]],
        ):
            ref = calibrated()
            ref["scale"]["marks"] = marks
            with self.assertRaises(ValueError):
                Vision(ref)

    def test_reaction_only_measures_visibility_change(self):
        vision = Vision(calibrated())
        baseline = card()
        self.assertFalse(vision.inspect(card())["reaction"]["ok"])
        self.assertEqual(vision.inspect(baseline, baseline=baseline)["reaction"]["changed_pct"], 0)
        self.assertGreater(
            vision.inspect(card(changed=True), baseline=baseline)["reaction"]["changed_pct"],
            5,
        )
        self.assertFalse(vision.inspect(card(shade=30), baseline=baseline)["reaction"]["ok"])
        self.assertFalse(vision.inspect(card(hide=[5]), baseline=baseline)["reaction"]["ok"])

    def test_add_regions_does_not_destroy_calibration(self):
        with TemporaryDirectory() as tmp:
            bench = Path(tmp) / "bench.json"
            bench.write_text(json.dumps(teach(card())))
            _set_regions(bench, reaction=[390, 235, 80, 40])
            _set_regions(bench, [255, 285], [[220, 10], [120, 30]])
            self.assertEqual(json.loads(bench.read_text()), calibrated())
            with self.assertRaises(ValueError):
                _set_regions(bench, reaction=[900, 900, 20, 20])
            self.assertEqual(json.loads(bench.read_text()), calibrated())

    def test_independent_validation_trials(self):
        row = {
            "stage": "camera",
            "reference_ml": "10",
            "observed_ml": "9",
            "reference_uncertainty_ml": "0.1",
        }
        data = precision_stats(
            [
                row,
                {**row, "observed_ml": "11"},
                {**row, "observed_ml": ""},
                {**row, "stage": "pour", "observed_ml": ""},
            ]
        )
        self.assertEqual(data["camera"]["attempts"], 3)
        self.assertEqual(data["camera"]["failed"], 1)
        self.assertEqual(data["camera"]["bias_ml"], 0)
        self.assertAlmostEqual(data["camera"]["sample_sd_ml"], 2**0.5)
        self.assertEqual(data["camera"]["worst_absolute_error_ml"], 1)
        self.assertEqual(data["camera"]["max_reference_uncertainty_ml"], 0.1)
        self.assertIsNone(data["pour"]["bias_ml"])
        with self.assertRaises(ValueError):
            precision_stats([{**row, "observed_ml": "nan"}])
