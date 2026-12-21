const MIN_MARKER_PIXELS = 9;
const MARKER_COLOR = "#20d5f2";

function validPose(sample) {
  const pose = sample?.values;
  return pose && [pose.x_m, pose.y_m, pose.yaw_rad].every(Number.isFinite);
}

export function createOverheadScene(poseSamples) {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const sample of poseSamples) {
    if (!validPose(sample)) continue;
    minX = Math.min(minX, sample.values.x_m);
    maxX = Math.max(maxX, sample.values.x_m);
    minY = Math.min(minY, sample.values.y_m);
    maxY = Math.max(maxY, sample.values.y_m);
  }

  if (minX === Infinity) return { centerX: 0, centerY: 0, radiusX: 1, radiusY: 1 };
  // Halve first to keep the arithmetic finite for imported recordings with large coordinates.
  return {
    centerX: minX / 2 + maxX / 2,
    centerY: minY / 2 + maxY / 2,
    radiusX: Math.max(1, maxX / 2 - minX / 2),
    radiusY: Math.max(1, maxY / 2 - minY / 2),
  };
}

export function renderOverheadFrame(context, scene, poseSample, { hideRover = false } = {}) {
  const { width, height } = context.canvas;
  const scale = Math.min(width * 0.40 / scene.radiusX, height * 0.36 / scene.radiusY);

  context.save();
  context.fillStyle = "#111820";
  context.fillRect(0, 0, width, height);

  // Choose the grid interval in meters so the lines stay legible as the scene scale changes.
  const gridMeters = 10 ** Math.ceil(Math.log10(18 / scale));
  const gridPixels = gridMeters * scale;
  if (Number.isFinite(gridPixels) && gridPixels > 0) {
    context.strokeStyle = "#283341";
    context.lineWidth = 1;
    context.beginPath();
    for (let x = (width / 2) % gridPixels; x < width; x += gridPixels) {
      context.moveTo(x, 0);
      context.lineTo(x, height);
    }
    for (let y = (height / 2) % gridPixels; y < height; y += gridPixels) {
      context.moveTo(0, y);
      context.lineTo(width, y);
    }
    context.stroke();

    const barWidth = Math.min(gridPixels, width - 32);
    context.fillStyle = "#a7b3bf";
    context.font = "13px monospace";
    context.fillRect(16, height - 16, barWidth, 2);
    context.fillText(`${Number((barWidth / scale).toPrecision(2))} m`, 16, height - 23);
  }

  context.strokeStyle = "#536071";
  context.lineWidth = 1;
  context.strokeRect(7.5, 7.5, width - 15, height - 15);

  if (!hideRover && validPose(poseSample)) {
    const { x_m: x, y_m: y, yaw_rad: yaw } = poseSample.values;
    context.translate(width / 2 + (x - scene.centerX) * scale, height / 2 - (y - scene.centerY) * scale);
    context.rotate(-yaw);

    // The body is enlarged when zoomed out so its orientation and roof marker remain legible.
    const size = Math.max(0.85, Math.min(2.1, scale / 100));
    context.scale(size, size);
    context.fillStyle = "#080d13";
    context.fillRect(-12, -14, 22, 7);
    context.fillRect(-12, 7, 22, 7);
    context.fillStyle = "#aebbc9";
    context.beginPath();
    context.moveTo(-17, -9);
    context.lineTo(11, -9);
    context.lineTo(19, 0);
    context.lineTo(11, 9);
    context.lineTo(-17, 9);
    context.closePath();
    context.fill();
    context.fillStyle = MARKER_COLOR;
    context.fillRect(-7, -6, 12, 12);
    context.fillStyle = "#f7b775";
    context.fillRect(10, -2, 4, 4);
  }

  context.restore();
}

// The detector receives only the captured RGBA frame. Select the largest connected cyan component.
export function detectRoverMarker(rgba, width, height) {
  if (!Number.isInteger(width) || !Number.isInteger(height)
      || width <= 0 || height <= 0 || rgba.length !== width * height * 4) {
    return null;
  }

  const mask = new Uint8Array(width * height);
  let candidates = 0;
  for (let pixel = 0; pixel < mask.length; pixel += 1) {
    const byte = pixel * 4;
    const red = rgba[byte];
    const green = rgba[byte + 1];
    const blue = rgba[byte + 2];
    if (rgba[byte + 3] >= 128 && green >= 150 && blue >= 165 && green - red >= 85 && blue - red >= 85) {
      mask[pixel] = 1;
      candidates += 1;
    }
  }
  if (candidates < MIN_MARKER_PIXELS) return null;

  const queue = new Uint32Array(candidates);
  let best = null;
  for (let start = 0; start < mask.length; start += 1) {
    if (!mask[start]) continue;

    let length = 0;
    function visit(index) {
      if (!mask[index]) return;
      queue[length] = index;
      length += 1;
      mask[index] = 0;
    }

    visit(start);
    let left = width;
    let right = -1;
    let top = height;
    let bottom = -1;
    let sumX = 0;
    let sumY = 0;
    for (let cursor = 0; cursor < length; cursor += 1) {
      const pixel = queue[cursor];
      const x = pixel % width;
      const y = Math.floor(pixel / width);
      left = Math.min(left, x);
      right = Math.max(right, x);
      top = Math.min(top, y);
      bottom = Math.max(bottom, y);
      sumX += x + 0.5;
      sumY += y + 0.5;
      if (x > 0) visit(pixel - 1);
      if (x + 1 < width) visit(pixel + 1);
      if (y > 0) visit(pixel - width);
      if (y + 1 < height) visit(pixel + width);
    }

    if (length >= MIN_MARKER_PIXELS && (!best || length > best.pixels)) {
      best = {
        x: left, y: top, width: right - left + 1, height: bottom - top + 1,
        centerX: sumX / length, centerY: sumY / length, pixels: length,
      };
    }
  }
  return best;
}
