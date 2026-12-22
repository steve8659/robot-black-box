# Robot Black Box Windows launcher

Download `Robot_Black_Box_Windows.zip` from the artifacts on a successful [GitHub build](https://github.com/steve8659/robot-black-box/actions/workflows/ci.yml?query=branch%3Amain). On a 64-bit Intel or AMD Windows PC, choose **Extract All**. Open the extracted **Robot Black Box** folder and double-click **Start Robot Black Box.exe**.

| What you want to do | What to click | First-time setup |
| --- | --- | --- |
| Watch the 30-second demo | Play | None |
| Inspect a recorded IMU dropout | **Open saved replay** | None |
| Run a fresh simulation | **Start lab**, then **Run IMU dropout** and **Live replay** | Install [Docker Desktop](https://docs.docker.com/desktop/setup/install/windows-install/) and complete its first launch |
| Preview or render the editable composition | **Start editor**, then **Open Studio** | Install [Node.js LTS](https://nodejs.org/en/download) with npm |

The first lab start downloads and builds its containers. The first editor start installs the pinned Remotion dependencies. Both show progress in the launcher. **Stop lab** shuts down its containers and preserves the recorded runs. **Quit launcher** closes Remotion Studio. Use **Stop lab** before quitting to free the memory used by its containers.

The launcher opens the default browser. It uses ports 8765 for the launcher, 8010 for the lab, 9191 for Prometheus, and 3010 for Studio. All four listen on loopback. The launcher uses the separate `rbb-desktop` Compose project so its recordings and containers can coexist with the developer stack.

## Build the package

CI builds the x64 launcher with Go and bundles the tracked project files and the executable using [package_windows.py](package_windows.py). The workflow exercises the saved replay and Remotion on Windows and the Docker lab on Linux. To reproduce the package locally, use the build and package steps in [the workflow](../../.github/workflows/ci.yml).
