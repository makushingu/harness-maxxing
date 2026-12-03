package main

// The Models function: AI model servers running on this computer (Ollama, LM Studio, llama.cpp, Jan, vLLM), found on
// 127.0.0.1 at their usual ports and listed in the hello. Harness reaches them through `stream` kind `local`: only
// those ports of this computer, never another address (relay.go).

import (
	"context"
	"net"
	"net/http"
	"slices"
	"strconv"
	"sync"
	"time"
)

type modelServer struct {
	Name string `json:"name"`
	Port int    `json:"port"`
	Path string `json:"-"` // answered by that server only
}

// knownModelServers are looked for, in this order.
var knownModelServers = []modelServer{
	{"ollama", 11434, "/api/tags"},
	{"lmstudio", 1234, "/v1/models"},
	{"llamacpp", 8080, "/v1/models"},
	{"jan", 1337, "/v1/models"},
	{"vllm", 8000, "/v1/models"},
}

var modelProbeWait = 1500 * time.Millisecond

type localModels struct {
	mu    sync.Mutex
	found []modelServer
	host  string // 127.0.0.1 (tests change the ports, never the host)
	known []modelServer
}

func newLocalModels() *localModels {
	return &localModels{host: "127.0.0.1", known: knownModelServers}
}

// probe looks for the servers; true when the list changed.
func (m *localModels) probe(ctx context.Context) bool {
	cl := &http.Client{Timeout: modelProbeWait, CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	var found []modelServer
	for _, s := range m.known {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet,
			"http://"+net.JoinHostPort(m.host, strconv.Itoa(s.Port))+s.Path, nil)
		if err != nil {
			continue
		}
		resp, err := cl.Do(req)
		if err != nil {
			continue
		}
		resp.Body.Close()
		if resp.StatusCode == 200 {
			found = append(found, s)
		}
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	same := slices.EqualFunc(found, m.found, func(a, b modelServer) bool { return a == b })
	m.found = found
	return !same
}

func (m *localModels) list() []modelServer {
	m.mu.Lock()
	defer m.mu.Unlock()
	return append([]modelServer{}, m.found...)
}

func (m *localModels) clear() {
	m.mu.Lock()
	m.found = nil
	m.mu.Unlock()
}

// allowed: port is one of the servers found (the only local addresses Harness may reach).
func (m *localModels) allowed(port int) (modelServer, bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	for _, s := range m.found {
		if s.Port == port {
			return s, true
		}
	}
	return modelServer{}, false
}
