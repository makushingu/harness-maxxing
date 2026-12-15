package main

// Functions: what the person allows on this computer, whatever the server says. Everything is on while Harness Link
// runs; Harness Maxxing chooses what Claude uses through the device's mode (View only, Power, Control). The person
// may still turn one off here, and the server can never turn it back on: `harness-link deny terminal` (any terminal)
// or `deny terminal` typed in the window of the running app; `allow` undoes it. Only what is turned off is saved, in
// functions.json (0600) next to the pairing, and it goes back to the defaults when the computer is paired with
// another server.

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"time"
)

const functionsName = "functions.json"

// function ids of the protocol (hello "allow"), in the order they are shown.
var functionIDs = []string{"screen", "browser", "models", "compute", "terminal"}

// defaultOn are on until the person says otherwise: all of them (Harness's mode limits what is used).
var defaultOn = map[string]bool{"screen": true, "browser": true, "models": true, "compute": true, "terminal": true}

var functionText = map[string]string{
	"screen":   "Screen: Claude sees the screen, and clicks and types in the Control mode",
	"browser":  "Browser exit: Harness Browser pages go out through this computer's internet connection",
	"models":   "Models: Harness uses the AI models served on this computer (Ollama, LM Studio, llama.cpp)",
	"compute":  "Compute: video renders (Remotion, ffmpeg) in a folder of their own",
	"terminal": "Terminal: commands, an interactive terminal and files anywhere your account can reach",
}

var functionShort = map[string]string{
	"screen": "Screen", "browser": "Browser exit", "models": "Models", "compute": "Compute", "terminal": "Terminal",
}

// functionAlias lets the person type a few other words.
var functionAlias = map[string]string{
	"exit": "browser", "relay": "browser", "browser-exit": "browser", "model": "models", "ai": "models",
	"render": "compute", "renders": "compute", "video": "compute", "shell": "terminal", "files": "terminal",
	"display": "screen", "input": "screen",
}

func functionID(s string) (string, bool) {
	s = strings.ToLower(strings.TrimSpace(s))
	if a, ok := functionAlias[s]; ok {
		s = a
	}
	for _, f := range functionIDs {
		if f == s {
			return f, true
		}
	}
	return "", false
}

type functionsFile struct {
	Server string   `json:"server"` // the server they were chosen for: another one = the defaults
	Off    []string `json:"off"`    // what the person turned off (the file of 0.2 test builds had "on": ignored)
	// Others keeps the choices made for the other saved servers (several Harness Maxxing), by server
	Others map[string][]string `json:"others,omitempty"`
}

// functions is the live state, shared by the agent (hello, checks) and the console.
type functions struct {
	mu     sync.Mutex
	dir    string
	server string
	on     map[string]bool
	mtime  time.Time
}

func newFunctions(dir, server string) *functions {
	f := &functions{dir: dir, server: server}
	f.on, f.mtime = loadFunctions(dir, server)
	return f
}

func defaults() map[string]bool {
	m := map[string]bool{}
	for _, id := range functionIDs {
		m[id] = defaultOn[id]
	}
	return m
}

// loadFunctions reads functions.json; missing, unreadable or for another server: the defaults.
func loadFunctions(dir, server string) (map[string]bool, time.Time) {
	p := filepath.Join(dir, functionsName)
	st, err := os.Stat(p)
	if err != nil {
		return defaults(), time.Time{}
	}
	b, err := os.ReadFile(p)
	if err != nil {
		return defaults(), st.ModTime()
	}
	var ff functionsFile
	if json.Unmarshal(b, &ff) != nil {
		return defaults(), st.ModTime()
	}
	off := ff.Off
	if server != "" && ff.Server != "" && ff.Server != server {
		saved, ok := ff.Others[server]
		if !ok {
			return defaults(), st.ModTime()
		}
		off = saved
	}
	m := defaults()
	for _, k := range off {
		if id, ok := functionID(k); ok {
			m[id] = false
		}
	}
	return m, st.ModTime()
}

func saveFunctions(dir, server string, on map[string]bool) error {
	if err := ensureDir(dir); err != nil {
		return err
	}
	off := []string{}
	for _, id := range functionIDs {
		if !on[id] {
			off = append(off, id)
		}
	}
	ff := functionsFile{Server: server, Off: off}
	var old functionsFile
	if b, err := os.ReadFile(filepath.Join(dir, functionsName)); err == nil && json.Unmarshal(b, &old) == nil {
		ff.Others = old.Others
		if old.Server != "" && old.Server != server { // the choices of the server used before stay its own
			if ff.Others == nil {
				ff.Others = map[string][]string{}
			}
			ff.Others[old.Server] = old.Off
		}
		delete(ff.Others, server)
		if len(ff.Others) == 0 {
			ff.Others = nil
		}
	}
	b, _ := json.MarshalIndent(ff, "", "  ")
	tmp := filepath.Join(dir, functionsName+".tmp")
	if err := os.WriteFile(tmp, append(b, '\n'), 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, filepath.Join(dir, functionsName))
}

// allowed: the person turned f on here.
func (f *functions) allowed(id string) bool {
	if f == nil {
		return defaultOn[id]
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.on[id]
}

// list is the functions turned on, in protocol order (hello "allow").
func (f *functions) list() []string {
	f.mu.Lock()
	defer f.mu.Unlock()
	l := []string{}
	for _, id := range functionIDs {
		if f.on[id] {
			l = append(l, id)
		}
	}
	return l
}

func (f *functions) snapshot() map[string]bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	m := map[string]bool{}
	for k, v := range f.on {
		m[k] = v
	}
	return m
}

// set turns functions on or off and saves the choice; it returns the ids that changed.
func (f *functions) set(ids []string, on bool) ([]string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	next := map[string]bool{}
	for k, v := range f.on {
		next[k] = v
	}
	var changed []string
	for _, id := range ids {
		if next[id] != on {
			next[id] = on
			changed = append(changed, id)
		}
	}
	if len(changed) == 0 {
		return nil, nil
	}
	if err := saveFunctions(f.dir, f.server, next); err != nil {
		return nil, err
	}
	f.on = next
	if st, err := os.Stat(filepath.Join(f.dir, functionsName)); err == nil {
		f.mtime = st.ModTime()
	}
	return changed, nil
}

// reload reads the file again when another `harness-link allow` changed it; it returns the ids that changed.
func (f *functions) reload() []string {
	st, err := os.Stat(filepath.Join(f.dir, functionsName))
	f.mu.Lock()
	defer f.mu.Unlock()
	if err == nil && st.ModTime().Equal(f.mtime) {
		return nil
	}
	if err != nil && f.mtime.IsZero() {
		return nil
	}
	on, mt := loadFunctions(f.dir, f.server)
	var changed []string
	for _, id := range functionIDs {
		if on[id] != f.on[id] {
			changed = append(changed, id)
		}
	}
	f.on, f.mtime = on, mt
	return changed
}

// parseFunctions turns the words of a command into function ids ("all" = every one).
func parseFunctions(words []string) ([]string, error) {
	var ids []string
	seen := map[string]bool{}
	for _, w := range words {
		for _, part := range strings.Split(w, ",") {
			if strings.TrimSpace(part) == "" {
				continue
			}
			if strings.EqualFold(strings.TrimSpace(part), "all") {
				return append([]string(nil), functionIDs...), nil
			}
			id, ok := functionID(part)
			if !ok {
				return nil, fmt.Errorf("unknown function %q (%s)", strings.TrimSpace(part), strings.Join(functionIDs, ", "))
			}
			if !seen[id] {
				seen[id] = true
				ids = append(ids, id)
			}
		}
	}
	if len(ids) == 0 {
		return nil, errors.New("name a function: " + strings.Join(functionIDs, ", "))
	}
	sort.SliceStable(ids, func(i, j int) bool { return indexOf(functionIDs, ids[i]) < indexOf(functionIDs, ids[j]) })
	return ids, nil
}

func indexOf(l []string, s string) int {
	for i, x := range l {
		if x == s {
			return i
		}
	}
	return len(l)
}

// functionsText is the list shown by `harness-link functions` and by `functions` typed in the window.
func functionsText(on map[string]bool) string {
	var b strings.Builder
	for _, id := range functionIDs {
		mark := "off"
		if on[id] {
			mark = "ON "
		}
		fmt.Fprintf(&b, "  %s  %-9s %s\n", mark, id, strings.SplitN(functionText[id], ": ", 2)[1])
	}
	b.WriteString("\n  harness-link deny <function>    turn one off here, whatever Harness says (also: type \"deny terminal\"\n")
	b.WriteString("                                  in the running window)\n")
	b.WriteString("  harness-link allow <function>   turn it back on\n")
	b.WriteString("  Harness Maxxing chooses what Claude uses with the device's mode (Settings > Devices): View only,\n")
	b.WriteString("  Power (+ models, compute, browser exit) or Control (+ clicks, typing, terminal).\n")
	return b.String()
}

// functionsLine is the one-line state of the live log ("Functions: Screen, Browser exit · off: Models, Compute, Terminal").
func functionsLine(on map[string]bool) string {
	var yes, no []string
	for _, id := range functionIDs {
		if on[id] {
			yes = append(yes, functionShort[id])
		} else {
			no = append(no, functionShort[id])
		}
	}
	s := "Functions on: "
	if len(yes) == 0 {
		s += "none"
	} else {
		s += strings.Join(yes, ", ")
	}
	if len(no) > 0 {
		s += " · off: " + strings.Join(no, ", ")
	}
	return s
}

// runningServer is the server the running app is connected to ("" when no app runs): it may differ from the one in
// use since then (`use`, `forget`), and allow / deny must reach the app that runs.
func runningServer(dir string) string {
	unlock, err := lockInstance(filepath.Join(dir, lockName))
	if err == nil {
		unlock()
		return ""
	}
	b, _ := os.ReadFile(filepath.Join(dir, runningName))
	return strings.TrimSpace(string(b))
}

// cliFunctions runs `harness-link functions|allow|deny ...` (no pairing needed; the running app picks it up).
func cliFunctions(dir, cmd string, words []string) int {
	server := ""
	if cfg, err := loadConfig(dir); err == nil && cfg != nil {
		server = cfg.Server
	}
	if run := runningServer(dir); run != "" && run != server {
		cliOutput("Harness Link is running with " + hostOf(run) + ": these are its functions.\n\n")
		server = run
	}
	f := newFunctions(dir, server)
	if cmd == "functions" {
		cliOutput("Harness Link functions on this computer:\n\n" + functionsText(f.snapshot()))
		return 0
	}
	ids, err := parseFunctions(words)
	if err != nil {
		cliOutput("Harness Link: " + err.Error() + "\n")
		return 2
	}
	changed, err := f.set(ids, cmd == "allow")
	if err != nil {
		cliOutput("Harness Link: cannot save the choice: " + err.Error() + "\n")
		return 1
	}
	if len(changed) == 0 {
		cliOutput("Nothing to change.\n\n" + functionsText(f.snapshot()))
		return 0
	}
	cliOutput(functionsText(f.snapshot()))
	return 0
}
