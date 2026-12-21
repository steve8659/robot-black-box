"""Bundle the run explorer and two simulator recordings into one HTML file."""

import argparse
from base64 import b64encode
import json
from pathlib import Path
import re

from projects.incident_summaries.inference import generate_summary
from projects.telemetry_validation.benchmark import Packet
from robot_black_box.simulator import generate


def build(output: Path, recording_dir: Path) -> None:
    web = Path(__file__).resolve().parents[1] / "web"
    paths = generate(recording_dir)
    recordings = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    for recording in recordings:
        packets = tuple(Packet(
            sample["channel"], sample["sequence"], sample["sample_time_ns"], sample["arrival_time_ns"],
        ) for sample in recording["samples"])
        recording["incident_summary"] = generate_summary(packets).as_dict()
    data = json.dumps(recordings, separators=(",", ":"), allow_nan=False)
    data = data.replace("<", r"\u003c")
    template = (web / "index.html").read_text(encoding="utf-8")
    styles = (web / "styles.css").read_text(encoding="utf-8")
    script = (web / "explorer.js").read_text(encoding="utf-8")
    vision_module = b64encode((web / "vision.js").read_bytes()).decode("ascii")
    vision_import = 'from "./vision.js";'
    if script.count(vision_import) != 1:
        raise ValueError("Expected one vision.js import in explorer.js")
    script = script.replace(
        vision_import, f'from "data:text/javascript;base64,{vision_module}";', 1
    )

    template = template.replace('data-source="api"', 'data-source="static"', 1)
    template = template.replace('href="/"', 'href="#top"', 1)
    template = template.replace(
        '<link rel="stylesheet" href="/styles.css">', f"<style>\n{styles}\n</style>", 1
    )
    script = re.sub(r"</script", lambda match: r"<\/" + match.group()[2:], script, flags=re.I)
    template = template.replace(
        '<script type="module" src="/explorer.js"></script>',
        f'<script id="preview-recordings" type="application/json">{data}</script>\n'
        f'<script type="module">\n{script}\n</script>',
        1,
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(template, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--recordings", type=Path, default=Path("recordings"))
    args = parser.parse_args()
    build(args.output, args.recordings)


if __name__ == "__main__":
    main()
