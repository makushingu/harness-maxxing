package main

import (
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
)

const (
	trailerMagic  = "HMLINK01"
	maxTrailerLen = 64 << 10
	configName    = "config.json"
	logName       = "harness-link.log"
	lockName      = "harness-link.lock"
	runningName   = "harness-link.server" // the server of the running app (functions.go: allow / deny act on it)
	serversName   = "servers.json" // every Harness Maxxing this computer is paired with; config.json = the one in use
)

// Trailer is the pairing data the server appends to the generic binary.
// Layout at the very end of the file: <json utf-8><uint32 big-endian len(json)>HMLINK01, JSON {"server", "code"}.
type Trailer struct {
	Server string `json:"server"`
	Code   string `json:"code"`
}

// Config is what the agent keeps after pairing (config.json, 0600).
type Config struct {
	Server     string `json:"server"`
	DeviceID   string `json:"device_id"`
	Token      string `json:"token"`
	PairedCode string `json:"paired_code,omitempty"`
}

// configDir returns the per-user directory of the app (HARNESS_LINK_CONFIG_DIR overrides it).
func configDir() (string, error) {
	if d := os.Getenv("HARNESS_LINK_CONFIG_DIR"); d != "" {
		return filepath.Abs(d)
	}
	base, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	if runtime.GOOS != "windows" && runtime.GOOS != "darwin" {
		return filepath.Join(base, "harness-link"), nil
	}
	return filepath.Join(base, "HarnessLink"), nil
}

func ensureDir(dir string) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if runtime.GOOS != "windows" {
		return os.Chmod(dir, 0o700)
	}
	return nil
}

// validateServer accepts https URLs, and plain http only for 127.0.0.1 / localhost.
// It returns the URL without a trailing slash.
func validateServer(s string) (string, error) {
	u, err := url.Parse(strings.TrimSpace(s))
	if err != nil {
		return "", fmt.Errorf("bad server URL: %w", err)
	}
	if u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || u.Opaque != "" {
		return "", errors.New("bad server URL")
	}
	switch u.Scheme {
	case "https":
	case "http":
		h := u.Hostname()
		if h != "127.0.0.1" && h != "localhost" {
			return "", errors.New("server URL must use https")
		}
	default:
		return "", errors.New("server URL must use https")
	}
	return strings.TrimRight(u.Scheme+"://"+u.Host+u.EscapedPath(), "/"), nil
}

// parseTrailer reads the pairing trailer at the end of data (the tail of the executable).
// It returns (nil, nil) when there is no trailer.
func parseTrailer(data []byte) (*Trailer, error) {
	if len(data) < len(trailerMagic)+4 || !bytes.HasSuffix(data, []byte(trailerMagic)) {
		return nil, nil
	}
	end := len(data) - len(trailerMagic)
	n := binary.BigEndian.Uint32(data[end-4 : end])
	if n == 0 || n > maxTrailerLen || int(n) > end-4 {
		return nil, errors.New("corrupt trailer length")
	}
	raw := data[end-4-int(n) : end-4]
	var t Trailer
	if err := json.Unmarshal(raw, &t); err != nil {
		return nil, fmt.Errorf("corrupt trailer: %w", err)
	}
	srv, err := validateServer(t.Server)
	if err != nil {
		return nil, err
	}
	t.Server = srv
	if t.Code == "" || len(t.Code) > 128 {
		return nil, errors.New("trailer has no pairing code")
	}
	return &t, nil
}

// readTrailer reads the trailer of the given executable.
func readTrailer(path string) (*Trailer, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil {
		return nil, err
	}
	// the largest possible trailer is read at once; parseTrailer finds and checks it
	n := min(st.Size(), int64(maxTrailerLen+len(trailerMagic)+4))
	buf := make([]byte, n)
	if _, err := f.ReadAt(buf, st.Size()-n); err != nil && !errors.Is(err, io.EOF) {
		return nil, err
	}
	return parseTrailer(buf)
}

func loadConfig(dir string) (*Config, error) {
	p := filepath.Join(dir, configName)
	b, err := os.ReadFile(p)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	if runtime.GOOS != "windows" {
		if st, err := os.Stat(p); err == nil && st.Mode().Perm()&0o077 != 0 {
			_ = os.Chmod(p, 0o600)
		}
	}
	var c Config
	if err := json.Unmarshal(b, &c); err != nil {
		return nil, fmt.Errorf("corrupt %s: %w", configName, err)
	}
	srv, err := validateServer(c.Server)
	if err != nil {
		return nil, err
	}
	c.Server = srv
	if c.Token == "" {
		return nil, errors.New("config has no token")
	}
	return &c, nil
}

// saveConfig writes config.json atomically with mode 0600.
func saveConfig(dir string, c *Config) error {
	if err := ensureDir(dir); err != nil {
		return err
	}
	b, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(dir, configName), b, 0o600)
}

func deleteConfig(dir string) error {
	return removeFile(filepath.Join(dir, configName))
}

// ---- several Harness Maxxing servers ----
// servers.json keeps every pairing (one per server); config.json stays the pairing in use, so older versions,
// `update` and the functions still read one file. A computer paired before this list existed has only config.json.

func loadPairings(dir string) []*Config {
	var out []*Config
	seen := map[string]bool{}
	add := func(c *Config) {
		if c == nil || c.Token == "" || seen[c.Server] {
			return
		}
		seen[c.Server] = true
		out = append(out, c)
	}
	active, _ := loadConfig(dir)
	add(active) // the one in use first: the default choice
	if b, err := os.ReadFile(filepath.Join(dir, serversName)); err == nil {
		var list []*Config
		if json.Unmarshal(b, &list) == nil {
			for _, c := range list {
				if c == nil {
					continue
				}
				if srv, err := validateServer(c.Server); err == nil {
					c.Server = srv
					add(c)
				}
			}
		}
	}
	return out
}

func savePairings(dir string, list []*Config) error {
	if err := ensureDir(dir); err != nil {
		return err
	}
	if list == nil {
		list = []*Config{}
	}
	b, err := json.MarshalIndent(list, "", "  ")
	if err != nil {
		return err
	}
	return writeFileAtomic(filepath.Join(dir, serversName), b, 0o600)
}

// pairingsUnreadable says why servers.json cannot be read (nil: missing or fine). It is then never rewritten: the
// list written would lose every pairing it holds.
func pairingsUnreadable(dir string) error {
	b, err := os.ReadFile(filepath.Join(dir, serversName))
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err == nil {
		var list []*Config
		err = json.Unmarshal(b, &list)
	}
	if err != nil {
		return fmt.Errorf("%s cannot be read, left as it is: %w", serversName, err)
	}
	return nil
}

// usePairing saves c in the list (replacing the pairing of the same server) and makes it the one in use.
func usePairing(dir string, c *Config) error {
	if err := pairingsUnreadable(dir); err != nil {
		return err
	}
	list := []*Config{c}
	for _, p := range loadPairings(dir) {
		if p.Server != c.Server {
			list = append(list, p)
		}
	}
	if err := savePairings(dir, list); err != nil {
		return err
	}
	return saveConfig(dir, c)
}

// forgetPairing removes the pairing of server; when it was the one in use, the next saved one takes its place.
// It returns the pairings left.
func forgetPairing(dir, server string) ([]*Config, error) {
	if err := pairingsUnreadable(dir); err != nil {
		return nil, err
	}
	var left []*Config
	for _, p := range loadPairings(dir) {
		if p.Server != server {
			left = append(left, p)
		}
	}
	if err := savePairings(dir, left); err != nil {
		return left, err
	}
	if cur, _ := loadConfig(dir); cur == nil || cur.Server == server {
		if len(left) == 0 {
			return left, deleteConfig(dir)
		}
		return left, saveConfig(dir, left[0])
	}
	return left, nil
}

func deletePairings(dir string) error {
	err := deleteConfig(dir)
	if e := removeFile(filepath.Join(dir, serversName)); err == nil {
		err = e
	}
	return err
}

// findPairing matches what the person typed (a number of the list, a host or a full address). The path of an
// address keeps its case (two Harness on one host may differ only by it); a host that names several servers is none.
func findPairing(list []*Config, s string) *Config {
	s = strings.TrimRight(strings.TrimSpace(s), "/")
	if s == "" {
		return nil
	}
	if n, err := strconv.Atoi(s); err == nil {
		if n >= 1 && n <= len(list) {
			return list[n-1]
		}
		return nil
	}
	for _, c := range list {
		if strings.TrimRight(c.Server, "/") == s {
			return c
		}
	}
	var hit *Config
	n := 0
	for _, c := range list {
		if sameServer(c.Server, s) || strings.EqualFold(hostOf(c.Server), s) {
			hit, n = c, n+1
		}
	}
	if n == 1 {
		return hit
	}
	return nil
}

// sameServer compares two addresses, the scheme and the host in any case, the path exactly.
func sameServer(a, b string) bool {
	ua, err1 := url.Parse(strings.TrimRight(a, "/"))
	ub, err2 := url.Parse(strings.TrimRight(b, "/"))
	return err1 == nil && err2 == nil && ua.Host != "" && strings.EqualFold(ua.Scheme, ub.Scheme) &&
		strings.EqualFold(ua.Host, ub.Host) && ua.Path == ub.Path
}

func writeFileAtomic(path string, data []byte, mode os.FileMode) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), ".tmp-*")
	if err != nil {
		return err
	}
	name := tmp.Name()
	ok := false
	defer func() {
		if !ok {
			tmp.Close()
			os.Remove(name)
		}
	}()
	if err := tmp.Chmod(mode); err != nil && runtime.GOOS != "windows" {
		return err
	}
	if _, err := tmp.Write(data); err != nil {
		return err
	}
	if err := tmp.Sync(); err != nil {
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Rename(name, path); err != nil {
		return err
	}
	ok = true
	return nil
}
