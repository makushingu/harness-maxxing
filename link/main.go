// Harness Link: lets Claude sessions on a Harness Maxxing server see and use this computer
// (screenshots, mouse, keyboard, opening apps). See PROTOCOL.md.
package main

import (
	"bufio"
	"context"
	"errors"
	"fmt"
	"io"
	"log"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
)

var version = "dev" // set with -ldflags "-X main.version=..."

const usage = `Usage: harness-link [command]
  (no command)          let Claude use this computer while this terminal window is open (Ctrl+C stops),
                        printing what it does; pairs first with the server written into this download
  pair SERVER CODE      pair with SERVER (https://...) using a one-time CODE from Harness, then run
  use SERVER            connect to this saved Harness Maxxing (its address, host or number in status)
                        instead of asking at start when several are saved
  forget SERVER         remove the pairing with one Harness Maxxing (the others stay)
  status                print the saved pairings (without the tokens) and what this computer allows
  functions             list the functions and which ones are on (screen, browser, models, compute, terminal)
  allow FUNCTION...     turn functions on (remembered; the running app applies it within 2 s)
  deny FUNCTION...      turn functions off
  update                download the latest version from the paired Harness Maxxing and install it
  uninstall             remove every pairing, the configuration and the installed copy
  version               print the version
`

func main() {
	code := runMain(func() int { return realMain(os.Args[1:]) })
	if p, _ := relaunchPath.Load().(string); p != "" { // updated: the new version takes over this terminal
		code = relaunch(p)
	}
	exitPause()
	os.Exit(code)
}

func realMain(args []string) int {
	cmd := ""
	if len(args) > 0 {
		cmd = strings.TrimLeft(args[0], "-")
	}
	var manual *Trailer
	switch cmd {
	case "":
	case "version":
		cliOutput("Harness Link " + version + " (" + runtime.GOOS + "/" + runtime.GOARCH + ")\n")
		return 0
	case "help", "h":
		cliOutput(usage)
		return 0
	case "pair":
		if len(args) != 3 {
			cliOutput(usage)
			return 2
		}
		srv, err := validateServer(args[1])
		if err != nil || strings.TrimSpace(args[2]) == "" {
			cliOutput("Harness Link: give an https:// server address and a pairing code.\n")
			return 2
		}
		manual = &Trailer{Server: srv, Code: strings.TrimSpace(args[2])}
	case "use", "forget":
		if len(args) != 2 {
			cliOutput(usage)
			return 2
		}
	case "status", "uninstall", "functions", "allow", "deny", "update":
	default:
		cliOutput(usage)
		return 2
	}
	dir, err := configDir()
	if err != nil {
		fatal("Cannot find the configuration folder: " + err.Error())
		return 1
	}
	switch cmd {
	case "functions", "allow", "deny":
		if err := ensureDir(dir); err != nil {
			fatal("Cannot create " + dir + ": " + err.Error())
			return 1
		}
		return cliFunctions(dir, cmd, args[1:])
	case "status":
		cliOutput(statusText(dir))
		return 0
	case "use", "forget":
		return cliPairing(dir, cmd, args[1])
	case "uninstall":
		return doUninstall(dir)
	case "update":
		return cliUpdate(dir)
	}

	if err := ensureDir(dir); err != nil {
		fatal("Cannot create " + dir + ": " + err.Error())
		return 1
	}
	unlock, err := lockInstance(filepath.Join(dir, lockName))
	if err != nil {
		fatal("Harness Link is already running in another window on this computer (or an older version started at login: quit it, or log out and back in).")
		return 1
	}
	defer unlock()
	logf, closeLog := openLog(dir)
	defer closeLog()

	tr := manual
	if tr == nil {
		if exe, err := os.Executable(); err == nil {
			if tr, err = readTrailer(exe); err != nil {
				logf("trailer ignored: %v", err)
				tr = nil
			}
		}
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	be := newBackend(dir, logf)
	defer be.Close()
	con := stdoutConsole(logf)
	con.header()
	o := runOpts{dir: dir, trailer: tr, logf: logf, say: con.emit, be: be,
		install: os.Getenv("HARNESS_LINK_NO_INSTALL") != "1"}
	if stdinIsTerminal() {
		o.confirm = askYes
		o.choose = askPairing
		o.commands = os.Stdin
	}
	code := runAgent(ctx, o)
	if ctx.Err() != nil {
		con.emit(lErr, "Stopped: Claude can no longer use this computer. Type harness-link to start again.")
	}
	return code
}

type runOpts struct {
	dir     string
	trailer *Trailer
	logf    func(string, ...any)
	say     func(lineKind, string) // live log (defaults to logf)
	be      backend
	install bool // copy the app to its install path, remove the login entry of older versions (off in tests)
	// confirm asks the person before pairing with one more server (nil: no terminal, never pair another)
	confirm func(question string) bool
	// choose asks which saved server to connect to when there are several (nil: no terminal, the last one used)
	choose func(list []*Config) *Config
	// commands is what the person types in the window ("allow terminal"...); nil: no terminal
	commands io.Reader
}

// stdinIsTerminal: someone can answer a question typed in this window.
func stdinIsTerminal() bool {
	fi, err := os.Stdin.Stat()
	return err == nil && fi.Mode()&os.ModeCharDevice != 0
}

// askYes prints a [y/N] question and reads the answer (anything but y / yes = no).
func askYes(q string) bool {
	cliOutput(q + " [y/N] ")
	line, _ := bufio.NewReader(os.Stdin).ReadString('\n')
	a := strings.ToLower(strings.TrimSpace(line))
	return a == "y" || a == "yes"
}

// askPairing lists the saved servers and reads a number (Enter: the first, the last one used).
func askPairing(list []*Config) *Config {
	var b strings.Builder
	fmt.Fprintf(&b, "This computer is paired with %d Harness Maxxing:\n", len(list))
	for i, c := range list {
		last := ""
		if i == 0 {
			last = "  (last used)"
		}
		fmt.Fprintf(&b, "  %d) %s%s\n", i+1, clean(hostOf(c.Server)), last)
	}
	in := bufio.NewReader(os.Stdin)
	for range 3 {
		cliOutput(b.String() + fmt.Sprintf("Which one should Claude use? [1-%d, Enter = 1] ", len(list)))
		line, err := in.ReadString('\n')
		if strings.TrimSpace(line) == "" {
			return list[0]
		}
		if c := findPairing(list, line); c != nil {
			return c
		}
		if err != nil {
			break
		}
		b.Reset()
	}
	return list[0]
}

// addOK says whether this download may pair the computer with tr: the first pairing, or a new code for a
// server already saved, yes (a new download); one more server only if the person says so in the terminal.
func addOK(o runOpts, list []*Config, tr *Trailer, say func(lineKind, string)) bool {
	if len(list) == 0 || findPairing(list, tr.Server) != nil {
		return true
	}
	host := hostOf(tr.Server)
	if o.confirm == nil {
		say(lWarn, "This download pairs with "+host+", a Harness Maxxing this computer does not know yet: "+
			"run it in a terminal to add it")
		return false
	}
	return o.confirm("Also pair this computer with " + clean(host) + "? (the other Harness Maxxing stay; you pick one at each start)")
}

func runAgent(ctx context.Context, o runOpts) int {
	logf := o.logf
	say := o.say
	if say == nil {
		say = logSay(logf)
	}
	logf("Harness Link %s starting (%s/%s)", version, runtime.GOOS, runtime.GOARCH)
	cfg, err := loadConfig(o.dir)
	if err != nil {
		logf("saved config ignored: %v", err)
		cfg = nil
	}
	list := loadPairings(o.dir)
	paired := func(tr *Trailer) bool {
		c := findPairing(list, tr.Server)
		return c != nil && c.PairedCode == tr.Code
	}
	justPaired := false
	if tr := o.trailer; tr != nil && !paired(tr) && addOK(o, list, tr, say) {
		say(lInfo, "Pairing with "+hostOf(tr.Server)+"...")
		nc, err := pairWithRetry(ctx, tr, o.be.Info().capsList(), logf)
		switch {
		case err == nil:
			if err := usePairing(o.dir, nc); err != nil {
				fatal("Cannot save the configuration: " + err.Error())
				return 1
			}
			cfg, justPaired = nc, true
			logf("paired with %s (device %s)", nc.Server, nc.DeviceID)
		case cfg != nil:
			logf("new pairing failed (%v); keeping the saved pairing", err)
			say(lWarn, pairFailText(err))
			cfg = nil // the choice below, among the saved ones
		default:
			fatal(pairFailText(err))
			return 1
		}
	}
	if !justPaired { // a pairing just made is the one to use
		// several servers saved: ask which one (no terminal: the last one used)
		if list = loadPairings(o.dir); len(list) > 1 && o.choose != nil {
			if c := o.choose(list); c != nil && c.Server != list[0].Server {
				if err := usePairing(o.dir, c); err != nil {
					logf("cannot save the choice: %v", err)
				}
				cfg = c
			} else {
				cfg = list[0]
			}
		} else if len(list) > 0 {
			cfg = list[0]
		}
	}
	if cfg == nil {
		fatal("Harness Link is not paired. In Harness Maxxing, open Settings > Devices > Add a device and run the command shown there.")
		return 2
	}
	if o.install {
		if err := removeLegacyAutostart(); err != nil {
			logf("old login entry: %v", err)
		}
		if err := ensureInstalled(); err != nil {
			logf("install: %v", err)
		}
	}

	logf("live log started")
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	a := newAgent(cfg, o.be, logf)
	a.say = say
	a.stop = cancel
	a.fn = newFunctions(o.dir, cfg.Server)
	if err := writeFileAtomic(filepath.Join(o.dir, runningName), []byte(cfg.Server+"\n"), 0o600); err != nil {
		logf("cannot note the server in use: %v", err)
	}
	defer os.Remove(filepath.Join(o.dir, runningName))
	say(lInfo, functionsLine(a.fn.snapshot()))
	go safely(logf, "sweep", func() {
		if n := sweepWork(); n > 0 {
			logf("removed %d render folders older than a day", n)
		}
	})
	if o.commands != nil {
		go safely(logf, "typed commands", func() { a.typedCommands(ctx, o.commands) })
	}
	err = a.run(ctx)
	a.jobs.stopAll()
	switch {
	case relaunchPath.Load() != nil:
		logf("updated: restarting")
		return 0
	case errors.Is(err, errRevoked), errors.Is(err, errUnpaired):
		logf("%v: removing the pairing with %s", err, cfg.Server)
		left, ferr := forgetPairing(o.dir, cfg.Server)
		if ferr != nil {
			logf("cannot remove the pairing: %v", ferr)
		}
		if len(left) > 0 {
			say(lErr, "Disconnected: this computer was removed from "+hostOf(cfg.Server)+
				". Type harness-link to connect to another Harness Maxxing.")
			return 3
		}
		if errors.Is(err, errRevoked) {
			fatal("Disconnected from Harness Maxxing: this computer was removed. Add it again from Settings > Devices to reconnect it.")
			return 3
		}
		say(lErr, "Disconnected: this computer was removed from Harness Maxxing")
		return 0
	default:
		logf("stopped: %v", err)
		return 0
	}
}

func pairFailText(err error) string {
	var pe *pairError
	if errors.As(err, &pe) {
		switch pe.Code {
		case "bad_code", "expired":
			return "This pairing code was already used or has expired. Add the device again from Harness Maxxing (Settings > Devices)."
		}
		return "Pairing refused by Harness Maxxing: " + shortErr(pe) // the server's text: no control characters
	}
	return "Cannot reach Harness Maxxing to pair this computer: " + shortErr(err)
}

func statusText(dir string) string {
	var b strings.Builder
	fmt.Fprintf(&b, "Harness Link %s (%s/%s)\nconfig dir: %s\n", version, runtime.GOOS, runtime.GOARCH, dir)
	cfg, err := loadConfig(dir)
	switch {
	case err != nil:
		fmt.Fprintf(&b, "pairing: unreadable (%v)\n", err)
	case cfg == nil:
		b.WriteString("pairing: not paired\n")
	default:
		fmt.Fprintf(&b, "server: %s\ndevice_id: %s\ntoken: (hidden)\n", cfg.Server, cfg.DeviceID)
	}
	if list := loadPairings(dir); len(list) > 1 {
		b.WriteString("saved Harness Maxxing (asked at start; harness-link use N):\n")
		for i, c := range list {
			fmt.Fprintf(&b, "  %d) %s\n", i+1, c.Server)
		}
	}
	if p, err := installPath(); err == nil {
		fmt.Fprintf(&b, "installed copy: %s\n", p)
	}
	be := newBackend(dir, func(string, ...any) {})
	defer be.Close()
	inf := be.Info()
	fmt.Fprintf(&b, "can: %s\n", strings.Join(inf.capsList(), ", "))
	if inf.Screen != nil {
		fmt.Fprintf(&b, "screen: %dx%d (scale %g)\n", inf.Screen.W, inf.Screen.H, inf.Screen.Scale)
	}
	if inf.Note != "" {
		fmt.Fprintf(&b, "note: %s\n", inf.Note)
	}
	srv := ""
	if cfg != nil {
		srv = cfg.Server
	}
	on, _ := loadFunctions(dir, srv)
	b.WriteString("\nfunctions:\n" + functionsText(on))
	return b.String()
}

func doUninstall(dir string) int {
	var problems []string
	if err := removeInstalled(); err != nil {
		problems = append(problems, "app: "+err.Error())
	}
	if err := deletePairings(dir); err != nil {
		problems = append(problems, "config: "+err.Error())
	}
	if err := os.RemoveAll(dir); err != nil {
		problems = append(problems, "files: "+err.Error())
	}
	if len(problems) > 0 {
		cliOutput("Harness Link: pairing removed; some files are still in use (quit Harness Link, then retry):\n" +
			strings.Join(problems, "\n") + "\n")
		return 1
	}
	cliOutput("Harness Link removed (pairing, configuration and installed copy).\n")
	return 0
}

// cliPairing runs `harness-link use|forget SERVER`.
func cliPairing(dir, cmd, which string) int {
	list := loadPairings(dir)
	c := findPairing(list, which)
	if c == nil {
		cliOutput("Harness Link: no saved pairing matches " + clean(which) + " (see harness-link status).\n")
		return 2
	}
	if cmd == "use" {
		if err := usePairing(dir, c); err != nil {
			cliOutput("Harness Link: cannot save: " + err.Error() + "\n")
			return 1
		}
		cliOutput("Harness Link will connect to " + hostOf(c.Server) + " (restart it if it is running).\n")
		return 0
	}
	if _, err := forgetPairing(dir, c.Server); err != nil {
		cliOutput("Harness Link: cannot save: " + err.Error() + "\n")
		return 1
	}
	cliOutput("Pairing with " + hostOf(c.Server) + " removed on this computer (remove the device in its Settings > Devices too).\n")
	return 0
}

// ---- logging ----

type rotWriter struct {
	mu   sync.Mutex
	path string
	max  int64
	f    *os.File
	size int64
}

func (w *rotWriter) open() error {
	f, err := os.OpenFile(w.path, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	st, _ := f.Stat()
	w.f, w.size = f, 0
	if st != nil {
		w.size = st.Size()
	}
	return nil
}

func (w *rotWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.f == nil {
		return len(p), nil
	}
	if w.size+int64(len(p)) > w.max {
		w.f.Close()
		_ = os.Remove(w.path + ".1")
		_ = os.Rename(w.path, w.path+".1")
		if err := w.open(); err != nil {
			w.f = nil
			return len(p), nil
		}
	}
	n, err := w.f.Write(p)
	w.size += int64(n)
	return n, err
}

func (w *rotWriter) Close() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.f != nil {
		return w.f.Close()
	}
	return nil
}

func openLog(dir string) (func(string, ...any), func()) {
	w := &rotWriter{path: filepath.Join(dir, logName), max: 1 << 20}
	var out io.Writer = w
	if err := w.open(); err != nil {
		out = io.Discard
	}
	l := log.New(out, "", log.LstdFlags)
	return func(f string, a ...any) { l.Printf(f, a...) }, func() { w.Close() }
}

// safely runs fn and turns a panic into a log line, so one bad goroutine does not stop the agent.
func safely(logf func(string, ...any), name string, fn func()) {
	defer func() {
		if r := recover(); r != nil {
			buf := make([]byte, 4096)
			buf = buf[:runtime.Stack(buf, false)]
			logf("panic in %s: %v\n%s", name, r, buf)
		}
	}()
	fn()
}
