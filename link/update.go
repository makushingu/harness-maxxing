package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"time"
)

// Updates: the paired server hands out the app for this system (GET /api/devices/update/<os>-<arch> with this
// device's token, no pairing code, no trailer). It is checked against its SHA-256, then replaces the installed copy
// (installPath); the running app starts the new one in the same terminal. Nothing updates without the person: the
// server only offers it ("update" frame), the person types `update` in the window or runs `harness-link update`.

const maxAppSize = 256 << 20

var errUpToDate = errors.New("already up to date")

// relaunchPath is set once an update is installed by the running app: main starts it in place of this process.
var relaunchPath atomic.Value

type updateResult struct{ Version, Path string }

// fetchUpdate downloads the app from the paired server and installs it at installPath.
func fetchUpdate(ctx context.Context, cfg *Config) (updateResult, error) {
	dst, err := installPath()
	if err != nil {
		return updateResult{}, err
	}
	url := cfg.Server + "/api/devices/update/" + runtime.GOOS + "-" + runtime.GOARCH
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return updateResult{}, err
	}
	req.Header.Set("Authorization", "Bearer "+cfg.Token)
	resp, err := serverClient(10 * time.Minute).Do(req)
	if err != nil {
		return updateResult{}, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return updateResult{}, serverError(resp)
	}
	ver := strings.TrimSpace(resp.Header.Get("X-Link-Version"))
	want := strings.ToLower(strings.TrimSpace(resp.Header.Get("X-Link-SHA256")))
	if len(want) != 64 {
		return updateResult{}, errors.New("the server sent no checksum")
	}
	if ver != "" && ver == version {
		return updateResult{Version: ver, Path: dst}, errUpToDate
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return updateResult{}, err
	}
	tmp, err := os.CreateTemp(filepath.Dir(dst), ".update-*")
	if err != nil {
		return updateResult{}, err
	}
	name := tmp.Name()
	defer os.Remove(name) // gone once renamed
	h := sha256.New()
	n, err := io.Copy(io.MultiWriter(tmp, h), io.LimitReader(resp.Body, maxAppSize+1))
	if cerr := tmp.Close(); err == nil {
		err = cerr
	}
	switch {
	case err != nil:
		return updateResult{}, fmt.Errorf("download: %w", err)
	case n > maxAppSize:
		return updateResult{}, errors.New("the download is too large")
	case resp.ContentLength >= 0 && n != resp.ContentLength:
		return updateResult{}, errors.New("the download was cut")
	case hex.EncodeToString(h.Sum(nil)) != want:
		return updateResult{}, errors.New("the download does not match its checksum")
	}
	if err := os.Chmod(name, 0o755); err != nil {
		return updateResult{}, err
	}
	if err := replaceExe(name, dst); err != nil {
		return updateResult{}, err
	}
	return updateResult{Version: ver, Path: dst}, nil
}

// serverError turns an error answer ({"detail": {"error", "message"}}) into a short error.
func serverError(resp *http.Response) error {
	var body struct {
		Detail struct {
			Message string `json:"message"`
		} `json:"detail"`
	}
	b, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
	if json.Unmarshal(b, &body) == nil && body.Detail.Message != "" {
		return errors.New(clean(body.Detail.Message))
	}
	return fmt.Errorf("HTTP %d", resp.StatusCode)
}

// replaceExe puts the file src in place of dst. A running .exe cannot be overwritten on Windows but can be
// renamed: the old one moves aside (removed at the next update).
func replaceExe(src, dst string) error {
	if runtime.GOOS == "windows" {
		old := dst + ".old"
		_ = os.Remove(old)
		if err := os.Rename(dst, old); err != nil && !errors.Is(err, os.ErrNotExist) {
			return err
		}
		if err := os.Rename(src, dst); err != nil {
			_ = os.Rename(old, dst)
			return err
		}
		return nil
	}
	return os.Rename(src, dst)
}

// selfUpdate runs in the app when the person types `update`: download, install, then stop so main starts the new
// version in this terminal.
func (a *agent) selfUpdate(ctx context.Context) {
	a.say(lInfo, "Downloading the latest Harness Link from "+hostOf(a.cfg.Server)+"...")
	res, err := fetchUpdate(ctx, a.cfg)
	switch {
	case errors.Is(err, errUpToDate):
		a.say(lOK, "Harness Link is up to date ("+version+")")
		return
	case err != nil:
		a.say(lErr, "Update failed: "+shortErr(err))
		return
	}
	a.say(lOK, "Harness Link "+clean(res.Version)+" installed: restarting...")
	relaunchPath.Store(res.Path)
	if a.stop != nil {
		a.stop()
	}
}

// cliUpdate is `harness-link update` (the app not running in this window).
func cliUpdate(dir string) int {
	cfg, err := loadConfig(dir)
	if err != nil || cfg == nil {
		cliOutput("Harness Link is not paired: add this computer in Harness Maxxing (Settings > Devices) first.\n")
		return 2
	}
	cliOutput("Downloading the latest Harness Link from " + hostOf(cfg.Server) + "...\n")
	res, err := fetchUpdate(context.Background(), cfg)
	switch {
	case errors.Is(err, errUpToDate):
		cliOutput("Harness Link is up to date (" + version + ").\n")
		return 0
	case err != nil:
		cliOutput("Update failed: " + shortErr(err) + "\n")
		return 1
	}
	msg := "Harness Link " + clean(res.Version) + " installed (" + res.Path + ").\n"
	if unlock, err := lockInstance(filepath.Join(dir, lockName)); err != nil {
		msg += "Harness Link is running in another window: stop it (Ctrl+C) and type harness-link to start the new version.\n"
	} else {
		unlock()
		msg += "Type harness-link to start it.\n"
	}
	cliOutput(msg)
	return 0
}
