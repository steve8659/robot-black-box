"""Exercise a built launcher through its normal localhost controls."""

from argparse import ArgumentParser
from contextlib import suppress
from json import load
from pathlib import Path
from subprocess import Popen
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

ORIGIN = "http://127.0.0.1:8765"
HTTP = build_opener(ProxyHandler({}))


def get_json(url: str) -> dict:
    with HTTP.open(url, timeout=5) as response:
        return load(response)


def wait_status(predicate, timeout: int) -> dict:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with suppress(URLError, TimeoutError):
            state = get_json(ORIGIN + "/status")
            if predicate(state):
                return state
        sleep(0.5)
    raise TimeoutError("Launcher did not reach the expected state")


def action(name: str, timeout: int = 180) -> dict:
    state = get_json(ORIGIN + "/status")
    request = Request(
        f"{ORIGIN}/action/{name}",
        method="POST",
        headers={"Origin": ORIGIN, "X-Launcher-Token": state["Token"]},
    )
    with HTTP.open(request, timeout=5) as response:
        assert response.status == 202
    result = wait_status(lambda state: not state["Busy"], timeout)
    assert not result["Failed"], result["Message"]
    print(f"{name} — {result['Message']}", flush=True)
    return result


def verify_desktop_assets() -> None:
    with HTTP.open(ORIGIN, timeout=5) as response:
        assert b"Open saved replay" in response.read()
    with HTTP.open(ORIGIN + "/replay?run=run-002", timeout=5) as response:
        assert b"run-002" in response.read()
    request = Request(ORIGIN + "/demo.mp4", headers={"Range": "bytes=0-63"})
    with HTTP.open(request, timeout=5) as response:
        assert response.status == 206 and b"ftyp" in response.read()


def verify_lab() -> None:
    assert action("start-lab", 960)["LabRunning"]
    result = action("run-incident", 170)
    run_id = result["ReplayURL"].split("?run=")[1]
    path = f"http://127.0.0.1:8010/api/runs/{run_id}"
    assert get_json(path)["sample_count"] == 585
    evidence = get_json(path + "/summary")
    assert evidence["source"] == "rule"
    assert any(
        claim["kind"] == "sequence_dropout" and claim["channel"] == "imu"
        and claim["count"] == 15 and claim["citation_ids"]
        for claim in evidence["summary"]["claims"]
    )
    assert not action("stop-lab")["LabRunning"]


def verify_studio() -> None:
    assert action("start-studio", 610)["StudioRunning"]
    with HTTP.open("http://127.0.0.1:3010/", timeout=5) as response:
        assert response.status == 200
    assert not action("stop-studio")["StudioRunning"]


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--lab", action="store_true")
    parser.add_argument("--studio", action="store_true")
    args = parser.parse_args()
    with Popen([str(args.executable.resolve()), "--headless", "--root", str(args.root.resolve())]) as process:
        try:
            wait_status(lambda state: bool(state["Token"]), 15)
            verify_desktop_assets()
            if args.lab:
                verify_lab()
            if args.studio:
                verify_studio()
            assert action("quit", 2)["Closing"]
            assert process.wait(timeout=10) == 0
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    main()
