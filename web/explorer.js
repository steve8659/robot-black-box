import { createOverheadScene, detectRoverMarker, renderOverheadFrame } from "./vision.js";

const $ = (id) => document.getElementById(id);
const timeline = $("timeline");
const context = timeline.getContext("2d");
const visionFrame = $("vision-frame");
const visionContext = visionFrame.getContext("2d", { willReadFrequently: true });
const visionOverlay = $("vision-overlay");
const visionJump = $("vision-gap-jump");
const incidentPanel = $("incident-panel");
const runSelect = $("run-select");
const channelSelect = $("channel-select");
const metricSelect = $("metric-select");
const slider = $("sample-slider");
const staticPreview = document.body.dataset.source === "static";
const embedded = $("preview-recordings");

if (staticPreview) {
  const previewHome = new URL(location.href);
  previewHome.search = "";
  previewHome.hash = "";
  document.querySelector(".brand").href = previewHome;
}

const channels = {
  imu: "IMU",
  pose: "Pose",
  wheel_left: "Left wheel",
  wheel_right: "Right wheel",
  motor: "Motor command",
};

const incidentStatuses = {
  incident: "Incident detected",
  no_fault_detected: "No fault detected",
  insufficient_evidence: "Insufficient evidence",
};

const incidentSources = {
  llm: "Model · evidence checked",
  rule: "Rule-based summary",
  fallback: "Rule-based fallback",
};

const fallbackLabels = {
  model_unavailable: "Model unavailable",
  invalid_response: "Model response rejected",
  validation_failed: "Model response rejected",
  finding_limit: "Evidence exceeds model limit",
  prompt_limit: "Evidence exceeds model limit",
};

const faultLabels = {
  sequence_dropout: "Sequence gap",
  late_delivery: "Late delivery",
  duplicate_packet: "Duplicate packet",
};

const measurements = {
  x_m: ["X position", "m"],
  y_m: ["Y position", "m"],
  yaw_rad: ["Yaw", "rad"],
  speed_rad_s: ["Wheel speed", "rad/s"],
  angular_velocity_x_rad_s: ["X angular velocity", "rad/s"],
  angular_velocity_y_rad_s: ["Y angular velocity", "rad/s"],
  angular_velocity_z_rad_s: ["Z angular velocity", "rad/s"],
  linear_acceleration_x_m_s2: ["X acceleration", "m/s²"],
  linear_acceleration_y_m_s2: ["Y acceleration", "m/s²"],
  linear_acceleration_z_m_s2: ["Z acceleration", "m/s²"],
  left_command: ["Left target speed", "rad/s"],
  right_command: ["Right target speed", "rad/s"],
};

const numberFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4 });
let runs = [];
let requestNumber = 0;
let readController;
let run;
let signals = new Map();
let samples = [];
let gaps = [];
let selectedIndex = 0;
let selectedGapTime = null;
let visionScene;
let visionSamples = new Map();
let imuTimes = new Set();
let imuGaps = [];
let firstImuGapFrame;
let requestedRun;
let rawLink;

function channelLabel(channel) {
  return Object.hasOwn(channels, channel) ? channels[channel] : channel;
}

function measurement(key) {
  return Object.hasOwn(measurements, key) ? measurements[key] : [key.replaceAll("_", " "), ""];
}

function seconds(nanoseconds, places = 3) {
  return `${(nanoseconds / 1e9).toFixed(places)} s`;
}

function clockTime(nanoseconds) {
  return seconds(nanoseconds, nanoseconds % 1_000 === 0 ? 6 : 9);
}

function element(tag, content, className) {
  const node = document.createElement(tag);
  if (content !== undefined) node.textContent = content;
  if (className) node.className = className;
  return node;
}

function pair(label, value, active = false) {
  const row = element("div");
  row.append(element("dt", label), element("dd", value, active ? "selected-value" : undefined));
  return row;
}

function option(select, value, label) {
  select.add(new Option(label, value));
}

async function fetchJson(url, signal) {
  const response = await fetch(url, { signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

async function listRecordings() {
  if (!staticPreview) return fetchJson("/api/runs");
  if (embedded) {
    return JSON.parse(embedded.textContent).map(({ samples: omitted, ...recording }) => recording);
  }
  return fetchJson("/preview-data/index.json");
}

async function readSamples(runId, signal) {
  const encoded = encodeURIComponent(runId);
  if (!staticPreview) return fetchJson(`/api/runs/${encoded}/samples`, signal);
  if (embedded) return JSON.parse(embedded.textContent).find((recording) => recording.run_id === runId).samples;
  const recording = await fetchJson(`/preview-data/${encoded}.json`, signal);
  return recording.samples;
}

function loadState(message, retry) {
  $("load-text").textContent = message;
  $("retry").hidden = !retry;
  $("load-state").hidden = false;
  $("run-content").hidden = true;
  $("run-view-live").textContent = "";
}

function renderRunOptions() {
  $("run-list").replaceChildren();
  runSelect.replaceChildren();
  $("run-count").hidden = runs.length === 0;
  $("run-count").textContent = numberFormat.format(runs.length);
  $("mobile-run").hidden = runs.length === 0;

  for (const recording of runs) {
    const button = element("button", undefined, "run-option");
    button.type = "button";
    button.dataset.run = recording.run_id;
    button.setAttribute("aria-pressed", "false");
    button.append(
      element("strong", recording.run_id),
      element("span", `${seconds(recording.duration_ns, 1)} · seed ${recording.seed}`),
    );
    button.addEventListener("click", () => openRun(recording.run_id));
    $("run-list").append(button);
    option(runSelect, recording.run_id, `${recording.run_id} · ${seconds(recording.duration_ns, 1)}`);
  }
}

function updateRunSelection(id) {
  runSelect.value = id;
  for (const button of $("run-list").children) {
    button.setAttribute("aria-pressed", String(button.dataset.run === id));
  }
}

function groupSamples(recordedSamples) {
  const grouped = new Map();
  for (const sample of recordedSamples) {
    if (!grouped.has(sample.channel)) grouped.set(sample.channel, []);
    grouped.get(sample.channel).push(sample);
  }
  for (const signal of grouped.values()) {
    signal.sort((a, b) => a.sequence - b.sequence);
  }
  return grouped;
}

function findGaps(recordedSamples) {
  const ranges = [];
  for (let index = 1; index < recordedSamples.length; index += 1) {
    const before = recordedSamples[index - 1];
    const after = recordedSamples[index];
    const missing = after.sequence - before.sequence - 1;
    if (missing > 0) {
      const period = (after.sample_time_ns - before.sample_time_ns) / (missing + 1);
      ranges.push({
        index,
        missing,
        firstSequence: before.sequence + 1,
        lastSequence: after.sequence - 1,
        estimatedStart: before.sample_time_ns + period,
        end: after.sample_time_ns,
      });
    }
  }
  return ranges;
}

function containsTime(gap, timestamp) {
  return timestamp >= gap.estimatedStart && timestamp < gap.end;
}

function prepareVision() {
  const pose = (signals.get("pose") ?? []).filter(({ values }) => (
    Number.isFinite(values.x_m) && Number.isFinite(values.y_m) && Number.isFinite(values.yaw_rad)
  ));
  pose.sort((a, b) => a.sample_time_ns - b.sample_time_ns);
  visionSamples = new Map(pose.map((sample) => [sample.sample_time_ns, sample]));
  visionScene = pose.length > 0 && visionContext ? createOverheadScene(pose) : null;
  const imu = signals.get("imu") ?? [];
  imuTimes = new Set(imu.map((sample) => sample.sample_time_ns));
  imuGaps = findGaps(imu);
  firstImuGapFrame = pose.find(({ sample_time_ns }) => (
    !imuTimes.has(sample_time_ns) && imuGaps.some((gap) => containsTime(gap, sample_time_ns))
  ));
  visionJump.hidden = !visionScene || !firstImuGapFrame;
  $("vision-content").hidden = !visionScene;
  $("vision-unavailable").hidden = Boolean(visionScene);
  $("vision-unavailable").textContent = visionContext
    ? "This recording has no usable rover pose samples."
    : "This browser could not open the overhead view.";
}

function paintDetection({ x, y, width, height, centerX, centerY }) {
  const ctx = visionContext;
  ctx.save();
  ctx.strokeStyle = "#d2ef83";
  ctx.lineWidth = 2;
  ctx.strokeRect(x - 4, y - 4, width + 8, height + 8);
  ctx.beginPath();
  ctx.moveTo(centerX - 6, centerY);
  ctx.lineTo(centerX + 6, centerY);
  ctx.moveTo(centerX, centerY - 6);
  ctx.lineTo(centerX, centerY + 6);
  ctx.stroke();
  ctx.restore();
}

function renderVision(timestamp) {
  if (!visionScene) return;
  const pose = visionSamples.get(timestamp);
  renderOverheadFrame(visionContext, visionScene, pose ?? null);
  const { width, height } = visionFrame;
  const detection = pose
    ? detectRoverMarker(visionContext.getImageData(0, 0, width, height).data, width, height)
    : null;
  visionOverlay.disabled = !detection;
  if (detection && visionOverlay.checked) paintDetection(detection);

  const inImuGap = timestamp !== null && !imuTimes.has(timestamp)
    && imuGaps.some((gap) => containsTime(gap, timestamp));
  const status = $("vision-frame-summary");
  const time = timestamp === null ? "the selected time" : seconds(timestamp);
  status.classList.toggle("has-gap", inImuGap);
  if (inImuGap && detection) {
    status.textContent = `IMU reading missing at ${time}. Rover marker still visible.`;
  } else if (!pose) {
    status.textContent = `No pose sample at ${time}.`;
  } else {
    status.textContent = detection ? "Rover marker detected" : "No rover marker detected";
  }
  const center = detection ? `(${Math.round(detection.centerX)}, ${Math.round(detection.centerY)}) px` : "—";
  const box = detection ? `${detection.width} × ${detection.height} px` : "—";
  $("vision-values").replaceChildren(
    pair("Replay clock", timestamp === null ? "—" : seconds(timestamp)),
    pair("Marker center", center),
    pair("Bounding box", box),
  );
}

function renderOverview(recordedSamples) {
  const missing = [...signals.values()].flatMap(findGaps).reduce((sum, gap) => sum + gap.missing, 0);
  $("run-title").textContent = run.run_id;
  $("run-context").textContent = `${run.scenario.replaceAll("_", " ").replaceAll("-", " ")} · seed ${run.seed}`;
  $("duration").textContent = seconds(run.duration_ns, 1);
  $("sample-count").textContent = numberFormat.format(recordedSamples.length);
  $("missing-count").textContent = numberFormat.format(missing);
  $("missing-count").classList.toggle("has-gap", missing > 0);
  const badge = $("run-badge");
  badge.textContent = "No gaps observed";
  if (missing > 0) badge.textContent = "Sequence gap observed";
  if (recordedSamples.length === 0) badge.textContent = "No readings";
  badge.classList.toggle("has-gap", missing > 0);
  badge.classList.toggle("no-data", recordedSamples.length === 0);
}

function updateRawLink(recording, recordedSamples) {
  const link = $("recording-link");
  if (rawLink) URL.revokeObjectURL(rawLink);
  if (staticPreview) {
    const file = new Blob([JSON.stringify(recordedSamples, null, 2)], { type: "application/json" });
    rawLink = URL.createObjectURL(file);
    link.href = rawLink;
    link.download = `${recording.run_id}-samples.json`;
    link.firstChild.textContent = "Download raw samples ";
    return;
  }
  link.href = `/api/runs/${encodeURIComponent(recording.run_id)}/samples`;
  link.removeAttribute("download");
}

function timeLabel(timestamp) {
  if (timestamp % 1e9 === 0) return seconds(timestamp, 0);
  return seconds(timestamp, 1);
}

function yLabel(value) {
  if (Math.abs(value) >= 1e4 || (value !== 0 && Math.abs(value) < .001)) {
    return value.toExponential(1);
  }
  return numberFormat.format(value);
}

function chartGeometry() {
  const bounds = timeline.getBoundingClientRect();
  return {
    width: bounds.width,
    height: bounds.height,
    left: bounds.width < 340 ? 44 : 55,
    right: bounds.width - 13,
    top: 12,
    bottom: bounds.height - 29,
  };
}

function describeChart(length, range, label, unit) {
  const description = $("chart-description");
  if (length === 0) {
    description.textContent = "No readings for this measurement.";
    return;
  }
  const missing = gaps.reduce((sum, gap) => sum + gap.missing, 0);
  description.textContent = `${label} ranges from ${yLabel(range.min)} to ${yLabel(range.max)} ${unit} across ${length} recorded values. ${missing} sequence numbers are missing between recorded samples in this channel. Use Inspect sample to read exact values.`;
}

function drawTimeline() {
  if (!context || timeline.offsetWidth === 0 || !run) return;
  const geometry = chartGeometry();
  const density = Math.min(window.devicePixelRatio || 1, 3);
  timeline.width = Math.floor(geometry.width * density);
  timeline.height = Math.floor(geometry.height * density);
  context.setTransform(density, 0, 0, density, 0, 0);
  const { left, right, top, bottom, width, height } = geometry;
  context.clearRect(0, 0, width, height);
  const metric = metricSelect.value;
  const [label, unit] = measurement(metric);
  const points = samples.filter((sample) => Number.isFinite(sample.values[metric]));
  const plot = points.map((sample) => ({ sample, value: sample.values[metric] }));
  timeline.setAttribute("aria-label", plot.length ? `${label} over time` : "Empty signal chart");
  context.font = "11px ui-monospace, monospace";
  if (plot.length === 0) {
    describeChart(0);
    context.fillStyle = "#a9afa2";
    context.textAlign = "center";
    context.fillText("No readings to plot", width / 2, height / 2);
    return;
  }

  let min = plot[0].value;
  let max = min;
  for (const point of plot) {
    min = Math.min(min, point.value);
    max = Math.max(max, point.value);
  }
  describeChart(plot.length, { min, max }, label, unit);
  const padding = min === max ? Math.max(Math.abs(min) * .1, .01) : (max - min) * .07;
  min -= padding;
  max += padding;
  const duration = run.duration_ns || 1;
  const x = (time) => left + (right - left) * time / duration;
  const y = (value) => bottom - (bottom - top) * (value - min) / (max - min);

  const verticalTicks = width < 330 ? 3 : 5;
  for (let tick = 0; tick <= verticalTicks; tick += 1) {
    const timestamp = Math.round(duration * tick / verticalTicks);
    const position = x(timestamp);
    line(position, top, position, bottom, "#292d25");
    context.fillStyle = "#a9afa2";
    context.textAlign = tick === 0 ? "left" : tick === verticalTicks ? "right" : "center";
    context.fillText(timeLabel(timestamp), position, bottom + 17);
  }
  for (let tick = 0; tick <= 3; tick += 1) {
    const value = min + (max - min) * tick / 3;
    const position = y(value);
    line(left, position, right, position, "#363a32");
    context.fillStyle = "#a9afa2";
    context.textAlign = "right";
    context.fillText(yLabel(value), left - 5, position + 4, left - 9);
  }

  for (const gap of gaps) {
    const start = x(gap.estimatedStart);
    const end = x(gap.end);
    context.fillStyle = "#ffad6029";
    context.fillRect(start, top, Math.max(0, end - start), bottom - top);
    context.setLineDash([4, 4]);
    line(start, top, start, bottom, "#ffad60");
    line(end, top, end, bottom, "#ffad60");
    context.setLineDash([]);
  }

  context.strokeStyle = "#d2ef83";
  context.lineWidth = 1.6;
  context.beginPath();
  for (let index = 0; index < plot.length; index += 1) {
    const point = plot[index];
    const position = [x(point.sample.sample_time_ns), y(point.value)];
    const previous = plot[index - 1];
    if (previous && previous.sample.sequence + 1 === point.sample.sequence) {
      context.lineTo(...position);
    } else {
      context.moveTo(...position);
    }
  }
  context.stroke();

  if (plot.length === 1) {
    context.beginPath();
    context.arc(x(plot[0].sample.sample_time_ns), y(plot[0].value), 3, 0, Math.PI * 2);
    context.fillStyle = "#d2ef83";
    context.fill();
  }

  const selection = samples[selectedIndex];
  if (selectedGapTime !== null) {
    const selectedX = x(selectedGapTime);
    line(selectedX, top, selectedX, bottom, "#ffad60");
  } else if (selection && Number.isFinite(selection.values[metric])) {
    const selectedX = x(selection.sample_time_ns);
    const selectedY = y(selection.values[metric]);
    line(selectedX, top, selectedX, bottom, "#a9afa2");
    context.beginPath();
    context.arc(selectedX, selectedY, 4, 0, Math.PI * 2);
    context.fillStyle = "#d2ef83";
    context.fill();
    context.strokeStyle = "#131412";
    context.lineWidth = 1.3;
    context.stroke();
  }
}

function line(startX, startY, endX, endY, color) {
  context.strokeStyle = color;
  context.lineWidth = 1;
  context.beginPath();
  context.moveTo(startX, startY);
  context.lineTo(endX, endY);
  context.stroke();
}

function renderReading(index, gapTime = null) {
  selectedIndex = index;
  selectedGapTime = gapTime;
  if (index >= 0) slider.value = index;
  const sample = samples[index];
  $("sample-clocks").replaceChildren();
  $("sample-values").replaceChildren();
  renderVision(sample?.sample_time_ns ?? gapTime);

  if (gapTime !== null) {
    const time = seconds(gapTime);
    $("sample-position").textContent = `Gap · ${time}`;
    slider.setAttribute("aria-valuetext", `Gap at ${time}. Move to inspect a recorded reading.`);
    $("reading-subtitle").textContent = `${channelLabel(channelSelect.value)} reading unavailable during the gap.`;
    $("sample-clocks").append(pair("Replay time", clockTime(gapTime)));
    drawTimeline();
    return;
  }

  $("sample-position").textContent = sample ? `#${sample.sequence} · ${seconds(sample.sample_time_ns)}` : "No readings";
  slider.setAttribute("aria-valuetext", sample ? `Sequence ${sample.sequence}, ${seconds(sample.sample_time_ns)}` : "No readings");

  if (!sample) {
    $("reading-subtitle").textContent = "No reading selected";
    drawTimeline();
    return;
  }

  $("reading-subtitle").textContent = `${channelLabel(sample.channel)} · sequence ${sample.sequence}`;
  const delay = (sample.arrival_time_ns - sample.sample_time_ns) / 1e6;
  $("sample-clocks").append(
    pair("Sample time", clockTime(sample.sample_time_ns)),
    pair("Arrival time", clockTime(sample.arrival_time_ns)),
    pair("Arrival delay", `${numberFormat.format(delay)} ms`),
  );
  for (const [key, value] of Object.entries(sample.values)) {
    const [label, unit] = measurement(key);
    const formatted = `${numberFormat.format(value)} ${unit}`.trim();
    $("sample-values").append(pair(label, formatted, key === metricSelect.value));
  }
  drawTimeline();
}

function selectGapFrame(gap, timestamp) {
  slider.value = gap.index - 1;
  renderReading(-1, timestamp);
  $("run-view-live").textContent = `${channelLabel(channelSelect.value)} gap at ${seconds(timestamp)}. ${$("vision-frame-summary").textContent}`;
}

function renderGaps() {
  const gapList = $("gap-list");
  gapList.replaceChildren();
  $("gap-panel").hidden = gaps.length === 0;
  $("gap-legend").hidden = gaps.length === 0;
  for (const gap of gaps) {
    const item = element("li");
    const sequenceRange = gap.firstSequence === gap.lastSequence
      ? `#${gap.firstSequence}`
      : `#${gap.firstSequence}–${gap.lastSequence}`;
    const button = element("button", `${gap.missing} missing · ${sequenceRange} · ~${seconds(gap.estimatedStart)} to ${seconds(gap.end)}`);
    button.type = "button";
    button.setAttribute("aria-label", `${button.textContent}. Inspect the reading after this gap.`);
    button.addEventListener("click", () => {
      renderReading(gap.index);
      $("sample-title").focus();
    });
    item.append(button);
    gapList.append(item);
  }
}

function openChannel() {
  const previousMetric = metricSelect.value;
  samples = signals.get(channelSelect.value) ?? [];
  gaps = findGaps(samples);
  metricSelect.replaceChildren();
  const metrics = new Set(samples.flatMap((sample) => Object.keys(sample.values)));
  for (const key of metrics) {
    const [label, unit] = measurement(key);
    option(metricSelect, key, unit ? `${label} (${unit})` : label);
  }
  if (metrics.has(previousMetric)) {
    metricSelect.value = previousMetric;
  } else if (metrics.has("linear_acceleration_z_m_s2")) {
    metricSelect.value = "linear_acceleration_z_m_s2";
  }
  metricSelect.disabled = metrics.size === 0;
  slider.max = Math.max(0, samples.length - 1);
  slider.disabled = samples.length < 2;
  renderGaps();
  renderReading(0);
}

function readingKey({ channel, sequence, sample_time_ns, arrival_time_ns }) {
  return `${channel}:${sequence}:${sample_time_ns}:${arrival_time_ns}`;
}

function citationRow(id, reading, sampleIndexes) {
  const item = element("li", undefined, "incident-citation");
  item.append(element("code", id));
  if (!reading || !Object.hasOwn(channels, reading.channel) || !Number.isSafeInteger(reading.sequence)
      || !Number.isSafeInteger(reading.sample_time_ns) || !Number.isSafeInteger(reading.arrival_time_ns)) {
    return item;
  }

  const channel = channelLabel(reading.channel);
  const time = seconds(reading.sample_time_ns);
  const index = sampleIndexes.get(readingKey(reading)) ?? -1;
  const label = `${channel} #${reading.sequence} · ${time} capture · ${seconds(reading.arrival_time_ns)} arrival`;
  if (index === -1) {
    item.append(element("span", label));
    return item;
  }

  const button = element("button", label, "incident-reading-button");
  button.type = "button";
  button.setAttribute("aria-label", `Inspect ${channel} reading ${reading.sequence} at ${time}`);
  button.addEventListener("click", () => {
    channelSelect.value = reading.channel;
    openChannel();
    renderReading(index);
    $("sample-title").focus();
  });
  item.append(button);
  return item;
}

function renderIncidentSummary(payload) {
  const summary = payload?.summary;
  if (!summary || !Object.hasOwn(incidentStatuses, summary.status) || !Array.isArray(summary.claims)) return;

  const source = $("incident-source");
  const knownSource = Object.hasOwn(incidentSources, payload.source);
  source.textContent = knownSource ? incidentSources[payload.source] : "";
  if (payload.source === "fallback" && Object.hasOwn(fallbackLabels, payload.fallback_reason)) {
    source.textContent += ` · ${fallbackLabels[payload.fallback_reason]}`;
  }
  source.hidden = !knownSource;
  $("incident-status").textContent = incidentStatuses[summary.status];
  incidentPanel.classList.toggle("has-incident", summary.status === "incident");

  const narrative = Array.isArray(payload.narrative) ? payload.narrative : [payload.narrative];
  $("incident-narrative").replaceChildren(...narrative.filter((line) => typeof line === "string" && line.trim())
    .map((line) => element("p", line)));

  const readings = new Map();
  for (const reading of Array.isArray(payload.readings) ? payload.readings : []) {
    const id = reading?.reading_id ?? reading?.id;
    if (typeof id === "string") readings.set(id, reading);
  }
  const sampleIndexes = new Map();
  if (readings.size > 0) {
    for (const signal of signals.values()) {
      signal.forEach((sample, index) => {
        const key = readingKey(sample);
        sampleIndexes.set(key, sampleIndexes.has(key) ? -1 : index);
      });
    }
  }
  const items = [];
  for (const claim of summary.claims) {
    if (!claim || !Object.hasOwn(faultLabels, claim.kind) || !Object.hasOwn(channels, claim.channel)
        || !Array.isArray(claim.citation_ids)) continue;
    const ids = [...new Set(claim.citation_ids.filter((id) => typeof id === "string"))];
    if (ids.length === 0) continue;

    const item = element("li", undefined, "incident-claim");
    const label = `${faultLabels[claim.kind]} · ${channelLabel(claim.channel)}`;
    const sources = element("ul", undefined, "incident-citations");
    sources.append(...ids.map((id) => citationRow(id, readings.get(id), sampleIndexes)));
    item.append(element("h3", label), sources);
    items.push(item);
  }
  $("incident-claims").replaceChildren(...items);
  const details = $("incident-evidence");
  details.open = false;
  details.hidden = items.length === 0;
  incidentPanel.hidden = false;
}

async function loadIncidentSummary(recording, attempt, signal) {
  try {
    const payload = staticPreview ? recording.incident_summary
      : await fetchJson(`/api/runs/${encodeURIComponent(recording.run_id)}/summary`, signal);
    if (attempt === requestNumber) renderIncidentSummary(payload);
  } catch {
    // A missing summary or unavailable service does not interrupt the replay.
  }
}

async function openRun(id) {
  const recording = runs.find((item) => item.run_id === id);
  if (!recording) return;
  requestedRun = id;
  updateRunSelection(id);
  const attempt = ++requestNumber;
  readController?.abort();
  readController = new AbortController();
  incidentPanel.hidden = true;
  loadState(`Loading ${id}…`, false);

  try {
    const readings = await readSamples(id, readController.signal);
    if (attempt !== requestNumber) return;
    if (!Array.isArray(readings)) throw new Error("Expected an array of readings");

    run = recording;
    signals = groupSamples(readings);
    prepareVision();
    const previousChannel = channelSelect.value;
    channelSelect.replaceChildren();
    for (const channel of signals.keys()) option(channelSelect, channel, channelLabel(channel));
    channelSelect.disabled = signals.size === 0;
    if (signals.has(previousChannel)) {
      channelSelect.value = previousChannel;
    } else if (signals.has("imu")) {
      channelSelect.value = "imu";
    }

    renderOverview(readings);
    updateRawLink(recording, readings);
    $("load-state").hidden = true;
    $("run-content").hidden = false;
    openChannel();
    $("run-view-live").textContent = `${id} loaded with ${readings.length} readings.`;
    void loadIncidentSummary(recording, attempt, readController.signal);
    try {
      const current = new URL(location.href);
      current.searchParams.set("run", id);
      history.replaceState(null, "", current);
    } catch {
      // Some file viewers restrict changing the location of an embedded preview.
    }
  } catch (error) {
    if (attempt !== requestNumber || error.name === "AbortError") return;
    loadState(`Could not load readings for ${id}.`, true);
  }
}

async function initialize() {
  requestedRun = undefined;
  loadState("Loading recordings…", false);

  try {
    runs = await listRecordings();
    if (!Array.isArray(runs)) throw new Error("Expected an array of recordings");
    renderRunOptions();
    if (runs.length === 0) {
      loadState("No recordings are available yet.", true);
      return;
    }
    const wanted = new URLSearchParams(location.search).get("run");
    const selected = runs.some((item) => item.run_id === wanted) ? wanted : runs[0].run_id;
    await openRun(selected);
  } catch {
    loadState("Could not load recordings.", true);
  }
}

$("retry").addEventListener("click", () => requestedRun ? openRun(requestedRun) : initialize());
runSelect.addEventListener("change", () => openRun(runSelect.value));
channelSelect.addEventListener("change", openChannel);
metricSelect.addEventListener("change", () => renderReading(selectedIndex, selectedGapTime));
slider.addEventListener("input", () => renderReading(Number(slider.value)));
visionOverlay.addEventListener("change", () => renderVision(samples[selectedIndex]?.sample_time_ns ?? selectedGapTime));
visionJump.addEventListener("click", () => {
  if (!firstImuGapFrame) return;
  const timestamp = firstImuGapFrame.sample_time_ns;
  if (channelSelect.value !== "imu") {
    channelSelect.value = "imu";
    openChannel();
  }
  const gap = gaps.find((item) => containsTime(item, timestamp));
  if (gap) selectGapFrame(gap, timestamp);
});
timeline.addEventListener("click", (event) => {
  if (samples.length === 0) return;
  const { left, right } = chartGeometry();
  const localX = event.clientX - timeline.getBoundingClientRect().left;
  const timestamp = run.duration_ns * (localX - left) / (right - left);
  const gap = gaps.find((item) => containsTime(item, timestamp));
  if (gap && visionScene) {
    let nearestTime = null;
    for (const frameTime of visionSamples.keys()) {
      if (!containsTime(gap, frameTime)) continue;
      if (nearestTime === null || Math.abs(frameTime - timestamp) < Math.abs(nearestTime - timestamp)) {
        nearestTime = frameTime;
      }
    }
    if (nearestTime !== null) {
      selectGapFrame(gap, nearestTime);
      return;
    }
  }
  let nearest = 0;
  for (let index = 1; index < samples.length; index += 1) {
    const difference = Math.abs(samples[index].sample_time_ns - timestamp);
    if (difference < Math.abs(samples[nearest].sample_time_ns - timestamp)) nearest = index;
  }
  renderReading(nearest);
});
new ResizeObserver(drawTimeline).observe(timeline);
initialize();
