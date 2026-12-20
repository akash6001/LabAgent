// Render the installed RUA viewer directly. This module has no control or command channel.
import { createElement } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import { RobotScene } from "@/features/robot-scene/robot-scene.tsx";

function props(data) {
  const { arm, jointNames, measuredJoints, gripperOpening, basePose } = data ?? {};
  const valid = typeof arm === "string" && arm.length > 0 &&
    Array.isArray(jointNames) && jointNames.length > 0 &&
    Array.isArray(measuredJoints) && measuredJoints.length === jointNames.length &&
    measuredJoints.every(Number.isFinite) && Number.isFinite(gripperOpening) &&
    (basePose == null || (Array.isArray(basePose.position_meters) &&
      basePose.position_meters.length === 3 && basePose.position_meters.every(Number.isFinite) &&
      Number.isFinite(basePose.yaw_radians)));
  return {
    colorScheme: "dark",
    showDetails: true,
    jointNames: valid ? jointNames : [],
    arms: valid ? [{ arm, measuredJoints, gripperOpening, basePose: basePose ?? null }] : [],
    showTarget: false,
    showCommanded: false,
    target: null,
    projection: null,
    surfaceGuard: null,
  };
}

export function mount(element) {
  const root = createRoot(element);
  let closed = false;
  let reference = null;
  let stale = false;
  let reveal;
  function update(data) {
    if (closed) return;
    const next = props(data);
    const measured = next.arms[0];
    if (measured) {
      reference = { arm: measured.arm, basePose: measured.basePose, jointNames: next.jointNames };
    } else if (reference) {
      if (stale) return;
      // Preserve the loaded URDF, camera and orbit controls. RUA hides a model
      // with missing joint readings and displays dashes in Scene details.
      const { arm, basePose, jointNames } = reference;
      next.jointNames = jointNames;
      next.arms = [{ arm, basePose, measuredJoints: jointNames.map(() => null), gripperOpening: null }];
    }
    const scene = createElement(RobotScene, { key: reference?.arm, ...next });
    if (reference && !measured) {
      stale = true;
      cancelAnimationFrame(reveal);
      // Clear the last drawn pose immediately, before React Three Fiber updates.
      const canvas = element.querySelector("canvas");
      if (canvas) canvas.style.visibility = "hidden";
      flushSync(() => root.render(scene));
      // After the blank pose renders, show the grid and axes again.
      if (canvas) reveal = requestAnimationFrame(() => {
        reveal = requestAnimationFrame(() => { canvas.style.visibility = ""; });
      });
    } else {
      stale = false;
      root.render(scene);
    }
  }
  update(null);
  return {
    update,
    destroy() {
      if (closed) return;
      closed = true;
      cancelAnimationFrame(reveal);
      root.unmount();
    },
  };
}
