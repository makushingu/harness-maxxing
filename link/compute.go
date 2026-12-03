package main

// The Compute function: renders for Harness, without giving it a shell. Two kinds of jobs, in a folder of their own
// (workDir()/jobs/<job>, filled with file_write, emptied with job_clean):
//   - remotion: `remotion render <bundle> <composition> <output> [flags]` on a bundle made by the server (web files
//     run in Remotion's headless Chrome), with a pinned @remotion/cli that Harness Link installs once per version
//     (npm, --ignore-scripts) in workDir()/compute/remotion-<version>;
//   - ffmpeg: the computer's ffmpeg, else the one shipped with that Remotion toolkit.
// No shell: the program runs with its arguments as given, which must stay inside the job folder (no / \ .. :// nor
// absolute paths, no filters that load code), in the job folder, which never holds a config file, a package.json or
// a hidden file (file_write refuses them): Remotion reads no code of the server outside its bundle.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
)

const (
	jobDefault    = 3600 // seconds
	jobMax        = 4 * 3600
	installMax    = 15 * time.Minute
	maxJobArgs    = 200
	maxJobArg     = 4096
	runFolder     = ".run"
	remotionEntry = "node_modules/@remotion/cli/remotion-cli.js"
)

var versionRe = regexp.MustCompile(`^\d{1,3}\.\d{1,3}\.\d{1,3}$`)

// refusedArgWords load code or reach outside the job folder.
var refusedArgWords = []string{"ladspa", "frei0r", "lv2", "--config", "--env-file", "executable", "--chrome-mode",
	"--ipv4", "--browser"}

// safeArg: an argument that names nothing outside the job folder.
func safeArg(s string) error {
	if len(s) > maxJobArg || strings.ContainsAny(s, "/\\\x00\n\r") || strings.Contains(s, "..") ||
		strings.HasPrefix(s, "~") || (len(s) >= 2 && s[1] == ':' && ((s[0] >= 'a' && s[0] <= 'z') || (s[0] >= 'A' && s[0] <= 'Z'))) {
		return badRequest("argument %s: only names inside the job folder (no / \\ .. ~ or drive)", shortText(s, 60))
	}
	low := strings.ToLower(s)
	for _, w := range refusedArgWords {
		if strings.Contains(low, w) {
			return badRequest("argument %s is not allowed in a render", shortText(s, 60))
		}
	}
	return nil
}

// jobFileRefused: files a job folder never holds (a config read by Node, environment files).
func jobFileRefused(rel string) bool {
	for _, seg := range strings.Split(strings.ReplaceAll(rel, `\`, "/"), "/") {
		low := strings.ToLower(seg)
		if strings.HasPrefix(low, ".") || strings.HasPrefix(low, "remotion.config") || low == "package.json" ||
			low == "node_modules" {
			return true
		}
	}
	return false
}

// sharedBrowserHome writes workDir()/jobs/package.json (never in a job folder: only Harness Link writes there).
// Remotion downloads its Chrome next to the nearest package.json above the working folder, in node_modules/.remotion:
// without it, each job folder got its own copy (about 100 MB downloaded, 450 MB on disk) on every render.
func sharedBrowserHome() error {
	p := filepath.Join(workDir(), "jobs", "package.json")
	if _, err := os.Stat(p); err == nil {
		return nil
	}
	if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
		return fileErr(err)
	}
	if err := os.WriteFile(p, []byte(`{"name":"harness-link-jobs","private":true}`+"\n"), 0o644); err != nil {
		return fileErr(err)
	}
	return nil
}

func cleanJob(job string) error {
	dir, err := jobDir(job)
	if err != nil {
		return err
	}
	if err := os.RemoveAll(dir); err != nil {
		return fileErr(err)
	}
	return nil
}

// remotionToolkit returns the CLI entry of @remotion/cli at version v, installing it the first time.
func (a *agent) remotionToolkit(ctx context.Context, v string) (string, error) {
	if !versionRe.MatchString(v) {
		return "", badRequest("version: the Remotion version of the project (x.y.z)")
	}
	dir := filepath.Join(workDir(), "compute", "remotion-"+v)
	entry := filepath.Join(dir, filepath.FromSlash(remotionEntry))
	if _, err := os.Stat(entry); err == nil {
		return entry, nil
	}
	npm, err := exec.LookPath("npm")
	if err != nil {
		return "", &opError{"missing", "Node.js is not installed on this computer (npm not found): install Node.js 18 or newer, then try again"}
	}
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return "", fileErr(err)
	}
	a.say(lAction, "Installing Remotion "+v+" for renders (once, about a minute)")
	ictx, cancel := context.WithTimeout(ctx, installMax)
	defer cancel()
	c := exec.CommandContext(ictx, npm, "install", "--prefix", dir, "--no-audit", "--no-fund", "--ignore-scripts",
		"--omit=dev", "--no-save", "@remotion/cli@"+v)
	c.Dir = dir
	var out headTail
	c.Stdout, c.Stderr = &out, &out
	killTree(c)
	if err := c.Run(); err != nil {
		_ = os.RemoveAll(dir)
		return "", &opError{"failed", "installing Remotion failed: " + bytesTail([]byte(out.String()), 600)}
	}
	if _, err := os.Stat(entry); err != nil {
		return "", &opError{"failed", "Remotion was installed without its command line"}
	}
	return entry, nil
}

func (a *agent) runJob(r request) (map[string]any, error) {
	dir, err := jobDir(r.Job)
	if err != nil {
		return nil, err
	}
	if len(r.Args) == 0 || len(r.Args) > maxJobArgs {
		return nil, badRequest("args: the arguments of the render")
	}
	for _, x := range r.Args {
		if err := safeArg(x); err != nil {
			return nil, err
		}
	}
	secs := r.Timeout
	if secs <= 0 {
		secs = jobDefault
	}
	secs = min(secs, jobMax)
	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(secs)*time.Second)
	defer cancel()
	forget := a.jobs.track("job", cancel)
	defer forget()

	var prog string
	var args []string
	switch r.Kind {
	case "remotion":
		entry, err := a.remotionToolkit(ctx, r.Version)
		if err != nil {
			return nil, err
		}
		node, err := exec.LookPath("node")
		if err != nil {
			return nil, &opError{"missing", "Node.js is not installed on this computer"}
		}
		prog, args = node, append([]string{entry, "render"}, r.Args...)
	case "ffmpeg":
		if p, err := exec.LookPath("ffmpeg"); err == nil {
			prog, args = p, append([]string{"-hide_banner", "-nostdin"}, r.Args...)
		} else if versionRe.MatchString(r.Version) {
			entry, err := a.remotionToolkit(ctx, r.Version)
			if err != nil {
				return nil, err
			}
			node, err := exec.LookPath("node")
			if err != nil {
				return nil, &opError{"missing", "Node.js is not installed on this computer"}
			}
			prog, args = node, append([]string{entry, "ffmpeg", "-hide_banner", "-nostdin"}, r.Args...)
		} else {
			return nil, &opError{"missing", "ffmpeg is not installed on this computer"}
		}
	default:
		return nil, badRequest("kind: remotion or ffmpeg")
	}
	// the job folder is the working folder (relative names); `.run` holds the program's temporary files
	run := filepath.Join(dir, runFolder)
	if err := os.MkdirAll(run, 0o755); err != nil {
		return nil, fileErr(err)
	}
	if r.Kind == "remotion" {
		if err := sharedBrowserHome(); err != nil {
			return nil, err
		}
	}
	for _, x := range []string{"remotion.config.ts", "remotion.config.js", "remotion.config.mjs", "package.json"} {
		if _, err := os.Stat(filepath.Join(dir, x)); err == nil {
			return nil, badRequest("the job folder holds %s: refused", x)
		}
	}
	what := "ffmpeg"
	if r.Kind == "remotion" && len(r.Args) > 1 {
		what = "Remotion " + shortText(r.Args[1], 40)
	}
	a.say(lAction, "Render started: "+what+" (job "+r.Job+")")
	c := exec.CommandContext(ctx, prog, args...)
	c.Dir = dir
	c.Env = append(os.Environ(), "HARNESS_LINK=1", "NO_COLOR=1", "TMPDIR="+run, "TEMP="+run, "TMP="+run)
	var out, errb headTail
	c.Stdout, c.Stderr = &out, &errb
	killTree(c)
	t0 := time.Now()
	err = c.Run()
	took := time.Since(t0)
	code := 0
	var ee *exec.ExitError
	switch {
	case err == nil:
	case ctx.Err() == context.DeadlineExceeded:
		a.say(lActionFail, fmt.Sprintf("Render stopped after %d s (time limit)", secs))
		return nil, &opError{"timeout", fmt.Sprintf("the render ran longer than %d s", secs)}
	case ctx.Err() == context.Canceled:
		a.say(lActionFail, "Render stopped (Compute turned off)")
		return nil, &opError{"off", "the Compute function was turned off on this computer: the render was stopped"}
	case errors.As(err, &ee):
		code = ee.ExitCode()
	default:
		return nil, &opError{"failed", "cannot start the render: " + shortErr(err)}
	}
	_ = os.RemoveAll(run)
	if code == 0 {
		a.say(lOK, fmt.Sprintf("Render done (%s)", took.Round(time.Second)))
	} else {
		a.say(lActionFail, fmt.Sprintf("Render failed (exit %d)", code))
	}
	return map[string]any{"code": code, "out": out.String(), "err": errb.String(), "ms": took.Milliseconds()}, nil
}
