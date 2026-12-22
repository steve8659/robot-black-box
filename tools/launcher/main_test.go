package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestActionRequiresLocalOriginAndToken(t *testing.T) {
	app := &launcher{ctx: context.Background(), status: status{Token: "test-token"}}
	handler := app.handler()
	cases := []struct {
		name, host, origin, token string
		want                      int
	}{
		{"foreign host", "untrusted.example", origin, "test-token", http.StatusForbidden},
		{"foreign origin", address, "http://untrusted.example", "test-token", http.StatusForbidden},
		{"no token", address, origin, "", http.StatusForbidden},
		{"unknown action", address, origin, "test-token", http.StatusNotFound},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			req := httptest.NewRequest("POST", "http://"+tc.host+"/action/unknown", nil)
			req.Header.Set("Origin", tc.origin)
			req.Header.Set("X-Launcher-Token", tc.token)
			res := httptest.NewRecorder()
			handler.ServeHTTP(res, req)
			if res.Code != tc.want {
				t.Fatalf("status = %d, want %d", res.Code, tc.want)
			}
		})
	}
}

func TestOfflineReplayWithRunSelection(t *testing.T) {
	app := &launcher{root: "../.."}
	req := httptest.NewRequest("GET", origin+"/replay?run=run-002", nil)
	res := httptest.NewRecorder()
	app.handler().ServeHTTP(res, req)
	if res.Code != http.StatusOK || !strings.Contains(res.Body.String(), "run-002") {
		t.Fatal("the saved incident replay must work without Docker or Node")
	}
}
