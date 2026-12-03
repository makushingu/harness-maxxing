package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

func updateServer(t *testing.T, body []byte, sum, ver string) (*httptest.Server, *string) {
	t.Helper()
	var path string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		path = r.URL.Path
		if r.Header.Get("Authorization") != "Bearer tok" {
			w.WriteHeader(401)
			w.Write([]byte(`{"detail":{"error":"unpaired","message":"This device is not paired"}}`))
			return
		}
		w.Header().Set("X-Link-Version", ver)
		w.Header().Set("X-Link-SHA256", sum)
		w.Write(body)
	}))
	t.Cleanup(srv.Close)
	return srv, &path
}

func TestFetchUpdateInstallsAVerifiedApp(t *testing.T) {
	dst := filepath.Join(t.TempDir(), "bin", "harness-link")
	t.Setenv("HARNESS_LINK_INSTALL_PATH", dst)
	body := []byte("new app")
	h := sha256.Sum256(body)
	srv, path := updateServer(t, body, hex.EncodeToString(h[:]), "9.9.9")
	res, err := fetchUpdate(context.Background(), &Config{Server: srv.URL, Token: "tok"})
	if err != nil {
		t.Fatal(err)
	}
	if *path != "/api/devices/update/"+runtime.GOOS+"-"+runtime.GOARCH || res.Version != "9.9.9" || res.Path != dst {
		t.Fatalf("path %q, result %+v", *path, res)
	}
	if b, _ := os.ReadFile(dst); string(b) != "new app" {
		t.Fatalf("installed %q", b)
	}
}

func TestFetchUpdateRefusesABadChecksumAndKeepsTheOldApp(t *testing.T) {
	dst := filepath.Join(t.TempDir(), "harness-link")
	t.Setenv("HARNESS_LINK_INSTALL_PATH", dst)
	os.WriteFile(dst, []byte("old app"), 0o755)
	srv, _ := updateServer(t, []byte("tampered"), hex.EncodeToString(make([]byte, 32)), "9.9.9")
	if _, err := fetchUpdate(context.Background(), &Config{Server: srv.URL, Token: "tok"}); err == nil {
		t.Fatal("a wrong checksum was installed")
	}
	if b, _ := os.ReadFile(dst); string(b) != "old app" {
		t.Fatalf("old app replaced: %q", b)
	}
	if left, _ := filepath.Glob(filepath.Join(filepath.Dir(dst), ".update-*")); len(left) != 0 {
		t.Fatalf("temporary files left: %v", left)
	}
}

func TestFetchUpdateSaysUpToDateAndTheServerError(t *testing.T) {
	t.Setenv("HARNESS_LINK_INSTALL_PATH", filepath.Join(t.TempDir(), "harness-link"))
	h := sha256.Sum256([]byte("x"))
	srv, _ := updateServer(t, []byte("x"), hex.EncodeToString(h[:]), version)
	if _, err := fetchUpdate(context.Background(), &Config{Server: srv.URL, Token: "tok"}); !errors.Is(err, errUpToDate) {
		t.Fatalf("same version: %v", err)
	}
	_, err := fetchUpdate(context.Background(), &Config{Server: srv.URL, Token: "other"})
	if err == nil || err.Error() != "This device is not paired" {
		t.Fatalf("refused: %v", err)
	}
}
