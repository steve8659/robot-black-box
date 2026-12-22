# Rover Localization Under Sensor Loss

A headless MuJoCo study estimates position, yaw, and gyro bias from the rover's left and right joint-velocity sensors and IMU yaw rate. Position fixes are simulated independently at 2 Hz and withheld from 4.0 to 7.5 seconds. Simulator pose is used to produce the sparse fixes and score the estimates.

In paired runs with **1°/s gyro bias**, stationary calibration reduced outage heading RMSE from **4.94° to 2.78°** and position RMSE from **0.098 m to 0.057 m** against the uncalibrated fusion baseline. Wheel-only dead reckoning still had the lowest outage position error on this workload (**0.041 m**). After position fixes returned, calibrated fusion reached **0.035 m** versus **0.062 m** for wheels alone. [Per-route and per-seed evidence](encoder-gyro-results.json)

![Outage drift rises with outage duration. The bias-state and history-calibrated filters reduce drift with persistent bias. An unobserved gain change increases drift for every filter.](bias-study.png)

<details>
<summary>10-second clip of the original single-route experiment</summary>

![The original experiment shows position recovery after fixes resume.](../../docs/demos/04_Rover_Localization.gif)

</details>

## Quickstart

From a checkout with Python 3.12 or later, simulate all three routes on CPU. The study compares wheel-only dead reckoning, wheel and gyro fusion with periodic position fixes, and the same fusion with stationary calibration and gyro-bias estimation. The three methods receive the same noisy encoder samples. The two fusion methods receive the same gyro samples and fixes.

```sh
python -m pip install '.[simulation,test]'
python -m projects.localization_lab.sensor_fusion --output /tmp/encoder-gyro-results.json
python -m pytest -q projects/localization_lab
```

The study uses 12 seeds per route and two paired gyro bias conditions. The gyro-bias calibration uses half a second of stationary IMU readings before the drive. The filter trusts fixes according to a fixed assumed measurement variance. The simulator varies actual fix noise by run. These results describe simulated sensor readouts and a constant gyro bias stress, with real hardware and in-motion bias changes still to be characterized.

## Wheel slip during turns

The traction study lowers the contact friction of the faster wheel during turns in MuJoCo. It changes the actual movement and sensor readings. Each traction setting uses the same three routes, 12 starting seeds per route, two gyro biases, sensor noise draws, and position-fix outage. At each setting, both estimators receive the same readings with no friction or slip input.

| Outside-wheel friction during turns | Wheel-only position RMSE | Calibrated fusion position RMSE | Pairs with lower fusion error |
| --- | ---: | ---: | ---: |
| Nominal, 1.20 | 0.041 m | 0.057 m | 26 / 72 |
| Reduced, 0.18 | 0.069 m | 0.044 m | 42 / 72 |
| Low, 0.08 | 0.100 m | 0.048 m | 46 / 72 |
| Very low, 0.03 | 0.464 m | 0.125 m | 60 / 72 |

RMSE pools all samples during the position-fix outage. At friction 0.08 the right slalom favored fusion in all 24 pairs, while the left turn still had lower pooled error with wheels alone. Fusion still integrates wheel-derived distance, so errors remain when the wheels spin faster than the rover moves. The coefficients define simulator contact conditions. [All 288 paired scenarios](wheel-slip-results.json)

```sh
python -m projects.localization_lab.sensor_fusion --traction-study --output /tmp/wheel-slip-results.json
```

| 1°/s gyro bias | Position RMSE during outage | Heading RMSE during outage | Position RMSE after outage |
| --- | ---: | ---: | ---: |
| Wheel encoders only | 0.041 m | 2.33° | 0.062 m |
| Wheel encoders, gyro and fixes | 0.098 m | 4.94° | 0.044 m |
| Fusion with gyro-bias calibration | 0.057 m | 2.78° | 0.035 m |

## Historical synthetic-displacement study

The earlier bias and recovery studies synthesized noisy displacement from simulator pose. Their archived results address the behavior of the scale estimators under known gain changes. To reproduce that comparison, use `python -m projects.localization_lab.bias_study --output /tmp/localization-bias.json`. [Raw results](bias-study-results.json)

## Architecture

```mermaid
flowchart TB
    A[Seeded MuJoCo routes] --> B[Shared odometry and position fixes]
    B --> C[Position-only Kalman filter]
    B --> D[History-calibrated Kalman filter]
    B --> E[Bias-state Kalman filter]
    A --> F[Drift and covariance scoring]
    C --> F
    D --> F
    E --> F
```

## Results

The experiment uses a left turn, a right slalom, and a stop-and-reverse route. Each has 48 independent noise and scale draws. The same draws are paired across six outage lengths and across bias conditions. All filters receive world-frame odometry at 10 Hz and the same position fixes at 2 Hz. The outage starts at 5 s. Outage drift measures error accumulated between the last pose before the blackout and the last pose before the first returning fix. Each table entry pools route-level squared errors descriptively.

| Position-fix outage | Position-only KF | History-calibrated KF | Bias-state KF |
| ---: | ---: | ---: | ---: |
| 0.5 s | 0.037 m | 0.019 m | 0.019 m |
| 1.0 s | 0.069 m | 0.030 m | 0.028 m |
| 2.0 s | 0.133 m | 0.048 m | 0.046 m |
| 3.5 s | 0.215 m | 0.067 m | 0.064 m |
| 5.0 s | 0.285 m | 0.081 m | 0.077 m |
| 6.0 s | 0.335 m | 0.094 m | 0.089 m |

These are the persistent-bias results. Across the three routes at 3.5 s, the bias-state drift ranged from **0.056 m to 0.074 m**. The history fit captured most of the same accuracy gain. In the stress condition, odometry gain increased another 20% at the start of the blackout. At 3.5 s, drift was **0.444 m**, **0.333 m**, and **0.329 m** respectively. A stale scale estimate remains useful in this stress case, with substantially higher errors than when the scale stays stable. [Per-route metrics and return-fix RMSE](bias-study-results.json)

### Uncertainty checks

The normalized estimation error squared (NEES) compares the true state error with the corresponding posterior covariance. The normalized innovation squared (NIS) uses the position measurement residual and innovation covariance before assimilating a fix. Both use a squared Mahalanobis distance. Position NEES and fix NIS have a reference mean of 2. Full-state NEES for the bias-state filter has a reference mean of 3. Each pointwise test uses a single epoch across 48 independent seeded runs. Under the reference model, the 95% intervals for the mean are **1.475–2.604** for the 2D statistics and **2.347–3.732** for full-state NEES. Missing fixes have no NIS value. [Consistency test reference](https://elib.dlr.de/220841/1/WENG_Shang-Ping_ENAC_Master_Thesis_Report.pdf#page=32)

| Bias-state filter, 3.5 s persistent outage | End position NEES | End full-state NEES | First return-fix NIS |
| --- | ---: | ---: | ---: |
| Left turn | 1.92 | 2.62 | 2.16 |
| Right slalom | 1.48 | 2.57 | 1.71 |
| Stop and reverse | 1.91 | 2.76 | 2.09 |

In the persistent condition, the bias-state filter's end position NEES, end full-state NEES, and return-fix NIS fell inside their pointwise intervals for all 18 route-duration combinations. In the gain-jump condition all 18 were above the upper bounds for each statistic. Position accuracy can improve while uncertainty remains overconfident. The report records the same checks for the comparator filters and the last measurement before the outage. The tests are correlated across paired conditions and epochs, so these counts are descriptive. [Full consistency report](bias-study-results.json)

### Recovery after a suspected gain jump

The filter can only raise a gain-change flag when a position fix provides an innovation. It tests the raw two-dimensional NIS at the first fix after a gap longer than 1.5 times the expected fix period. If the innovation crosses the gate, the filter adds uncertainty along the joint position and scale direction of the accumulated odometry, then adds extra scale process noise for 0.5 s. The reported trigger NIS uses covariance from before either adjustment. During the blackout both filters have identical inputs and covariance.

The conservative initial recovery run used seeds 9100–9147 and a 99th-percentile NIS trigger. At the second fix after a 3.5 s gain-jump outage, it reduced pooled position RMSE from **0.062 m to 0.045 m**. All three routes entered the pointwise NIS bounds, with position NEES in bounds on one route and full-state NEES outside on all three. [Initial report](recovery-study-initial.json.gz)

For a separate configuration, six candidates combined the 90th or 95th percentile NIS gate with three scale process-noise levels. Development seeds 9000–9023 selected the policy. Candidates had to flag at most 8% of stable-gain development trials. Selection maximized in-bound position NEES and NIS at the next fix for 3.5 s outages, then in-bound counts across all outage lengths, full-state consistency, and finally accuracy and stable-gain trigger rate. The selected policy was frozen before evaluation on seeds 9200–9247. [Development comparison](recovery-study-development.json)

For a **3.5 s gain-jump outage**, the frozen 95th-percentile gate reduced pooled position RMSE at the second returning fix from **0.063 m to 0.039 m**. Position NEES and fix NIS moved into their pointwise reference bounds on **all three routes**. The right slalom alone exceeded the full-state NEES bound, with a mean of **3.789** against an upper bound of **3.732**. The full state is $(x,y,c)$, where $c$ is the odometry-scale correction. The joint statistic includes position–scale covariance, so identifying an individual overconfident state would require a separate analysis. Outage-end NEES and the raw first-return NIS were identical for both filters across every condition and duration. [Evaluation results](recovery-study-results.json.gz)

| Second returned fix | Fixed position NEES | Recovery position NEES | Fixed NIS | Recovery NIS |
| --- | ---: | ---: | ---: | ---: |
| Left turn | 7.88 | 1.99 | 5.96 | 1.64 |
| Right slalom | 5.09 | 1.77 | 5.58 | 1.60 |
| Stop and reverse | 3.28 | 2.01 | 2.87 | 1.89 |

![At the second returning fix after a 3.5-second outage, all three routes' position NEES and NIS lie within the reference band after adaptation.](recovery-study.png)

Across all **18** gain-jump route and duration combinations, the fixed filter fell within the next-fix bounds in zero cells for all three measures. Recovery reached **9/18** for position NEES, **8/18** for NIS, and **6/18** for full-state NEES. It triggered on **582/864** gain-jump trials and **42/864** stable-gain trials. These counts pool conditions that reuse planned seed draws, so interpret them descriptively. Short outages often supply too little evidence to trip the innovation gate. Real rover measurements and broader gain-changing conditions need separate calibration.

The `.json.gz` files contain ordinary JSON. Use `gzip -dc` to unpack them. Install the analysis dependencies to reproduce the development sweep, frozen evaluation, and PNG chart.

```sh
python -m pip install -r projects/localization_lab/requirements.txt
python -m projects.localization_lab.recovery_study --calibrate --output /tmp/recovery-development.json
python -m projects.localization_lab.recovery_study --nis-gate 5.991464547107979 --walk-std 0.20 \
  --output /tmp/recovery-results.json --plot /tmp/recovery-study.png
```

## Design decisions

- The position-only filter estimates $(x,y)$. The history-calibrated filter also uses a causal least-squares fit of one odometry scale from cumulative displacement and fixes received so far. It uses that point estimate without propagating its uncertainty.
- The bias-state filter estimates $(x,y,c)$, with motion increment $(1+c)$ times the observed displacement. Position fixes jointly update position and the scale correction through their cross-covariance. The scale is modeled as constant, so it can be learned before the blackout. That correction is held during the blackout, while its uncertainty contributes to position variance.
- The recovery experiment compares two instances of the same bias-state filter. The adaptive variant changes covariance only after an observed fix exceeds the configured innovation gate. It scores recovery on all seeds at the next fix, including runs where the trigger stayed idle.
- The observation simulator computes idealized displacement from successive MuJoCo poses, applies a seeded scale, and adds 6 mm of Gaussian odometry noise per axis. Position fixes have 4 cm of Gaussian noise per axis. The filters start from the same origin and use the same sensor noise assumptions.

## Limitations

The filters consume idealized world-frame odometry and estimate one shared scale across both axes. The model has no heading, lateral slip, or traction-change state. A gain change during a blackout has no independent position measurement to reveal it. The pointwise chi-square bounds are a reference under the assumed noise model. Ground-truth scoring and covariance checks are controlled simulations using one rover asset.

## What I'd do next

Test whether a separately measured motion cue can detect a gain change during the outage. Compare calibration and covariance coverage on held-out physical rover recordings with an independent position reference.

## Historical single-route demo

The first version compared simulated displacement with position-fix fusion during one 3.5 s outage. Across eight seeds, post-outage RMSE was **0.377 m** for dead reckoning and **0.045 m** for fusion. Run the historical demo's experiment with `python -m projects.localization_lab.localize`. [Historical demo](../../docs/demos/04_Rover_Localization_Demo.mp4)

