package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
)

func installed(name string, windowsPath ...string) string {
	if path, err := exec.LookPath(name); err == nil {
		return path
	}
	if dir := os.Getenv("ProgramFiles"); dir != "" {
		path := filepath.Join(append([]string{dir}, windowsPath...)...)
		if stat, err := os.Stat(path); err == nil && !stat.IsDir() {
			return path
		}
	}
	return ""
}

func command(ctx context.Context, dir, file string, args ...string) *exec.Cmd {
	cmd := exec.CommandContext(ctx, file, args...)
	cmd.Dir = dir
	hideWindow(cmd)
	return cmd
}

type logTail struct {
	mu   sync.Mutex
	text string
}

func (l *logTail) Write(p []byte) (int, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	const limit = 4000
	l.text += string(p)
	if len(l.text) > limit {
		l.text = l.text[len(l.text)-limit:]
	}
	return len(p), nil
}

func (l *logTail) detail(err error) error {
	l.mu.Lock()
	defer l.mu.Unlock()
	if detail := strings.TrimSpace(l.text); detail != "" {
		return fmt.Errorf("%w\n%s", err, detail)
	}
	return err
}

func runCommand(cmd *exec.Cmd) error {
	log := &logTail{}
	cmd.Stdout, cmd.Stderr = log, log
	if err := cmd.Run(); err != nil {
		return log.detail(err)
	}
	return nil
}
