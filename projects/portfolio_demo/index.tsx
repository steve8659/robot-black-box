import { Composition, registerRoot } from "remotion";
import "@fontsource-variable/inter";
import { PortfolioDemo, type DemoProps } from "./Demo";
import data from "./case.json";
import "./style.css";

const DemoRoot = () => (
  <Composition
    id="RobotBlackBox"
    component={PortfolioDemo}
    fps={30}
    width={1920}
    height={1080}
    durationInFrames={900}
    defaultProps={data as DemoProps}
  />
);

registerRoot(DemoRoot);
