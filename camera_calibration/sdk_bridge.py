"""Where the vision module meets the robot SDK.  *** STUBS: fill in once the SDK lands ***

vision.py does not import the SDK. This file is the only place that should. The
Hebbian RUA SDK was not available when this was written, so the functions
marked TODO(SDK) below raise NotImplementedError until someone wires them in;
callers (web UI, agent tools) treat NotImplementedError as "not connected yet".

What the agent's tools can use from the web UI (no calibration needed; the RUA does the picking):

    from sdk_bridge import measure_level, visible_tags
    measure_level()        -> {"ml", "ml_smooth", "tilt_deg", "ok", "note", ...} or None
    visible_tags()         -> [{"id", "u", "v", "angle_deg"}, ...]   (image pixels of the scene camera)

OPTIONAL, only if the camera is calibrated (cam_calib.py + table_map.py; the web UI doesn't need it):
    find_tags() / locate_tag(id) -> arm-frame x, y;  pixel_to_arm(u, v);  move_tip_to_tag(id, z)

TODO(SDK) list (search for it):  1 get_sdk_frame   2 move_tip_to   3 get_joint_positions
                                 4 run_agent, stop_arm
The web UI (rua_web/) calls 3 and 4 and works without them (placeholders).
"""
import vision

# The scene camera is a laptop/phone camera on a stand (OpenCV index or IP-camera URL), NOT the
# arm's own camera: that one is mounted on the arm and can't see the beaker once it is grabbed.
# Set to True only if the SDK has to own the scene camera, so Vision reads frames through
# get_sdk_frame() instead of opening it with OpenCV (only one program can hold a camera).
# Inside the web UI the agent tools share the UI's camera automatically (set_vision).
USE_SDK_CAMERA = False


# ---------------------------------------------------------------------------
# TODO(SDK) 1: camera frames
# ---------------------------------------------------------------------------
def get_sdk_frame():
    """Return the newest frame of the camera the SDK owns, as a numpy image (H x W x 3 BGR uint8, or H x W gray).
    Only needed with USE_SDK_CAMERA / the web UI's --cam sdk; the scene normally comes from a laptop/phone camera.

    If the SDK gives RGB, convert: frame[:, :, ::-1].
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
# TODO(SDK) 3: joint angles (used by the web UI's MuJoCo view to mirror the real arm)
# ---------------------------------------------------------------------------
def get_joint_positions():
    """Return the arm's current joint angles in RADIANS, either as a list in this order or a dict:
    shoulder_pan, shoulder_lift, elbow_flex, wrist_flex, wrist_roll, gripper
    (MuJoCo Menagerie so101.xml joint names and zero pose; convert from the SDK's units/offsets here)."""
    raise NotImplementedError("TODO(SDK): return the arm's joint angles (rad) for the MuJoCo view")


# ---------------------------------------------------------------------------
# TODO(SDK) 4: the agent (prompt bar of the web UI) and stopping the arm
# ---------------------------------------------------------------------------
def run_agent(prompt, context, log):
    """Run the agent on `prompt`. Called in a background thread by the web UI.

    context: dict with the UI's current stage (1-4), stage name, beaker level/tilt and the visible tags,
             so the agent knows what is being tested.
    log(text): call it to show progress lines in the UI's agent log.
    Return a short final answer (str). The agent's tools can use measure_level() and visible_tags()
    from this module (the web UI's live camera results).
    """
    raise NotImplementedError("TODO(SDK): hand the prompt to the agent (teammate's code)")


def stop_arm():
    """Stop the agent and hold the arm where it is (the UI's STOP button). Must be fast and safe."""
    raise NotImplementedError("TODO(SDK): stop the agent and hold / disable the arm")


# ---------------------------------------------------------------------------
# Ready-made tools (no SDK needed for the vision part)
# ---------------------------------------------------------------------------
_vision = None
_level = None        # set by the web UI: callable -> latest beaker level dict
_tags = None         # set by the web UI: callable -> tags the scene camera sees now


def set_vision(v):
    """Share an already-open Vision (the web UI does this so the camera is opened only once)."""
    global _vision
    _vision = v


def set_level_source(fn):
    global _level
    _level = fn


def set_tags_source(fn):
    global _tags
    _tags = fn


def visible_tags():
    """ArUco tags the web UI's scene camera sees now: [{"id", "u", "v", "angle_deg"}] in image pixels."""
    return [] if _tags is None else list(_tags())


def measure_level():
    """Latest beaker measurement from the web UI: {"ml", "ml_smooth", "tilt_deg", "ok", "note"}, or None."""
    return None if _level is None else _level()


def get_vision():
    global _vision
    if _vision is None:
        _vision = vision.Vision(source=get_sdk_frame if USE_SDK_CAMERA else 0)
    return _vision


def find_tags():
    """OPTIONAL (needs calib_cam.yaml + table_map.yaml): visible tags with arm-frame x, y and angle."""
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
