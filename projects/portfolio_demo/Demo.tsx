import type { ReactNode } from "react";
import {
  AbsoluteFill, Easing, Img, interpolate, OffthreadVideo, Sequence, staticFile,
  useCurrentFrame, useVideoConfig,
} from "remotion";
import { linearTiming, TransitionSeries } from "@remotion/transitions";
import { focusPull } from "./vendor/focus-pull";
import { SoftBlurIn } from "./vendor/soft-blur-in";

type Reading = { id: string; sequence: number; seconds: number };
type Gap = {
  firstSequence: number;
  lastSequence: number;
  missing: number;
  startSeconds: number;
  resumeSeconds: number;
  brackets: [Reading, Reading];
  displacementMeters: number;
};
type Telemetry = {
  incidentId: string;
  healthyId: string;
  seed: number;
  referenceSeconds: number[];
  incidentSeconds: number[];
  gap: Gap;
};

export type DemoProps = {
  projectName: string;
  repo: string;
  hero: { file: string; startSeconds: number };
  evidence: { file: string; kind: "image" | "video" };
  telemetry: Telemetry;
};

const clock = (seconds: number) => `${seconds.toFixed(3)} s`;
const clamp = { extrapolateLeft: "clamp", extrapolateRight: "clamp" } as const;

function Brand({ name }: { name: string }) {
  return (
    <div className="brand">
      <span className="brand-mark" aria-hidden="true"><i /><i /><i /></span>
      <span>{name}</span>
    </div>
  );
}

function Rise({ delay = 0, children }: { delay?: number; children: ReactNode }) {
  const frame = useCurrentFrame();
  const enter = interpolate(frame - delay, [0, 15], [0, 1], {
    ...clamp,
    easing: Easing.out(Easing.cubic),
  });
  return <div style={{ opacity: enter, transform: `translateY(${(1 - enter) * 28}px)` }}>{children}</div>;
}

function Header({ name, label }: { name: string; label: string }) {
  return (
    <header className="scene-header">
      <Brand name={name} />
      <span className="mono header-label">{label}</span>
    </header>
  );
}

function Hero({ projectName, hero, telemetry }: DemoProps) {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const seconds = hero.startSeconds + frame / fps;
  const { gap } = telemetry;
  const missing = seconds >= gap.startSeconds && seconds < gap.resumeSeconds;
  return (
    <AbsoluteFill className="scene hero">
      <Header name={projectName} label="MuJoCo simulation" />
      <div className="hero-layout">
        <div className="hero-copy">
          <p className="kicker">Incident replay</p>
          <h1>The rover<br />kept moving.</h1>
          <Rise delay={9}><p className="hero-sub">Its motion readings<br />stopped arriving.</p></Rise>
        </div>
        <div className="hero-media">
          <OffthreadVideo src={staticFile(hero.file)} className="rover-film" muted />
          <div className="media-bar mono">
            <span>{telemetry.incidentId}</span><span>{clock(seconds)}</span>
          </div>
          <div className={`sensor-state ${missing ? "sensor-gap" : ""}`}>
            <span className="state-dot" />
            {missing ? "IMU reading missing" : "IMU reading recorded"}
          </div>
        </div>
      </div>
    </AbsoluteFill>
  );
}

function SignalRows({ telemetry }: { telemetry: Telemetry }) {
  const frame = useCurrentFrame();
  const { gap } = telemetry;
  const chartStart = Math.floor((gap.startSeconds - 0.45) * 2) / 2;
  const chartEnd = Math.ceil((gap.resumeSeconds + 0.55) * 2) / 2;
  const percent = (t: number) => (t - chartStart) * 100 / (chartEnd - chartStart);
  const from = percent(gap.startSeconds);
  const to = percent(gap.resumeSeconds);
  const progress = interpolate(frame, [18, 105], [0, 1], clamp);
  const lanes = [
    { label: "Healthy replay", run: telemetry.healthyId, samples: telemetry.referenceSeconds },
    { label: "Incident replay", run: telemetry.incidentId, samples: telemetry.incidentSeconds },
  ];
  return (
    <div className="signal-panel">
      <div className="signal-title">
        <div>IMU readings</div><span className="mono">Same route · seed {telemetry.seed}</span>
      </div>
      <div className="signal-lanes">
        {lanes.map(({ label, run, samples }, index) => (
          <div className="signal-lane" key={run}>
            <div className="lane-name"><strong>{label}</strong><span className="mono">{run}</span></div>
            <div className="sample-track">
              <div className="track-line" />
              {index === 1 && <div className="gap-shade" style={{left: `${from}%`, width: `${to - from}%`}} />}
              {samples.filter(t => t >= chartStart && t <= chartEnd).map(t => {
                const at = percent(t);
                return (
                  <span className="sample-point" key={t}
                    style={{ left: `${at}%`, opacity: at <= progress * 100 ? 1 : 0.29 }} />
                );
              })}
              {index === 1 && <span className="gap-range mono" style={{left: `${(from + to) / 2}%`}}>
                #{gap.firstSequence}–{gap.lastSequence}
              </span>}
            </div>
          </div>
        ))}
      </div>
      <div className="signal-axis">
        <div className="ticks mono">
          <span style={{left: 0}}>{chartStart.toFixed(1)} s</span>
          <span className="axis-highlight" style={{left: `${from}%`}}>{gap.startSeconds.toFixed(1)} s</span>
          <span className="axis-highlight" style={{left: `${to}%`}}>{gap.resumeSeconds.toFixed(1)} s</span>
          <span style={{left: "100%"}}>{chartEnd.toFixed(1)} s</span>
        </div>
      </div>
      <div className="signal-caption"><span className="key-dot" />One dot per recorded sample</div>
    </div>
  );
}

function Incident({ projectName, telemetry }: DemoProps) {
  const { gap } = telemetry;
  return (
    <AbsoluteFill className="scene incident">
      <Header name={projectName} label="Compare recordings" />
      <div className="incident-layout">
        <div className="incident-copy">
          <div className="stat-entrance" aria-label={String(gap.missing)}>
            <SoftBlurIn text={String(gap.missing)} fontSize={258} fontWeight={760} color="#ffad66" blur={9} speed={1.35} />
          </div>
          <h2>readings<br />missing</h2>
          <p>The matched healthy run kept recording through the same turn.</p>
        </div>
        <Rise delay={7}><SignalRows telemetry={telemetry} /></Rise>
      </div>
    </AbsoluteFill>
  );
}

function Evidence({ projectName, evidence, telemetry }: DemoProps) {
  const { gap } = telemetry;
  return (
    <AbsoluteFill className="scene evidence">
      <Header name={projectName} label="Verify the alert" />
      <div className="evidence-layout">
        <div className="evidence-copy">
          <h2>Inspect the<br />evidence.</h2>
          <p>Open the readings on either side of the gap.</p>
          <div className="reading-pair">
            {gap.brackets.map((point, index) => (
              <Rise delay={13 + 6 * index} key={point.id}>
                <div className="reading">
                  <span className="reading-label">{index === 0 ? "Last before gap" : "First after gap"}</span>
                  <strong>{clock(point.seconds)}</strong>
                  <span className="mono">{point.id} · IMU #{point.sequence}</span>
                </div>
              </Rise>
            ))}
          </div>
          <p className="displacement">
            Pose telemetry shows <strong>{gap.displacementMeters.toFixed(2)} m</strong> of net movement between those readings.
          </p>
        </div>
        <Rise delay={6}>
          <figure className="evidence-frame">
            <figcaption>Replay explorer</figcaption>
            {evidence.kind === "image" ? (
              <Img className="evidence-screen" src={staticFile(evidence.file)}
                alt="The replay explorer shows the missing IMU readings and both cited observations." />
            ) : (
              <OffthreadVideo className="evidence-screen" src={staticFile(evidence.file)} muted />
            )}
          </figure>
        </Rise>
      </div>
    </AbsoluteFill>
  );
}

function Close({ projectName, repo }: DemoProps) {
  return (
    <AbsoluteFill className="scene closing">
      <Header name={projectName} label="Portfolio demo" />
      <div className="end-content">
        <h2>Explore the<br /><em>incident replay.</em></h2>
        <Rise delay={32}>
          <div className="end-bottom">
            <p>Run it locally from a single HTML file.</p>
            <div className="repo-address mono">{repo}<span aria-hidden="true">↗</span></div>
          </div>
        </Rise>
      </div>
      <div className="end-caption">MuJoCo · FastAPI · PostgreSQL</div>
    </AbsoluteFill>
  );
}

export function PortfolioDemo(props: DemoProps) {
  return (
    <AbsoluteFill className="demo">
      <Sequence durationInFrames={180} name="Rover's motion sensor drops out">
        <Hero {...props} />
      </Sequence>
      <Sequence from={180} durationInFrames={240} name="Compare healthy and incident recordings">
        <Incident {...props} />
      </Sequence>
      <Sequence from={420} durationInFrames={480} name="Cited evidence and project link">
        <TransitionSeries>
          <TransitionSeries.Sequence durationInFrames={300}>
            <Evidence {...props} />
          </TransitionSeries.Sequence>
          <TransitionSeries.Transition presentation={focusPull({ blur: 9 })} timing={linearTiming({ durationInFrames: 46 })} />
          <TransitionSeries.Sequence durationInFrames={226}>
            <Close {...props} />
          </TransitionSeries.Sequence>
        </TransitionSeries>
      </Sequence>
    </AbsoluteFill>
  );
}
