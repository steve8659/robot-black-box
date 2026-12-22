"""Bundle the Windows GUI executable with the tracked lab and video sources."""

from argparse import ArgumentParser
from pathlib import Path
from subprocess import check_output
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    files = check_output(["git", "ls-files", "-z"], cwd=ROOT).decode("utf-8").split("\0")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(args.output, "w", compression=ZIP_DEFLATED) as bundle:
        directory = "Robot Black Box"
        bundle.write(args.executable, f"{directory}/Start Robot Black Box.exe")
        for name in filter(None, files):
            if not name.startswith(".github/"):
                bundle.write(ROOT / name, f"{directory}/{name}")


if __name__ == "__main__":
    main()
