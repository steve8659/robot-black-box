//go:build !windows

package main

import (
	"fmt"
	"os"
	"os/exec"
	"runtime"
)

const dockerSocket = "unix:///var/run/docker.sock"

func hideWindow(*exec.Cmd) {}

func openBrowser(address string) error {
	program := "xdg-open"
	if runtime.GOOS == "darwin" {
		program = "open"
	}
	cmd := exec.Command(program, address)
	if err := cmd.Start(); err != nil {
		return err
	}
	go func() { _ = cmd.Wait() }()
	return nil
}

func showError(message string) {
	fmt.Fprintln(os.Stderr, message)
}
