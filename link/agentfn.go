package main

import (
	"bufio"
	"context"
	"io"
	"strings"
	"time"
)

var (
	functionsReload = 2 * time.Second  // another `harness-link allow` is seen this fast
	modelsProbe     = 30 * time.Second // local model servers looked for this often (Models on)
)

// watchFunctions applies the choices made with `harness-link allow|deny` in another terminal, and looks for the
// local model servers while Models is on.
func (a *agent) watchFunctions(ctx context.Context) {
	if a.fn == nil {
		return
	}
	t := time.NewTicker(functionsReload)
	defer t.Stop()
	var probed time.Time
	for {
		if a.fn.allowed("models") && time.Since(probed) >= modelsProbe {
			probed = time.Now()
			if a.models.probe(ctx) {
				a.helloAgain()
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-t.C:
		}
		if changed := a.fn.reload(); len(changed) > 0 {
			a.functionsChanged(changed)
			probed = time.Time{}
		}
	}
}

// functionsChanged tells the live log and the server, and ends what a function turned off was doing.
func (a *agent) functionsChanged(changed []string) {
	on := a.fn.snapshot()
	for _, id := range changed {
		if on[id] {
			a.say(lOK, "Turned on: "+functionText[id])
			continue
		}
		a.say(lInfo, "Turned off: "+functionShort[id])
		switch id {
		case "browser":
			a.relay.closeKind("tcp", true)
		case "models":
			a.relay.closeKind("local", true)
			a.models.clear()
		case "terminal":
			a.relay.closeKind("pty", true)
			a.jobs.cancel("exec")
		case "compute":
			a.jobs.cancel("job")
		}
	}
	a.say(lInfo, functionsLine(on))
	a.helloAgain()
}

// typedCommands reads what the person types in the window of the running app: "allow terminal", "deny screen",
// "functions", "help". Anything else gets a short help line.
func (a *agent) typedCommands(ctx context.Context, in io.Reader) {
	sc := bufio.NewScanner(in)
	for sc.Scan() {
		if ctx.Err() != nil {
			return
		}
		f := strings.Fields(sc.Text())
		if len(f) == 0 {
			continue
		}
		cmd := strings.ToLower(f[0])
		switch cmd {
		case "allow", "deny", "on", "off":
			ids, err := parseFunctions(f[1:])
			if err != nil {
				a.say(lWarn, err.Error())
				continue
			}
			changed, err := a.fn.set(ids, cmd == "allow" || cmd == "on")
			if err != nil {
				a.say(lErr, "Cannot save the choice: "+shortErr(err))
				continue
			}
			if len(changed) == 0 {
				a.say(lInfo, "Nothing to change. "+functionsLine(a.fn.snapshot()))
				continue
			}
			a.functionsChanged(changed)
		case "functions", "status", "list":
			for _, line := range strings.Split(strings.TrimRight(functionsText(a.fn.snapshot()), "\n"), "\n") {
				if strings.TrimSpace(line) != "" {
					a.say(lInfo, strings.TrimSpace(line))
				}
			}
		case "update":
			a.selfUpdate(ctx)
		default:
			a.say(lInfo, `Type "allow <function>", "deny <function>", "functions" or "update" (`+strings.Join(functionIDs, ", ")+`). Ctrl+C stops Harness Link.`)
		}
	}
}

// serveWork answers the requests of the Terminal and Compute functions (in their own goroutine, never in the queue
// of screen and input requests: a render takes minutes).
func (a *agent) serveWork(r request) map[string]any {
	var res map[string]any
	var err error
	switch r.T {
	case "exec":
		if err = a.need("terminal"); err == nil {
			res, err = a.runExec(r)
		}
	case "file_info", "file_read", "file_write":
		res, err = a.serveFile(r)
	case "blobs_have", "bundle_build":
		if err = a.need("compute"); err == nil {
			if r.T == "blobs_have" {
				res, err = a.blobsHave(r)
			} else if _, err = jobDir(r.Job); err == nil {
				res, err = a.bundleBuild(r)
			}
		}
	case "job", "job_clean":
		if err = a.need("compute"); err == nil {
			if r.T == "job" {
				res, err = a.runJob(r)
			} else {
				err = cleanJob(r.Job)
				if err == nil {
					res = map[string]any{}
				}
			}
		}
	}
	if err != nil {
		return errReply(r.ID, err)
	}
	out := map[string]any{"t": "ok", "id": r.ID}
	for k, v := range res {
		out[k] = v
	}
	return out
}

// need refuses a request of a function the person turned off on this computer.
func (a *agent) need(id string) error {
	if a.fn.allowed(id) {
		return nil
	}
	return &opError{"off", "the " + functionShort[id] + " function is turned off on this computer (the person turns it on with: harness-link allow " + id + ")"}
}
