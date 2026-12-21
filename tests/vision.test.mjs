import assert from "node:assert/strict";
import { test } from "node:test";
import { createOverheadScene, detectRoverMarker } from "../web/vision.js";

const WIDTH = 12;
const HEIGHT = 8;
const CYAN = [32, 213, 242, 255];

function paint(frame, x, y, width, height, color = CYAN) {
  for (let row = y; row < y + height; row += 1) {
    for (let column = x; column < x + width; column += 1) {
      frame.set(color, (row * WIDTH + column) * 4);
    }
  }
}

test("detects the largest connected marker and measures its centroid from pixels", () => {
  const frame = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  paint(frame, 2, 3, 4, 3);
  paint(frame, 2, 2, 2, 1);
  paint(frame, 8, 0, 3, 3);

  assert.deepEqual(detectRoverMarker(frame, WIDTH, HEIGHT), {
    x: 2, y: 2, width: 4, height: 4,
    centerX: 54 / 14, centerY: 59 / 14, pixels: 14,
  });
});

test("ignores background, transparent cyan and disconnected pixel noise", () => {
  const frame = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  paint(frame, 0, 0, WIDTH, HEIGHT, [40, 51, 65, 255]);
  paint(frame, 2, 2, 4, 4, [32, 213, 242, 0]);
  paint(frame, 7, 0, 4, 2);
  paint(frame, 0, 5, 3, 2);
  assert.equal(detectRoverMarker(frame, WIDTH, HEIGHT), null);
  assert.equal(detectRoverMarker(frame, WIDTH - 1, HEIGHT), null);
});

test("does not connect pixels wrapped across row boundaries", () => {
  const frame = new Uint8ClampedArray(WIDTH * HEIGHT * 4);
  paint(frame, WIDTH - 2, 0, 2, 3);
  paint(frame, 0, 1, 2, 3);
  assert.equal(detectRoverMarker(frame, WIDTH, HEIGHT), null);
});

test("frames only valid recorded poses with a safe default for missing poses", () => {
  const pose = (x_m, y_m, yaw_rad) => ({ values: { x_m, y_m, yaw_rad } });
  assert.deepEqual(createOverheadScene([pose(-2, -1, 0), pose(4, 3, 1), pose(40, 90, NaN)]), {
    centerX: 1, centerY: 1, radiusX: 3, radiusY: 2,
  });
  assert.deepEqual(createOverheadScene([null, { values: {} }]), {
    centerX: 0, centerY: 0, radiusX: 1, radiusY: 1,
  });
});
