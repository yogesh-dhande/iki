/**
 * Steps of the structure viewer's camera, as its buttons and keys take them: each turns,
 * moves or zooms the view by a fixed amount, so a view is reached by taps or key presses
 * alone, as well as by dragging. Each step is named for what the structure does on screen:
 * "Rotate left" turns its front to the left, "Pan left" moves it left, "Zoom in" makes it
 * bigger. A step and its opposite undo each other.
 */

import { Quat, Vec3 } from "molstar/lib/mol-math/linear-algebra.js";

export type CameraStep =
  | "rotate-left"
  | "rotate-right"
  | "rotate-up"
  | "rotate-down"
  | "pan-left"
  | "pan-right"
  | "pan-up"
  | "pan-down"
  | "zoom-in"
  | "zoom-out";

/** How far one step turns the structure: 24 steps turn it all the way round. */
export const ROTATE_DEGREES = 15;
/** How much of the view's height one step moves the structure. */
export const PAN_FRACTION = 0.1;
/** How much closer one step brings the camera to what it looks at. */
export const ZOOM_FACTOR = 0.8;

/** Where the camera is, what it looks at, which way is up and how wide it sees (radians). */
export interface CameraPose {
  position: Vec3;
  target: Vec3;
  up: Vec3;
  fov: number;
}

/** The camera after `step`: a new position, target and up, as Mol*'s snapshot has them. */
export function stepped(
  camera: CameraPose,
  step: CameraStep,
): Pick<CameraPose, "position" | "target" | "up"> {
  const eye = Vec3.sub(Vec3(), camera.position, camera.target);
  const up = Vec3.normalize(Vec3(), camera.up);
  const forward = Vec3.negate(Vec3(), eye);
  const right = Vec3.normalize(Vec3(), Vec3.cross(Vec3(), forward, up));
  const target = Vec3.clone(camera.target);
  const angle = (ROTATE_DEGREES * Math.PI) / 180;
  const turn = (axis: Vec3, by: number) => {
    const q = Quat.setAxisAngle(Quat(), axis, by);
    Vec3.transformQuat(eye, eye, q);
    Vec3.transformQuat(up, up, q);
  };
  // The view's height where it looks, so a step moves the structure the same part of it
  // however near the camera is.
  const height = 2 * Vec3.magnitude(eye) * Math.tan(camera.fov / 2);
  const pan = (along: Vec3, by: number) => {
    Vec3.scaleAndAdd(target, target, along, by * PAN_FRACTION * height);
  };
  switch (step) {
    // The camera goes round the other way: to turn the structure's front left, it moves
    // right.
    case "rotate-left":
      turn(up, angle);
      break;
    case "rotate-right":
      turn(up, -angle);
      break;
    case "rotate-up":
      turn(right, angle);
      break;
    case "rotate-down":
      turn(right, -angle);
      break;
    // And to move the structure left, the camera moves right.
    case "pan-left":
      pan(right, 1);
      break;
    case "pan-right":
      pan(right, -1);
      break;
    case "pan-up":
      pan(up, -1);
      break;
    case "pan-down":
      pan(up, 1);
      break;
    case "zoom-in":
      Vec3.scale(eye, eye, ZOOM_FACTOR);
      break;
    case "zoom-out":
      Vec3.scale(eye, eye, 1 / ZOOM_FACTOR);
      break;
  }
  return { position: Vec3.add(Vec3(), target, eye), target, up };
}

/** The step a key takes in the focused 3D view, if it takes one: the arrow keys rotate,
 * with Shift they pan, and plus and minus zoom. */
export function stepOfKey(
  event: Pick<KeyboardEvent, "key" | "shiftKey" | "ctrlKey" | "altKey" | "metaKey">,
): CameraStep | null {
  if (event.ctrlKey || event.altKey || event.metaKey) return null;
  const arrows: Record<string, "left" | "right" | "up" | "down"> = {
    ArrowLeft: "left",
    ArrowRight: "right",
    ArrowUp: "up",
    ArrowDown: "down",
  };
  const arrow = arrows[event.key];
  if (arrow) return event.shiftKey ? `pan-${arrow}` : `rotate-${arrow}`;
  if (event.key === "+" || event.key === "=") return "zoom-in";
  if (event.key === "-" || event.key === "_") return "zoom-out";
  return null;
}
