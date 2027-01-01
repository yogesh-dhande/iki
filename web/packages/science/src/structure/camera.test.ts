/** The structure viewer's camera steps, on a camera 10 Å in front of the origin. */
import { Vec3 } from "molstar/lib/mol-math/linear-algebra.js";
import { describe, expect, it } from "vitest";
import {
  PAN_FRACTION,
  stepOfKey,
  stepped,
  ZOOM_FACTOR,
  type CameraPose,
  type CameraStep,
} from "./camera.js";

/** Looking down -z at the origin from z = 10, y up, 45° high. */
const START: CameraPose = {
  position: Vec3.create(0, 0, 10),
  target: Vec3.create(0, 0, 0),
  up: Vec3.create(0, 1, 0),
  fov: Math.PI / 4,
};

function after(steps: CameraStep[], from: CameraPose = START): CameraPose {
  return steps.reduce((camera, step) => ({ ...camera, ...stepped(camera, step) }), from);
}

function near(a: Vec3, b: Vec3): void {
  expect(Vec3.distance(a, b)).toBeLessThan(1e-9);
}

describe("a camera step", () => {
  it("turns the structure's front left by moving the camera round to its right", () => {
    const { position, target, up } = after(["rotate-left"]);
    expect(position[0]).toBeGreaterThan(0);
    expect(Vec3.distance(position, target)).toBeCloseTo(10, 9);
    near(up, START.up);
  });

  it("turns the structure's front up by moving the camera down, keeping up square to the view", () => {
    const { position, target, up } = after(["rotate-up"]);
    expect(position[1]).toBeLessThan(0);
    const view = Vec3.sub(Vec3(), target, position);
    expect(Vec3.dot(view, up)).toBeCloseTo(0, 9);
    expect(Vec3.magnitude(up)).toBeCloseTo(1, 9);
  });

  it("goes all the way round in 24 steps, and each is undone by its opposite", () => {
    const round = after(Array<CameraStep>(24).fill("rotate-left"));
    near(round.position, START.position);
    for (const [step, back] of [
      ["rotate-left", "rotate-right"],
      ["rotate-up", "rotate-down"],
      ["pan-left", "pan-right"],
      ["pan-up", "pan-down"],
      ["zoom-in", "zoom-out"],
    ] as const) {
      const undone = after(["rotate-up", "rotate-left", step, back]);
      const before = after(["rotate-up", "rotate-left"]);
      near(undone.position, before.position);
      near(undone.target, before.target);
      near(undone.up, before.up);
    }
  });

  it("pans a tenth of the view's height, moving the camera and its target together", () => {
    const height = 2 * 10 * Math.tan(Math.PI / 8);
    const left = after(["pan-left"]);
    near(left.target, Vec3.create(PAN_FRACTION * height, 0, 0));
    near(left.position, Vec3.create(PAN_FRACTION * height, 0, 10));
    near(after(["pan-up"]).target, Vec3.create(0, -PAN_FRACTION * height, 0));
  });

  it("zooms by bringing the camera closer to its target", () => {
    const { position, target } = after(["zoom-in"]);
    near(target, START.target);
    near(position, Vec3.create(0, 0, 10 * ZOOM_FACTOR));
  });
});

describe("the 3D view's keys", () => {
  const key = (k: string, shiftKey = false, ctrlKey = false) =>
    stepOfKey({ key: k, shiftKey, ctrlKey, altKey: false, metaKey: false });

  it("rotate with the arrow keys, pan with Shift, and zoom with plus and minus", () => {
    expect(key("ArrowLeft")).toBe("rotate-left");
    expect(key("ArrowDown")).toBe("rotate-down");
    expect(key("ArrowUp", true)).toBe("pan-up");
    expect(key("+", true)).toBe("zoom-in");
    expect(key("=")).toBe("zoom-in");
    expect(key("-")).toBe("zoom-out");
  });

  it("leave other keys and the browser's shortcuts alone", () => {
    expect(key("ArrowLeft", false, true)).toBeNull();
    expect(key("w")).toBeNull();
    expect(key("Tab")).toBeNull();
  });
});
