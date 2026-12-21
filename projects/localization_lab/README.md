# Rover Localization Under Sensor Loss

A matched MuJoCo experiment tests how well a filter can learn odometry scale while position fixes are available and use that calibration through a blackout.

With persistent bias and a **3.5 s outage**, outage drift fell from **0.215 m** with a position-only Kalman filter to **0.064 m** with a bias-state filter. A separate history-calibrated filter reached **0.067 m** on the same inputs. [Raw results](bias-study-results.json)

![Outage drift rises with outage duration. The bias-state and history-calibrated filters reduce drift with persistent bias. An unobserved gain change increases drift for every filter.](bias-study.png)

<details>
<summary>10-second clip of the original single-route experiment</summary>

![The original experiment shows position recovery after fixes resume.](../../docs/demos/04_Rover_Localization.gif)

</details>

## Quickstart

From a checkout with Python 3.12 or later, install the pinned analysis packages and simulate all conditions. The study runs headlessly on CPU.

```sh
python -m pip install '.[simulation,test]' -r projects/localization_lab/requirements.txt
python -m projects.localization_lab.bias_study --output /tmp/localization-bias.json --plot /tmp/localization-bias.png
python -m pytest -q projects/localization_lab
```

For a quick execution check, add `--trials 2` and omit `--plot`. The default uses seeds 2000–2047 for each route and condition.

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

## Design decisions

- The position-only filter estimates $(x,y)$. The history-calibrated filter also uses a causal least-squares fit of one odometry scale from cumulative displacement and fixes received so far. It uses that point estimate without propagating its uncertainty.
- The bias-state filter estimates $(x,y,c)$, with motion increment $(1+c)$ times the observed displacement. Position fixes jointly update position and the scale correction through their cross-covariance. The scale is modeled as constant, so it can be learned before the blackout. That correction is held during the blackout, while its uncertainty contributes to position variance.
- The observation simulator computes idealized displacement from successive MuJoCo poses, applies a seeded scale, and adds 6 mm of Gaussian odometry noise per axis. Position fixes have 4 cm of Gaussian noise per axis. The filters start from the same origin and use the same sensor noise assumptions.

## Limitations

The filters consume idealized world-frame odometry and estimate one shared scale across both axes. The model has no heading, lateral slip, or traction-change state. A gain change during a blackout has no independent position measurement to reveal it. The pointwise chi-square bounds are a reference under the assumed noise model. Ground-truth scoring and covariance checks are controlled simulations using one rover asset.

## What I'd do next

Test whether a separately measured motion cue can detect a gain change during the outage. Compare calibration and covariance coverage on held-out physical rover recordings with an independent position reference.

## Historical single-route demo

The first version compared wheel odometry with position-fix fusion during one 3.5 s outage. Across eight seeds, post-outage RMSE was **0.377 m** for wheel odometry and **0.045 m** for fusion. The demo illustrates recovery after fixes resume. Run it with `python -m projects.localization_lab.localize`. [Historical demo](../../docs/demos/04_Rover_Localization_Demo.mp4)

