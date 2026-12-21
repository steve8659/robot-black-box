# Rover Localization Under Sensor Loss

A simulated rover loses its position updates while its wheels slip. The experiment measures how well two methods track its position before, during, and after that outage.

## Skills demonstrated

| Skill | Evidence |
| --- | --- |
| State estimation | The filter predicts from odometry and corrects its 2D position with an intermittent external fix. |
| Sensor modeling | A seeded sensor simulator models noisy world-frame odometry, displacement scale error, and lost fixes. |
| Experiment design | Ground truth stays separate from the estimators. Planar RMSE is pooled across eight runs and shown before, during, and after the outage. |
| Estimator validation | Tests cover deterministic sensor generation, the outage boundary, covariance propagation, and recovery on real MuJoCo-generated poses. |

## Run the demo

From the repository root with Python 3.12 or later:

```sh
python -m pip install '.[simulation,test]'
python -m projects.localization_lab.localize
python -m pytest projects/localization_lab/test_localize.py
```

Use `--seeds 42 43` to choose runs or `--json` to save machine-readable results. Running the rover simulation on CPU requires no graphics window.

## Measured results

The position sensor stops reporting from **4.0 to 7.5 seconds**. Both estimators receive the same noisy wheel measurements.

Seeds 42–49, 120 simulator poses per run. Each RMSE is computed from planar position error in meters.

| Window | Poses | Odometry-only RMSE | Fused RMSE |
| --- | ---: | ---: | ---: |
| Whole recording | 960 | 0.264 m | 0.115 m |
| Before the outage | 320 | 0.037 m | 0.029 m |
| During the outage | 280 | 0.235 m | 0.204 m |
| After the outage | 360 | 0.377 m | 0.045 m |

The filter's modeled standard deviation per axis grows from **0.040 m** to **0.092 m** during the outage, then drops to **0.037 m** after the first return fix. Both estimates drift during the outage. The biggest difference comes after fixes resume, when the fused estimate can correct accumulated drift.

![In seed 42, position error rises during the outage and the fused estimate corrects toward the rover's true position after the sensor resumes.](localization-results.png)

### Design choices

- Both estimators start at the known origin. The observation simulator derives an idealized displacement from adjacent MuJoCo poses, adds 6 mm of Gaussian noise per axis, and applies a 2% scale error during ordinary travel or 20% during the slip window. It adds 4 cm of Gaussian noise to world-frame position fixes scheduled at 2 Hz.
- The Kalman model uses a position state with independent axes, a constant per-step process variance, and an isotropic measurement variance. During the outage it uses the same prediction as the baseline. Its covariance models assumed random error. The unmodeled slip bias makes that covariance an indicator of relative confidence.
- The experiment reuses one route with different initial yaw and sensor noise. It evaluates simulated position recovery under controlled assumptions. Hardware testing would require calibrated encoders or visual odometry, variable routes, and measured position references.
