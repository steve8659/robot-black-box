# Robot Black Box portfolio demo

The 30-second video follows an injected IMU dropout on the simulated rover. It compares the matched recordings and opens the two readings that bracket the gap. The footage shows the MuJoCo rover, and the evidence screen comes from the offline replay.

## Edit and render

Run these commands from this directory with Node.js installed.

```bash
npm ci
npm run studio
npm run render
```

Open the `RobotBlackBox` composition in Remotion Studio. The render command exports a 1920 × 1080, 30 fps MP4 in `out/`. The story is designed to read with sound off.

The composition takes its sample timestamps, missing sequence numbers, cited readings, and evidence filenames from `case.json`. Replace `public/rover.mp4` with a six-second clip and set `hero.startSeconds` to its first timestamp in the recording. For the evidence scene, set `evidence.file` to a file in `public/` and `evidence.kind` to `image` or `video`. A video used in that scene should be at least ten seconds long.

Regenerate the props from the checked-in replay with Python 3.12 or later. For a new replay, use the matching healthy and incident recording IDs. Update the footage to match the new props.

```bash
python3 prepare_case.py ../../Robot_Black_Box_Demo.html --output case.json
npm run render -- --props=case.json
```

The title animation uses Remocn's Soft Blur In. The final transition uses its Focus Pull. Their source and shared helpers are included under the MIT license. The copied files use local imports. [Remocn source](https://github.com/Remocn/remocn/tree/7a7e03f67858f1959d5d404eada792ccca212bd1) · [Component license](vendor/LICENSE)
