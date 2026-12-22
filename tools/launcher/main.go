package main

import (
	"context"
	"crypto/rand"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"time"
)

//go:embed index.html app.css app.js studio.cjs
var assets embed.FS

const (
	address   = "127.0.0.1:8765"
	origin    = "http://" + address
	labURL    = "http://127.0.0.1:8010"
	studioURL = "http://127.0.0.1:3010"
)

type status struct {
	Busy, Failed, LabRunning, StudioRunning, Closing bool
	Message, ReplayURL, Token                        string
}

type launcher struct {
	root   string
	ctx    context.Context
	cancel context.CancelFunc

	mu      sync.Mutex
	status  status
	studio  *studioProcess
	pending string
}

func main() {
	if err := run(); err != nil {
		showError(err.Error())
		os.Exit(1)
	}
}

func run() error {
	executable, err := os.Executable()
	if err != nil {
		return err
	}
	root := flag.String("root", filepath.Dir(executable), "Robot Black Box folder")
	headless := flag.Bool("headless", false, "Run without opening a browser")
	flag.Parse()

	dir, err := filepath.Abs(*root)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()

	listener, err := net.Listen("tcp", address)
	if err != nil {
		// A second double-click should reopen the running launcher's dashboard.
		var existing status
		if !*headless && readJSON(ctx, origin+"/status", &existing) && existing.Token != "" {
			return openBrowser(origin)
		}
		return fmt.Errorf("port 8765 is already in use. Close the other program and open Robot Black Box again")
	}
	defer listener.Close()

	for _, name := range []string{"Robot_Black_Box_Demo.html", "compose.platform.yml", "projects/portfolio_demo/package-lock.json"} {
		if _, err := os.Stat(filepath.Join(dir, name)); err != nil {
			return fmt.Errorf("extract the whole ZIP, then open Start Robot Black Box from the extracted folder. Missing %s", name)
		}
	}
	token, err := randomID()
	if err != nil {
		return err
	}
	app := &launcher{root: dir, ctx: ctx, cancel: stop, status: status{
		Message: "Ready. Open a saved replay or start a tool.",
		Token:   token,
	}}
	server := &http.Server{
		Handler:           app.handler(),
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       10 * time.Second,
		WriteTimeout:      30 * time.Second,
	}
	go func() {
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancel()
		_ = server.Shutdown(shutdown)
	}()
	if !*headless {
		if err := openBrowser(origin); err != nil {
			return fmt.Errorf("could not open your default browser: %w", err)
		}
	}
	if err := server.Serve(listener); !errors.Is(err, http.ErrServerClosed) {
		return err
	}
	return nil
}

func randomID() (string, error) {
	var b [16]byte
	_, err := rand.Read(b[:])
	return hex.EncodeToString(b[:]), err
}

func (app *launcher) handler() http.Handler {
	mux := http.NewServeMux()
	for route, name := range map[string]string{
		"/{$}": "index.html", "/app.css": "app.css", "/app.js": "app.js",
	} {
		mux.HandleFunc("GET "+route, func(w http.ResponseWriter, r *http.Request) {
			w.Header().Set("Content-Security-Policy", "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
			http.ServeFileFS(w, r, assets, name)
		})
	}
	for route, file := range map[string]string{
		"/replay":     "Robot_Black_Box_Demo.html",
		"/demo.mp4":   "docs/demos/Robot_Black_Box_30_Second_Demo.mp4",
		"/poster.jpg": "docs/demos/Robot_Black_Box_30_Second_Poster.jpg",
	} {
		mux.HandleFunc("GET "+route, func(w http.ResponseWriter, r *http.Request) {
			http.ServeFile(w, r, filepath.Join(app.root, file))
		})
	}
	mux.HandleFunc("GET /status", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.Header().Set("Cache-Control", "no-store")
		app.mu.Lock()
		state := app.status
		app.mu.Unlock()
		_ = json.NewEncoder(w).Encode(state)
	})
	actions := map[string]func() error{
		"start-lab": app.startLab, "stop-lab": app.stopLab, "run-incident": app.runIncident,
		"start-studio": app.startStudio, "stop-studio": app.stopStudio, "quit": app.quit,
	}
	mux.HandleFunc("POST /action/{name}", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Origin") != origin || r.Header.Get("X-Launcher-Token") != app.status.Token {
			http.Error(w, "Open the launcher page to use its controls.", http.StatusForbidden)
			return
		}
		action, ok := actions[r.PathValue("name")]
		if !ok {
			http.NotFound(w, r)
			return
		}
		app.mu.Lock()
		if app.status.Busy || app.status.Closing {
			app.mu.Unlock()
			http.Error(w, "Wait for the current operation to finish.", http.StatusConflict)
			return
		}
		app.status.Busy = true
		app.status.Failed = false
		app.status.Message = "Working…"
		app.mu.Unlock()
		w.WriteHeader(http.StatusAccepted)
		go func() {
			err := action()
			app.mu.Lock()
			defer app.mu.Unlock()
			app.status.Busy = false
			if err != nil {
				app.status.Failed = true
				app.status.Message = err.Error()
			}
		}()
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != address {
			http.Error(w, "Use the launcher address.", http.StatusForbidden)
			return
		}
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Cross-Origin-Resource-Policy", "same-origin")
		mux.ServeHTTP(w, r)
	})
}

func (app *launcher) report(message string) {
	app.mu.Lock()
	defer app.mu.Unlock()
	app.status.Message = message
}

func (app *launcher) quit() error {
	if err := app.stopStudio(); err != nil {
		return err
	}
	app.mu.Lock()
	app.status.Message = "Launcher closed. You can close this tab."
	app.status.Closing = true
	app.mu.Unlock()
	time.AfterFunc(1200*time.Millisecond, app.cancel)
	return nil
}

var localClient = &http.Client{
	Timeout:       2 * time.Second,
	Transport:     &http.Transport{},
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
}

func request(ctx context.Context, endpoint string) (*http.Response, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return nil, err
	}
	return localClient.Do(req)
}

func readJSON(ctx context.Context, endpoint string, dst any) bool {
	res, err := request(ctx, endpoint)
	if err != nil {
		return false
	}
	defer res.Body.Close()
	return res.StatusCode == http.StatusOK && json.NewDecoder(http.MaxBytesReader(nil, res.Body, 1<<20)).Decode(dst) == nil
}

func waitFor(ctx context.Context, check func(context.Context) bool) error {
	for {
		if check(ctx) {
			return nil
		}
		timer := time.NewTimer(time.Second)
		select {
		case <-timer.C:
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		}
	}
}

func replayURL(id string) string {
	return labURL + "/?run=" + url.QueryEscape(id)
}
