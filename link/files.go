package main

// Files between Harness and this computer, in chunks (base64 in JSON frames, at most fileChunk bytes each):
// file_info, file_read, file_write. With a `job`, the path is inside that render's folder (Compute or Terminal);
// without, anywhere the person's account can reach (Terminal only).

import (
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strings"
)

const fileChunk = 4 << 20

var jobIDRe = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

// workDir is the folder of the Compute function: one sub-folder per job, removed by job_clean.
func workDir() string {
	if d := os.Getenv("HARNESS_LINK_WORK_DIR"); d != "" {
		return d
	}
	base, err := os.UserCacheDir()
	if err != nil {
		base = os.TempDir()
	}
	if runtime.GOOS != "windows" && runtime.GOOS != "darwin" {
		return filepath.Join(base, "harness-link")
	}
	return filepath.Join(base, "HarnessLink")
}

func jobDir(job string) (string, error) {
	if !jobIDRe.MatchString(job) || job == "node_modules" || job == "public" { // jobs/ is the root of Remotion (compute.go)
		return "", badRequest("job: letters, digits, - and _ only (at most 64)")
	}
	return filepath.Join(workDir(), "jobs", job), nil
}

// inJob resolves rel inside the folder of job; anything that leaves it is refused.
func inJob(job, rel string) (string, error) {
	dir, err := jobDir(job)
	if err != nil {
		return "", err
	}
	rel = strings.ReplaceAll(strings.TrimSpace(rel), `\`, "/")
	if rel == "" || strings.HasPrefix(rel, "/") || filepath.IsAbs(rel) || strings.Contains(rel, ":") {
		return "", badRequest("path: a path inside the job folder")
	}
	p := filepath.Join(dir, filepath.FromSlash(rel))
	if r, err := filepath.Rel(dir, p); err != nil || r == ".." || strings.HasPrefix(r, ".."+string(filepath.Separator)) {
		return "", badRequest("path: a path inside the job folder")
	}
	// a link inside the folder must not lead out of it
	if real, err := filepath.EvalSymlinks(filepath.Dir(p)); err == nil {
		if rd, err2 := filepath.EvalSymlinks(dir); err2 == nil {
			if r, err := filepath.Rel(rd, real); err != nil || r == ".." || strings.HasPrefix(r, ".."+string(filepath.Separator)) {
				return "", badRequest("path: a path inside the job folder")
			}
		}
	}
	if fi, err := os.Lstat(p); err == nil && fi.Mode()&fs.ModeSymlink != 0 {
		return "", badRequest("path: a link")
	}
	return p, nil
}

func (a *agent) filePath(r request) (string, error) {
	if r.Job != "" {
		if !a.fn.allowed("compute") && !a.fn.allowed("terminal") {
			return "", a.need("compute")
		}
		if r.T == "file_write" && jobFileRefused(r.Path) {
			return "", badRequest("path: no hidden file, package.json, node_modules or remotion.config in a job folder")
		}
		return inJob(r.Job, r.Path)
	}
	if err := a.need("terminal"); err != nil {
		return "", err
	}
	if strings.TrimSpace(r.Path) == "" || strings.ContainsRune(r.Path, 0) {
		return "", badRequest("path: a file path")
	}
	return expandPath(r.Path), nil
}

func (a *agent) serveFile(r request) (map[string]any, error) {
	p, err := a.filePath(r)
	if err != nil {
		return nil, err
	}
	switch r.T {
	case "file_info":
		st, err := os.Stat(p)
		if errors.Is(err, fs.ErrNotExist) {
			return map[string]any{"exists": false, "path": p}, nil
		}
		if err != nil {
			return nil, fileErr(err)
		}
		return map[string]any{"exists": true, "path": p, "dir": st.IsDir(), "size": st.Size(),
			"mtime": st.ModTime().Unix()}, nil
	case "file_read":
		n := r.Len
		if n <= 0 || n > fileChunk {
			n = fileChunk
		}
		f, err := os.Open(p)
		if err != nil {
			return nil, fileErr(err)
		}
		defer f.Close()
		st, err := f.Stat()
		if err != nil {
			return nil, fileErr(err)
		}
		if st.IsDir() {
			return nil, badRequest("%s is a folder", p)
		}
		if r.Offset < 0 || r.Offset > st.Size() {
			return nil, badRequest("offset outside the file")
		}
		if r.Offset == 0 && r.Job == "" {
			a.say(lAction, "Send file "+shortText(p, shownText)+" to Harness ("+sizeText(st.Size())+")")
		}
		buf := make([]byte, n)
		got, err := f.ReadAt(buf, r.Offset)
		if err != nil && !errors.Is(err, io.EOF) {
			return nil, fileErr(err)
		}
		return map[string]any{"data": base64.StdEncoding.EncodeToString(buf[:got]), "size": st.Size(),
			"mtime": st.ModTime().UnixNano(), "eof": r.Offset+int64(got) >= st.Size()}, nil
	case "file_write":
		data, err := base64.StdEncoding.DecodeString(r.Data)
		if err != nil || len(data) > fileChunk {
			return nil, badRequest("data: base64, at most %d bytes", fileChunk)
		}
		if r.Offset < 0 {
			return nil, badRequest("offset")
		}
		if err := os.MkdirAll(filepath.Dir(p), 0o755); err != nil {
			return nil, fileErr(err)
		}
		// with a part, the chunks go to a file beside it, renamed over it by the last one: a copy cut in the middle
		// leaves the file as it was
		dest := p
		if r.Part != "" {
			if !jobIDRe.MatchString(r.Part) {
				return nil, badRequest("part: letters, digits, - and _ only (at most 64)")
			}
			if real, err := filepath.EvalSymlinks(p); err == nil && r.Job == "" {
				dest = real // a link is written through, as without a part
			}
			p = filepath.Join(filepath.Dir(dest), "."+filepath.Base(dest)+"."+r.Part+".part")
		}
		flags := os.O_CREATE | os.O_WRONLY
		if r.Truncate {
			flags |= os.O_TRUNC
		}
		if r.Offset == 0 && r.Truncate && r.Job == "" {
			a.say(lAction, "Receive file "+shortText(dest, shownText)+" from Harness")
		}
		f, err := os.OpenFile(p, flags, 0o644)
		if err != nil {
			return nil, fileErr(err)
		}
		if _, err := f.WriteAt(data, r.Offset); err != nil {
			f.Close()
			return nil, fileErr(err)
		}
		if err := f.Close(); err != nil {
			return nil, fileErr(err)
		}
		if r.Part != "" && r.Done {
			if st, err := os.Stat(dest); err == nil {
				os.Chmod(p, st.Mode().Perm()) // a script replaced stays executable
			}
			if err := os.Rename(p, dest); err != nil {
				os.Remove(p)
				return nil, fileErr(err)
			}
		}
		return map[string]any{"size": r.Offset + int64(len(data)), "path": dest}, nil
	}
	return nil, badRequest("unknown file request")
}

func fileErr(err error) error {
	switch {
	case errors.Is(err, fs.ErrNotExist):
		return &opError{"not_found", shortErr(err)}
	case errors.Is(err, fs.ErrPermission):
		return &opError{"permission", shortErr(err)}
	}
	return &opError{"failed", shortErr(err)}
}

func sizeText(n int64) string {
	switch {
	case n >= 1<<30:
		return fmt.Sprintf("%.1f GB", float64(n)/(1<<30))
	case n >= 1<<20:
		return fmt.Sprintf("%.1f MB", float64(n)/(1<<20))
	case n >= 1<<10:
		return fmt.Sprintf("%.0f KB", float64(n)/(1<<10))
	}
	return fmt.Sprintf("%d bytes", n)
}
