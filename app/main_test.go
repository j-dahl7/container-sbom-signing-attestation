package main

import (
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestHealthRoutes(t *testing.T) {
	server := appServer("8080")
	if server.ReadHeaderTimeout <= 0 || server.ReadTimeout <= 0 ||
		server.WriteTimeout <= 0 || server.IdleTimeout <= 0 {
		t.Fatal("all HTTP timeouts must be bounded")
	}
	for _, tc := range []struct {
		method string
		path   string
		code   int
	}{
		{"GET", "/", 200}, {"GET", "/health", 200}, {"HEAD", "/health", 200},
		{"GET", "/missing", 404}, {"GET", "/health/extra", 404}, {"POST", "/health", 405},
	} {
		recorder := httptest.NewRecorder()
		server.Handler.ServeHTTP(recorder, httptest.NewRequest(tc.method, tc.path, nil))
		if recorder.Code != tc.code {
			t.Errorf("%s %s: got %d, want %d", tc.method, tc.path, recorder.Code, tc.code)
		}
	}
}

func TestHealthHandler(t *testing.T) {
	request := httptest.NewRequest(http.MethodGet, "/health", nil)
	recorder := httptest.NewRecorder()

	healthHandler(recorder, request)

	if recorder.Code != http.StatusOK {
		t.Fatalf("expected status 200, got %d", recorder.Code)
	}
	if got := recorder.Header().Get("Content-Type"); got != "application/json" {
		t.Fatalf("expected JSON response, got %q", got)
	}
}
