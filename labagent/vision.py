"""Image-only checks for a fixed camera over a marked, rectangular bench.

Coordinates are in the table plane.  These checks do not produce SO-101 poses.
"""

import argparse
import csv
import json
import math
import statistics
from pathlib import Path
from tempfile import NamedTemporaryFile

import cv2
import numpy as np

_DICT = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
_NAMES = {"vinegar": 4, "beaker": 5, "cylinder": 6, "cup": 7}
_LABELS = ("top left", "top right", "bottom right", "bottom left", *_NAMES)
_SIDE_MM = 50


def _frame(jpeg):
    try:
        gray = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    except (cv2.error, TypeError, ValueError) as exc:
        raise ValueError("Unreadable camera image") from exc
    if gray is None:
        raise ValueError("Unreadable camera image")
    return gray


def _detect(gray):
    params = cv2.aruco.DetectorParameters()
    params.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
    detector = cv2.aruco.ArucoDetector(_DICT, params)
    corners, ids, _ = detector.detectMarkers(gray)
    found = {}
    if ids is not None:
        for i, quad in zip(ids.flatten().tolist(), corners):
            if i in found:
                raise ValueError(f"Duplicate marker {i}. Remove extra copies from view")
            found[i] = quad.reshape(4, 2)
    return found


def _centre(q):
    # Intersect the two diagonals so off-axis perspective does not bias the centre.
    a, b = q[2] - q[0], q[3] - q[1]
    return q[0] + a * np.linalg.solve(np.column_stack((a, -b)), q[1] - q[0])[0]


def _angle(q):
    return math.degrees(math.atan2(*(q[1] - q[0])[::-1]))


def detect_markers(jpeg: bytes) -> dict:
    """Preview marker identities and geometry in raw image pixels."""
    return {
        str(i): {
            "center": _centre(q).tolist(),
            "angle_deg": _angle(q),
            "corners": q.tolist(),
        }
        for i, q in _detect(_frame(jpeg)).items()
    }


def _validate_quad(q, i, size):
    if q.shape != (4, 2) or not np.isfinite(q).all() or (q < 0).any() or (q >= size).any():
        raise ValueError(f"Invalid corners for marker {i}")
    edges = np.linalg.norm(np.roll(q, -1, axis=0) - q, axis=1)
    if (
        not cv2.isContourConvex(q)
        or cv2.contourArea(q, oriented=True) <= 0
        or edges.min() < 22
        or edges.max() > 3 * edges.min()
    ):
        raise ValueError(f"Marker {i} too small or skewed. Use a clear, closer view")


def _anchors(tags, size):
    missing = sorted(set(range(4)) - tags.keys())
    if missing:
        raise ValueError(f"Missing table markers {missing}")
    for i in range(4):
        _validate_quad(tags[i], i, size)
    centres = np.array([_centre(tags[i]) for i in range(4)], dtype=np.float32)
    if (
        not cv2.isContourConvex(centres)
        or cv2.contourArea(centres, oriented=True) < 10000
        or centres[[0, 3], 0].max() >= centres[[1, 2], 0].min()
        or centres[[0, 1], 1].max() >= centres[[2, 3], 1].min()
    ):
        raise ValueError("Place 0, 1, 2, 3 clockwise from top left on a rectangular bench")
    return centres


def _project(points, transform):
    return cv2.perspectiveTransform(points.reshape(-1, 1, 2), transform).reshape(points.shape)


def _mapping(tags, size):
    """Rectify to a unit square, then recover each axis scale from the four known squares."""
    centres = _anchors(tags, size)
    unit = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], dtype=np.float32)
    normalized = cv2.getPerspectiveTransform(centres, unit)
    corners = np.stack([tags[i] for i in range(4)])
    mapped = _project(corners, normalized)
    edges = np.roll(mapped, -1, axis=1) - mapped
    # RMS over four edges also works when printed squares have arbitrary rotations.
    spans = _SIDE_MM / np.sqrt(np.sum(edges**2, axis=1) / 2)
    width, height = np.median(spans, axis=0)
    scale = np.array([width, height])
    lengths = np.linalg.norm(edges * scale, axis=2)
    diagonal = np.linalg.norm((mapped[:, 2:] - mapped[:, :2]) * scale, axis=2)
    if (
        not np.isfinite(scale).all()
        or min(scale) < 100
        or max(scale) > 3000
        or np.max(np.abs(lengths / _SIDE_MM - 1)) > 0.12
        or np.max(np.abs(diagonal / (_SIDE_MM * math.sqrt(2)) - 1)) > 0.12
    ):
        raise ValueError("Table markers inconsistent. Check print scale, placement and lens distortion")
    return np.diag([width, height, 1.0]) @ normalized, scale


def _validate_vessel(q, i, size, transform, span):
    _validate_quad(q, i, size)
    mapped = _project(q, transform)
    if not np.isfinite(mapped).all() or (mapped < 0).any() or (mapped > span).any():
        raise ValueError(f"Keep marker {i} within the table anchors")
    return mapped


def teach(jpeg: bytes, *, max_shift_mm: float = 3.0, max_rotation_deg: float = 5.0) -> dict:
    """Capture a JSON-safe reference. Call only on operator request with the arm at rest."""
    frame = _frame(jpeg)
    tags = _detect(frame)
    missing = sorted(set(range(6)) - tags.keys())
    if missing:
        raise ValueError(
            f"Missing required markers {missing}. Show all four corners, vinegar and beaker"
        )
    config = {
        "size": list(frame.shape[::-1]),
        "tags": {str(i): q.tolist() for i, q in tags.items() if i < len(_LABELS)},
        "max_shift_mm": max_shift_mm,
        "max_rotation_deg": max_rotation_deg,
    }
    Vision(config)
    return config


def _failed(reason):
    return {
        "ok": False,
        "reason": reason,
        "dx_mm": None,
        "dy_mm": None,
        "angle_deg": None,
    }


def _empty_level(reason):
    return {"ok": False, "reason": reason, "ml": None, "uncertainty_ml": None}


def _integer_box(values, size):
    if len(values) != 4 or not all(type(v) is int for v in values):
        raise ValueError("ROI must be four integers [x, y, width, height]")
    x, y, w, h = values
    if min(x, y) < 0 or min(w, h) < 16 or x + w > size[0] or y + h > size[1]:
        raise ValueError("ROI must be inside the frame and at least 16 x 16 pixels")
    return x, y, w, h


class Vision:
    def __init__(self, config: dict):
        try:
            self.size = tuple(config["size"])
            if len(self.size) != 2 or any(type(v) is not int or v < 100 for v in self.size):
                raise ValueError("Invalid camera size")
            self.shift = float(config["max_shift_mm"])
            self.rotation = float(config["max_rotation_deg"])
            if not (0 < self.shift <= 10 and 0 < self.rotation <= 15):
                raise ValueError("Position tolerance must be in (0,10] mm and angle in (0,15] degrees")
            self.tags = {int(k): np.asarray(v, dtype=np.float32) for k, v in config["tags"].items()}
            if not set(range(6)) <= self.tags.keys():
                raise ValueError("Reference needs table markers 0-3 and vessels 4 and 5")
            self.transform, self.span = _mapping(self.tags, self.size)
            self.reference = {
                i: _validate_vessel(q, i, self.size, self.transform, self.span)
                for i, q in self.tags.items()
                if i in _NAMES.values()
            }
            self.roi = None
            if "reaction_roi" in config:
                self.roi = _integer_box(config["reaction_roi"], self.size)
            self.scale = None
            if "scale" in config:
                scale = config["scale"]
                x, end = scale["x"]
                marks = np.array(scale["marks"], dtype=float)
                if (
                    6 not in self.reference
                    or marks.ndim != 2
                    or marks.shape[1] != 2
                    or len(marks) < 2
                    or not np.isfinite(marks).all()
                    or (marks[:, 1] < 0).any()
                ):
                    raise ValueError("Scale requires marker 6 and at least two [y, mL] marks")
                marks = marks[marks[:, 0].argsort()]
                rows, volumes = marks.T
                if (
                    min(np.diff(rows)) < 4
                    or max(np.diff(volumes)) >= 0
                    or rows[0] < 4
                    or rows[-1] >= self.size[1] - 4
                ):
                    raise ValueError(
                        "Graduations must decrease down the frame and be at least 4 px apart"
                    )
                _integer_box([x, int(rows[0]), end - x, int(rows[-1] - rows[0])], self.size)
                self.scale = (x, end, rows, volumes)
        except (
            KeyError,
            TypeError,
            AttributeError,
            OverflowError,
            cv2.error,
            np.linalg.LinAlgError,
        ) as exc:
            raise ValueError("Invalid vision reference. Teach again") from exc

    def _positions(self, tags):
        centres = _anchors(tags, self.size)
        # Camera motion invalidates the pixel calibration for the scale and reaction.
        if any(np.max(np.linalg.norm(tags[i] - self.tags[i], axis=1)) > 3 for i in range(4)):
            raise ValueError("Camera or table markers moved. Recheck calibration")
        # Register small camera shifts against the current marker centres
        # without changing the physical scale that was established at teaching.
        target = np.float32([[0, 0], [1, 0], [1, 1], [0, 1]]) * self.span
        transform = cv2.getPerspectiveTransform(centres, target)
        result = {}
        for name, i in _NAMES.items():
            if i not in self.reference or i not in tags:
                why = "not taught" if i not in self.reference else "not visible"
                result[name] = _failed(f"{name} marker {i} {why}")
                continue
            try:
                q = _validate_vessel(tags[i], i, self.size, transform, self.span)
            except ValueError as exc:
                result[name] = _failed(str(exc))
                continue
            ref = self.reference[i]
            center = _centre(q)
            dx, dy = (center - _centre(ref)).tolist()
            delta = (_angle(q) - _angle(ref) + 180) % 360 - 180
            side = np.linalg.norm(np.roll(q, -1, axis=0) - q, axis=1)
            ref_side = np.linalg.norm(np.roll(ref, -1, axis=0) - ref, axis=1)
            reason = ""
            if np.max(np.abs(side / ref_side - 1)) > 0.08:
                reason = f"{name} marker changed size or tilt"
            elif math.hypot(dx, dy) > self.shift:
                reason = f"{name} outside position tolerance"
            elif abs(delta) > self.rotation:
                reason = f"{name} outside angle tolerance"
            result[name] = {
                "ok": not reason,
                "reason": reason,
                "dx_mm": dx,
                "dy_mm": dy,
                "x_mm": float(center[0]),
                "y_mm": float(center[1]),
                "angle_deg": delta,
            }
        return result

    def inspect(self, jpeg: bytes, *, baseline: bytes | None = None) -> dict:
        """Inspect this frame only. Callers must separately enforce freshness and stability."""
        gray = _frame(jpeg)
        if gray.shape[::-1] != self.size:
            raise ValueError("Camera resolution changed. Recheck calibration")
        try:
            tags = _detect(gray)
            vessels = self._positions(tags)
        except ValueError as exc:
            vessels = {name: _failed(str(exc)) for name in _NAMES}
        level = _empty_level("Cylinder scale has not been calibrated")
        if self.scale is not None:
            cylinder = vessels["cylinder"]
            if not cylinder["ok"]:
                level = _empty_level(cylinder["reason"])
            else:
                dx, dy = np.rint(_centre(tags[6]) - _centre(self.tags[6])).astype(int)
                level = _level(gray, self.scale, int(dx), int(dy))
        reaction = {
            "ok": False,
            "reason": "Set a reaction region and supply a baseline",
            "changed_pct": None,
        }
        if baseline is not None and self.roi is not None:
            if not vessels["beaker"]["ok"]:
                reaction["reason"] = vessels["beaker"]["reason"]
            else:
                ref = _frame(baseline)
                if ref.shape != gray.shape:
                    raise ValueError("Baseline camera resolution differs")
                before = self._positions(_detect(ref))["beaker"]
                now = vessels["beaker"]
                if (
                    not before["ok"]
                    or math.hypot(now["dx_mm"] - before["dx_mm"], now["dy_mm"] - before["dy_mm"]) > 1
                ):
                    reaction["reason"] = "Beaker position differs from baseline"
                else:
                    reaction = _reaction(gray, ref, self.roi)
        return {"vessels": vessels, "level": level, "reaction": reaction}


def _level(gray, scale, dx, dy):
    x, end, marks, volumes = scale
    top, bottom = math.ceil(marks[0]) + dy, math.floor(marks[-1]) + dy
    if top < 4 or bottom + 4 >= len(gray) or x + dx < 0 or end + dx > gray.shape[1]:
        return _empty_level("Scale outside frame")
    # In the central strip a settled meniscus should form one coherent horizontal edge.
    strip = gray[top - 3 : bottom + 4, x + dx : end + dx].astype(np.float32)
    contrast = (strip[4:-2] + strip[5:-1] + strip[6:]) / 3 - (strip[:-6] + strip[1:-5] + strip[2:-4]) / 3
    strength = np.abs(np.median(contrast, axis=1))
    peak = int(np.argmax(strength))
    if strength[peak] < 15 or np.mean(contrast[peak] * np.sign(np.median(contrast[peak])) >= 10) < 0.75:
        return _empty_level("No clear horizontal liquid edge")
    if np.any(
        (strength >= max(12, 0.45 * strength[peak])) & (np.abs(np.arange(len(strength)) - peak) > 4)
    ):
        return _empty_level("Multiple possible liquid levels")
    row = top + peak - dy
    radius = 2
    if row - radius < marks[0] or row + radius > marks[-1]:
        return _empty_level("Liquid edge too close to the end of the calibrated scale")
    high, ml, low = np.interp([row - radius, row, row + radius], marks, volumes)
    return {
        "ok": True,
        "reason": "",
        "ml": float(ml),
        "row_px": row + dy,
        "uncertainty_ml": float(max(high - ml, ml - low)),
    }


def _reaction(gray, ref, roi):
    x, y, w, h = roi
    delta = gray.astype(np.int16) - ref
    background = np.ones_like(gray, dtype=bool)
    background[y : y + h, x : x + w] = False
    if not background.any() or abs(np.median(delta[background])) > 12:
        return {
            "ok": False,
            "reason": "Unstable lighting or missing background",
            "changed_pct": None,
        }
    region = np.s_[y : y + h, x : x + w]
    difference = cv2.absdiff(
        cv2.GaussianBlur(gray[region], (5, 5), 0),
        cv2.GaussianBlur(ref[region], (5, 5), 0),
    )
    return {
        "ok": True,
        "reason": "",
        "changed_pct": round(float(np.mean(difference > 24)) * 100, 2),
    }


def _marker_sheet():
    """Print at actual size on A4. Each black marker is exactly 50 mm across."""
    lines = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="210mm" height="297mm" viewBox="0 0 210 297">',
        '<rect width="210" height="297" fill="white"/>',
    ]
    for i, label in enumerate(_LABELS):
        x, y = 28 + (i % 2) * 104, 10 + (i // 2) * 73
        cells = cv2.aruco.generateImageMarker(_DICT, i, 6)
        lines.append(f'<g transform="translate({x} {y}) scale({_SIDE_MM / 6})">')
        path = "".join(f"M{c} {r}h1v1h-1Z" for r, c in zip(*np.nonzero(cells == 0)))
        lines.append(f'<path d="{path}"/></g>')
        lines.append(
            f'<text x="{x + 25}" y="{y + 61}" text-anchor="middle" font-family="sans-serif" '
            f'font-size="4">{i} · {label} · 50 mm</text>'
        )
    return "\n".join([*lines, "</svg>"])


def _set_regions(path, strip=None, marks=None, reaction=None):
    config = json.loads(path.read_text(encoding="utf-8"))
    if strip is None and reaction is None:
        raise ValueError("Supply --reaction or both --strip and at least two --mark values")
    if (strip is None) != (marks is None):
        raise ValueError("Use --strip and --mark together")
    if strip is not None:
        config["scale"] = {"x": strip, "marks": marks}
    if reaction is not None:
        config["reaction_roi"] = reaction
    Vision(config)
    encoded = json.dumps(config, indent=2, allow_nan=False)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as tmp:
        tmp.write(encoded)
    Path(tmp.name).replace(path)


def precision_stats(records):
    """Group independent validation trials. A blank observed volume records a failure."""
    groups = {}
    for line, record in enumerate(records, start=2):
        try:
            stage = record["stage"].strip()
            if stage not in ("camera", "pour", "transfer"):
                raise ValueError("Unknown stage")
            reference = float(record["reference_ml"])
            observed = record["observed_ml"].strip()
            uncertainty = record["reference_uncertainty_ml"].strip()
            if not math.isfinite(reference) or reference < 0:
                raise ValueError("Invalid reference volume")
            errors, uncertainties, failures = groups.setdefault(stage, ([], [], []))
            if not observed:
                failures.append(line)
                continue
            measured = float(observed)
            if not math.isfinite(measured) or measured < 0:
                raise ValueError("Invalid measurement")
            errors.append(measured - reference)
            if uncertainty:
                uncertainty = float(uncertainty)
                if not math.isfinite(uncertainty) or uncertainty < 0:
                    raise ValueError("Invalid uncertainty")
                uncertainties.append(uncertainty)
        except (KeyError, ValueError, TypeError, AttributeError) as exc:
            raise ValueError(f"Invalid trial on CSV row {line}: {exc}") from exc
    if not groups:
        raise ValueError("No trials found")
    return {
        stage: {
            "attempts": len(errors) + len(failures),
            "failed": len(failures),
            "bias_ml": statistics.mean(errors) if errors else None,
            "sample_sd_ml": statistics.stdev(errors) if len(errors) > 1 else None,
            "worst_absolute_error_ml": max(map(abs, errors), default=None),
            "max_reference_uncertainty_ml": max(uncertainties)
            if uncertainties and len(uncertainties) == len(errors)
            else None,
        }
        for stage, (errors, uncertainties, failures) in groups.items()
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(required=True, dest="command")
    commands.add_parser("markers").add_argument("output", nargs="?", default="markers.svg", type=Path)
    commands.add_parser("teach").add_argument("frame", type=Path)
    calibrate = commands.add_parser("calibrate")
    calibrate.add_argument("path", type=Path)
    calibrate.add_argument("--reaction", nargs=4, type=int, metavar=("X", "Y", "W", "H"))
    calibrate.add_argument("--strip", nargs=2, type=int, metavar=("LEFT", "RIGHT"))
    calibrate.add_argument(
        "--mark",
        dest="marks",
        action="append",
        nargs=2,
        type=float,
        metavar=("ROW", "ML"),
    )
    inspect = commands.add_parser("inspect")
    inspect.add_argument("path", type=Path)
    inspect.add_argument("frame", type=Path)
    inspect.add_argument("--baseline", type=Path)
    commands.add_parser("stats").add_argument("trials", type=Path)
    args = cli.parse_args()
    try:
        if args.command == "markers":
            args.output.write_text(_marker_sheet(), encoding="utf-8")
        elif args.command == "calibrate":
            _set_regions(args.path, args.strip, args.marks, args.reaction)
            print(f"Saved {args.path}. Restart LabAgent to load it.")
        elif args.command == "stats":
            with args.trials.open(newline="", encoding="utf-8-sig") as src:
                print(json.dumps(precision_stats(csv.DictReader(src)), indent=2))
        elif args.command == "inspect":
            vision = Vision(json.loads(args.path.read_text(encoding="utf-8")))
            baseline = args.baseline.read_bytes() if args.baseline else None
            print(json.dumps(vision.inspect(args.frame.read_bytes(), baseline=baseline), indent=2))
        else:
            print(json.dumps(teach(args.frame.read_bytes()), indent=2))
    except (ValueError, OSError) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
