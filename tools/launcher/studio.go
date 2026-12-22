package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

type studioProcess struct {
	cmd  *exec.Cmd
	done chan struct{}
	log  logTail
	err  error
}

func (app *launcher) startStudio() error {
	app.mu.Lock()
	running := app.studio != nil
	app.mu.Unlock()
	if running {
		app.report("Remotion Studio is ready.")
		return nil
	}

	node := installed("node", "nodejs", "node.exe")
	if node == "" {
		return fmt.Errorf("install Node.js LTS from the setup link, then try again")
	}
	// A different local project must never be mistaken for this Studio instance.
	probe, err := request(app.ctx, studioURL)
	if err == nil {
		probe.Body.Close()
		return fmt.Errorf("port 3010 is in use. Close the other editor and try again")
	}

	dir := filepath.Join(app.root, "projects", "portfolio_demo")
	if err := app.installStudio(dir, node); err != nil {
		return err
	}
	script, err := assets.ReadFile("studio.cjs")
	if err != nil {
		return err
	}
	app.report("Starting Remotion Studio and loading the Robot Black Box composition…")
	studio := &studioProcess{
		cmd:  command(app.ctx, dir, node, "--eval", string(script)),
		done: make(chan struct{}),
	}
	studio.cmd.Stdout, studio.cmd.Stderr = &studio.log, &studio.log
	if err := studio.cmd.Start(); err != nil {
		return fmt.Errorf("could not start Remotion Studio. %w", err)
	}
	app.mu.Lock()
	app.studio = studio
	app.mu.Unlock()
	go app.reapStudio(studio)

	ctx, cancel := context.WithTimeout(app.ctx, 90*time.Second)
	defer cancel()
	err = waitFor(ctx, func(ctx context.Context) bool {
		select {
		case <-studio.done:
			return true
		default:
			res, err := request(ctx, studioURL)
			if err != nil {
				return false
			}
			res.Body.Close()
			return res.StatusCode == 200
		}
	})
	select {
	case <-studio.done:
		if studio.err != nil {
			return fmt.Errorf("Remotion Studio closed before it was ready. %w", studio.log.detail(studio.err))
		}
		return fmt.Errorf("Remotion Studio closed before it was ready")
	default:
	}
	if err != nil {
		_ = app.stopStudio()
		return fmt.Errorf("Remotion Studio did not become ready. %w", studio.log.detail(err))
	}
	app.mu.Lock()
	defer app.mu.Unlock()
	if app.studio != studio {
		return fmt.Errorf("Remotion Studio closed before it was ready")
	}
	app.status.StudioRunning = true
	app.status.Message = "Remotion Studio is ready. Choose Open Studio to preview or render the composition."
	return nil
}

func (app *launcher) installStudio(dir, node string) error {
	lock, err := os.ReadFile(filepath.Join(dir, "package-lock.json"))
	if err != nil {
		return err
	}
	marker := filepath.Join(dir, "node_modules", ".rbb-launcher-lock")
	version, err := command(app.ctx, dir, node, "--version").Output()
	if err != nil {
		return fmt.Errorf("Node.js could not start. %w", err)
	}
	fingerprint := fmt.Sprintf("%x\n%s", sha256.Sum256(lock), version)
	current, _ := os.ReadFile(marker)
	_, cliErr := os.Stat(filepath.Join(dir, "node_modules", "@remotion", "cli", "remotion-cli.js"))
	if string(current) == fingerprint && cliErr == nil {
		return nil
	}
	app.report("Installing the locked video-editor dependencies. This can take a few minutes on the first run…")
	ctx, cancel := context.WithTimeout(app.ctx, 8*time.Minute)
	defer cancel()
	args := []string{"ci", "--no-audit", "--no-fund"}
	file := "npm"
	if runtime.GOOS == "windows" {
		file = node
		npm := filepath.Join(filepath.Dir(node), "node_modules", "npm", "bin", "npm-cli.js")
		if _, err := os.Stat(npm); err != nil {
			return fmt.Errorf("Node.js is missing npm. Install Node.js LTS with npm using the setup link")
		}
		args = append([]string{npm}, args...)
	}
	if err := runCommand(command(ctx, dir, file, args...)); err != nil {
		return fmt.Errorf("could not install the video editor. %w", err)
	}
	return os.WriteFile(marker, []byte(fingerprint), 0600)
}

func (app *launcher) reapStudio(studio *studioProcess) {
	studio.err = studio.cmd.Wait()
	app.mu.Lock()
	if app.studio == studio {
		app.studio = nil
		if app.status.StudioRunning && !app.status.Busy {
			app.status.Message = "Remotion Studio closed."
		}
		app.status.StudioRunning = false
	}
	app.mu.Unlock()
	close(studio.done)
}

func (app *launcher) stopStudio() error {
	app.mu.Lock()
	studio := app.studio
	app.mu.Unlock()
	if studio != nil {
		if err := studio.cmd.Process.Kill(); err != nil && !errors.Is(err, os.ErrProcessDone) {
			return fmt.Errorf("could not close Remotion Studio. %w", err)
		}
		select {
		case <-studio.done:
		case <-time.After(6 * time.Second):
			return fmt.Errorf("Remotion Studio is still closing")
		}
	}
	app.report("Remotion Studio closed.")
	return nil
}
