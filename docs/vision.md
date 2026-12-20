# One-camera bench setup

The default RUA LiveKit wrist view follows the gripper. It can show visible tags and save observations, but cannot serve as a fixed table reference. The operator must check placements manually in this mode.

For optional marker interlocks select a stationary USB camera in Setup. The camera should see the four table markers and the vinegar and beaker markers in the same unmirrored frame. Keep it fixed, use even lighting and check its view with the gripper in the way during an empty rehearsal. Once you save a reference, the console requires that setup. Back up and move the reference outside the active data folder before restarting in wrist mode.

## Prepare the markers

Print [markers.svg](markers.svg) at **100% on A4** with scaling disabled. Measure one black square with a ruler. It should be 50 mm wide. Leave at least 8 mm of white margin around each square. The sheet uses [OpenCV ArUco](https://docs.opencv.org/4.x/d5/dae/tutorial_aruco_detection.html) dictionary `DICT_4X4_50`. Regenerate it with `python -m labagent.vision markers docs/markers.svg`.

Place the markers as viewed by the camera. Keep all four table marker centres on a flat rectangle. The diagram shows identities, not grasp coordinates.

```text
0  top left                                      1  top right

          4  vinegar tube       5  open beaker
                                   with baking soda

3  bottom left                                   2  bottom right
```

Attach vessel markers to flat tabs that move with the vessel, clear of the gripper and pouring path. Avoid wrapping the paper around a tube. Use a table layout with room for each whole marker inside the four table centres. Leave extra printed copies out of view. IDs 6 and 7 are optional for a graduated cylinder and a separate powder cup.

## Teach and check

1. With the arm stationary, set the empty vessels in their physically verified start positions. Capture the reference in the application. The same operation on an existing camera JPEG is `python -m labagent.vision teach reference.jpg > bench-preview.json`.
2. Check a fresh frame against the reference with `python -m labagent.vision inspect bench-preview.json current.jpg`. Both vinegar and beaker should show `ok`. Verify with a ruler that a known shift is measured correctly. Cover a corner or move the target beyond the allowed range and check for refusal.
3. Check the marker positions again after every reset. Recheck the camera after a bump, lens adjustment or resolution change. Teaching again replaces the reference, including any optional regions. Recheck physical poses before accepting a new reference.

The reference maps pixels to the table plane using the four corner centres and the 50 mm squares. It estimates displacement relative to the fixed setup, with positive X right and Y down. The default position and angle checks allow up to 3 mm and 5° respectively. Those are **starting thresholds for testing**. Determine actual acceptable error through supervised empty rehearsals. Table corner drift over three pixels, duplicate IDs and hidden or distorted tags invalidate checks. Each marker side needs at least 22 pixels.

**Limits.** A marker cannot identify contents, prove a vessel is open, verify the grip or check for people or spills. Elevated tabs introduce parallax. The mapped XY values are projections onto the bench. Never pass them directly to the arm. A tag on a stationary holder only proves where the holder is. Keep operator supervision and physical stop access throughout.

## Optional region calibration

For visible changes, choose a rectangle inside the open beaker away from the hand, tag and reflected light. For a level reading, include marker 6 in the taught frame. Use a clear central strip through the graduated cylinder with the camera near the expected liquid level. Keep printed ticks, shadows and vessel edges outside the strip.

Use an original camera JPEG at native resolution. Pixel coordinates start at the upper left. The commands below use illustrative numbers. Replace them with your own measurements. Stop the app before editing its reference and restart to load the result.

```sh
python -m labagent.vision calibrate .labagent/bench.json --reaction 540 280 96 80
python -m labagent.vision calibrate .labagent/bench.json \
  --strip 330 366 --mark 215 30 --mark 280 20 --mark 350 10
python -m labagent.vision inspect .labagent/bench.json after.jpg --baseline before.jpg
```

- `--reaction` takes left, top, width and height in pixels. `changed_pct` is the percentage of pixels with a smoothed grayscale difference above 24 out of 255. Use comparable frames with a stationary beaker, clear view and stable lighting. This includes changes from shadows or motion. It cannot establish chemical identity, pH, neutrality or reaction completion.
- `--strip` takes inclusive left and exclusive right X positions. Each `--mark` gives a known graduation's pixel row and its volume in mL. Use at least two marks that span the expected level. The estimate interpolates the strongest consistent horizontal edge between marks. The reported `uncertainty_ml` is a two-pixel sensitivity estimate only. Actual uncertainty also depends on perspective, optics, the meniscus and calibration.
- Read only after the liquid settles and verify readings across multiple frames. Unclear or multiple edges, an empty strip and out-of-range levels should yield no reading. A strong reflection can still look like a liquid edge. Treat a missing reading as unknown, never zero. Check against independent water references before relying on any estimate.

## Trial statistics

Use separate data for setup and validation. Record fresh water trials for each stage. Keep vinegar tests in a separate CSV. Repeat at multiple volumes and retain failed trials. Use the same units throughout.

| Stage | `reference_ml` | `observed_ml` |
| --- | --- | --- |
| `camera` | Independently measured amount in cylinder | Camera estimate |
| `pour` | Requested volume | Independently measured amount in cylinder after pouring |
| `transfer` | Independently measured amount before transfer | Independently measured amount that reached the beaker |

```csv
stage,reference_ml,observed_ml,reference_uncertainty_ml
```

Supply a numeric reference for every row. Leave `observed_ml` blank on failure. Leave reference uncertainty blank when unknown. Run `python -m labagent.vision stats trials.csv` to obtain trial counts, failures, mean signed error (observed minus reference), sample standard deviation, worst absolute error and maximum known reference uncertainty per stage. If an uncertainty is missing for a successful trial, the summary reports it as unknown.
