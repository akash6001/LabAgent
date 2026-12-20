"""Where the vision module meets the robot SDK.  *** STUBS: fill in once the SDK lands ***

vision.py does not import the SDK. This file is the only place that should. The
Hebbian RUA SDK was not available when this was written, so the two functions
marked TODO(SDK) below raise NotImplementedError until someone wires them in.

What the agent's tools can use today (works without the SDK, USB camera via OpenCV):

    from sdk_bridge import find_tags, locate_tag, pixel_to_arm
    find_tags()            -> [{"id", "x", "y", "angle_deg", "u", "v", ...}, ...]   (arm base frame)
    locate_tag(3)          -> {"id": 3, "x": ..., "y": ..., "angle_deg": ...} or None
    pixel_to_arm(u, v)     -> (x, y)

and once the TODOs are filled in:

    move_tip_to_tag(3, z=20)   # look, then move the gripper tip above tag 3
"""
import vision

# Set to True once get_sdk_frame() returns real frames, so Vision reads the
# camera through the SDK instead of opening it with OpenCV (only one program
# can hold a USB camera at a time).
USE_SDK_CAMERA = False


# ---------------------------------------------------------------------------
# TODO(SDK) 1: camera frames
# ---------------------------------------------------------------------------
def get_sdk_frame():
    """Return the newest camera frame as a numpy image (H x W x 3 BGR uint8, or H x W gray).

    Must be the SAME camera, at the SAME resolution (or the same aspect ratio), as the one
    calibrated with cam_calib.py. If the SDK gives RGB, convert: frame[:, :, ::-1].
    """
    raise NotImplementedError("TODO(SDK): return the SDK's latest camera frame (BGR numpy array)")


# ---------------------------------------------------------------------------
# TODO(SDK) 2: moving the arm
# ---------------------------------------------------------------------------
def move_tip_to(x, y, z, yaw_deg=None):
    """Move the gripper TIP to (x, y, z) in the arm's base frame.

    x, y are in the unit table_map.yaml was recorded in (vision.Vision().unit, mm by default):
    the same frame and unit the arm reported when you jogged it during `table_map.py record`.
    z is height above the table in that unit. yaw_deg: optional wrist rotation (e.g. a tag's
    angle_deg, to line the gripper up with it).
    """
    raise NotImplementedError("TODO(SDK): call the SDK's Cartesian move / IK here")


# ---------------------------------------------------------------------------
# Ready-made tools (no SDK needed for the vision part)
# ---------------------------------------------------------------------------
_vision = None


def get_vision():
    global _vision
    if _vision is None:
        _vision = vision.Vision(source=get_sdk_frame if USE_SDK_CAMERA else 0)
    return _vision


def find_tags():
    """All visible ArUco tags with arm-frame x, y and angle."""
    return [{k: t[k] for k in ("id", "x", "y", "angle_deg", "u", "v")} for t in get_vision().tags()]


def locate_tag(tag_id):
    t = get_vision().tag(int(tag_id))
    return None if t is None else {k: t[k] for k in ("id", "x", "y", "angle_deg")}


def pixel_to_arm(u, v):
    return get_vision().pixel_to_arm(u, v)


def move_tip_to_tag(tag_id, z=20.0):
    """Look for the tag, then move the tip above it. Returns the tag, or None if not seen."""
    t = locate_tag(tag_id)
    if t is None:
        return None
    move_tip_to(t["x"], t["y"], z, yaw_deg=t["angle_deg"])
    return t


if __name__ == "__main__":
    import json
    print(json.dumps(find_tags(), indent=1))
    get_vision().close()
