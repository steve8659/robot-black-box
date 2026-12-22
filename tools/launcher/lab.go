package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

func (app *launcher) docker() (string, error) {
	path := installed("docker", "Docker", "Docker", "resources", "bin", "docker.exe")
	if path == "" {
		return "", fmt.Errorf("install Docker Desktop from the setup link, open it once, then try again")
	}
	return path, nil
}

func (app *launcher) dockerCommand(ctx context.Context, docker string, args ...string) *exec.Cmd {
	cmd := command(ctx, app.root, docker, append([]string{"--host", dockerSocket}, args...)...)
	cmd.Env = append(cmd.Environ(),
		"DOCKER_CONTEXT=", "DOCKER_HOST=", "DOCKER_TLS=", "DOCKER_TLS_VERIFY=",
		"COMPOSE_DISABLE_ENV_FILE=1", "COMPOSE_PROFILES=",
		"APP_BIND=127.0.0.1", "APP_PORT=8010", "PROMETHEUS_PORT=9191",
		"APP_WORKERS=1", "APP_DB_POOL_SIZE=4", "ENABLE_INGEST=true",
		"POSTGRES_PASSWORD=black_box_local",
		"RBB_MODEL_ENDPOINT=", "RBB_MODEL_NAME=", "RBB_MODEL_TIMEOUT=30",
		"RBB_MODEL_INPUT_USD_PER_MILLION=", "RBB_MODEL_OUTPUT_USD_PER_MILLION=",
		"RBB_WORKER_IMAGE=robot-black-box-worker:launcher",
	)
	return cmd
}

func (app *launcher) compose(ctx context.Context, docker string, args ...string) *exec.Cmd {
	base := []string{"compose", "--project-name", "rbb-desktop", "--project-directory", app.root,
		"-f", "compose.yml", "-f", "compose.platform.yml"}
	return app.dockerCommand(ctx, docker, append(base, args...)...)
}

func (app *launcher) startLab() error {
	docker, err := app.docker()
	if err != nil {
		return err
	}
	var kind, probeError string
	engine := func(ctx context.Context) bool {
		probe, cancel := context.WithTimeout(ctx, 12*time.Second)
		defer cancel()
		out, err := app.dockerCommand(probe, docker, "version", "--format", "{{.Server.Os}}").CombinedOutput()
		if err != nil {
			probeError = strings.TrimSpace(string(out))
			if probeError == "" {
				probeError = err.Error()
			}
			return false
		}
		kind = strings.TrimSpace(string(out))
		return kind != ""
	}
	if !engine(app.ctx) {
		if runtime.GOOS == "windows" {
			app.report("Opening Docker Desktop and waiting for its Linux engine…")
			start, cancel := context.WithTimeout(app.ctx, 30*time.Second)
			err := runCommand(command(start, app.root, docker, "desktop", "start", "--detach"))
			cancel()
			if err != nil {
				return fmt.Errorf("open Docker Desktop and wait for its engine, then try again. %w", err)
			}
		}
		app.report("Waiting for the Docker engine…")
		ready, cancel := context.WithTimeout(app.ctx, 100*time.Second)
		defer cancel()
		if err := waitFor(ready, engine); err != nil {
			return fmt.Errorf("the launcher could not reach Docker. %s", probeError)
		}
	}
	if kind != "linux" {
		return fmt.Errorf("switch Docker Desktop to Linux containers, then try again")
	}

	app.report("Starting PostgreSQL, the API, and two simulation workers. The first build can take several minutes…")
	build, cancel := context.WithTimeout(app.ctx, 15*time.Minute)
	defer cancel()
	if err := runCommand(app.compose(build, docker, "up", "--build", "--wait", "--wait-timeout", "180", "--scale", "worker=2")); err != nil {
		return fmt.Errorf("the simulation lab could not start. %w", err)
	}
	ready, cancel := context.WithTimeout(app.ctx, 15*time.Second)
	defer cancel()
	if err := waitFor(ready, labHealthy); err != nil {
		return fmt.Errorf("the containers started but telemetry health checks did not pass")
	}
	app.mu.Lock()
	defer app.mu.Unlock()
	app.status.LabRunning = true
	app.status.Message = "Lab ready. Choose Run IMU dropout to queue a fresh simulation."
	return nil
}

func labHealthy(ctx context.Context) bool {
	var health struct{ Status string }
	return readJSON(ctx, labURL+"/api/health", &health) && health.Status == "ok"
}

func (app *launcher) stopLab() error {
	docker, err := app.docker()
	if err != nil {
		return err
	}
	app.report("Stopping the lab and keeping its saved recordings…")
	ctx, cancel := context.WithTimeout(app.ctx, 90*time.Second)
	defer cancel()
	if err := runCommand(app.compose(ctx, docker, "stop")); err != nil {
		return fmt.Errorf("the simulation lab could not stop. %w", err)
	}
	app.mu.Lock()
	defer app.mu.Unlock()
	app.status.LabRunning = false
	app.status.Message = "Lab stopped. Its recordings are saved."
	return nil
}

func (app *launcher) runIncident() error {
	docker, err := app.docker()
	if err != nil {
		return err
	}
	app.mu.Lock()
	running := app.status.LabRunning
	app.mu.Unlock()
	if !running || !labHealthy(app.ctx) {
		return fmt.Errorf("start the lab before running the IMU dropout")
	}
	if app.pending == "" {
		id, err := randomID()
		if err != nil {
			return err
		}
		app.pending = "desktop-" + id
	}
	id := app.pending
	ctx, cancel := context.WithTimeout(app.ctx, 150*time.Second)
	defer cancel()
	queue := []string{"exec", "-T", "--index", "1", "worker", "python", "-m", "projects.simulation_queue.postgres_queue"}
	if err := runCommand(app.compose(ctx, docker, append(queue, "submit", id, "--seed", "42", "--drop-imu")...)); err != nil {
		return fmt.Errorf("could not submit the simulation. %w", err)
	}
	app.report("Simulation queued. Waiting for the recording and its cited summary…")
	path := labURL + "/api/runs/" + id
	if err := waitFor(ctx, func(ctx context.Context) bool {
		var recording struct {
			RunID string `json:"run_id"`
		}
		var summary struct{ Source string }
		return readJSON(ctx, path, &recording) && recording.RunID == id &&
			readJSON(ctx, path+"/summary", &summary) && summary.Source != ""
	}); err != nil {
		check, cancel := context.WithTimeout(app.ctx, 8*time.Second)
		defer cancel()
		out, _ := app.compose(check, docker, append(queue, "status", id)...).Output()
		var state struct {
			State         string
			DeliveryState string `json:"delivery_state"`
		}
		if json.Unmarshal(out, &state) == nil && (state.State == "failed" || state.DeliveryState == "dead") {
			app.pending = ""
			return fmt.Errorf("simulation %s failed before replay. Run IMU dropout to submit a fresh job", id)
		}
		return fmt.Errorf("simulation %s is still waiting for its recording or summary. Run IMU dropout again to check the same job", id)
	}
	app.pending = ""
	app.mu.Lock()
	defer app.mu.Unlock()
	app.status.ReplayURL = replayURL(id)
	app.status.Message = "Replay ready. Open Live replay to inspect the missing IMU readings and their citations."
	return nil
}
