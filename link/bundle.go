package main

// Bundles of the Compute function, sent once: the files of a render are kept by content (their SHA-256) in
// workDir()/store, so the next render of the same project only sends what changed.
//   blobs_have   {hashes}                          -> {missing}: the hashes this computer does not have yet
//   bundle_build {job, path?, dir, files{rel:sha}} -> {files, bytes}: unpacks path (a .tar.gz of the missing files,
//                named by their hash, in the job folder) into the store, checks every hash, then fills <job>/<dir> with
//                the files (hard links to the store, else copies) and removes the archive.
// The store keeps at most storeMax bytes, the least recently used files go first. Job folders older than a day (a
// render whose connection was lost before job_clean) are removed when Harness Link starts.

import (
	"archive/tar"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

const (
	storeMax     = 1 << 30 // bytes kept for the next renders
	bundleMax    = 2 << 30 // bytes of one bundle
	bundleFiles  = 20000
	staleJobAge  = 24 * time.Hour
	storeTmpName = "tmp"
)

var (
	hashRe  = regexp.MustCompile(`^[0-9a-f]{64}$`)
	storeMu sync.Mutex
)

func storeDir() string { return filepath.Join(workDir(), "store") }

func blobPath(sha string) string { return filepath.Join(storeDir(), sha) }

func (a *agent) blobsHave(r request) (map[string]any, error) {
	if len(r.Hashes) > bundleFiles {
		return nil, badRequest("hashes: at most %d", bundleFiles)
	}
	missing := []string{}
	for _, h := range r.Hashes {
		if !hashRe.MatchString(h) {
			return nil, badRequest("hashes: SHA-256 in lowercase hex")
		}
		if fi, err := os.Stat(blobPath(h)); err != nil || !fi.Mode().IsRegular() {
			missing = append(missing, h)
		}
	}
	return map[string]any{"missing": missing}, nil
}

func (a *agent) bundleBuild(r request) (map[string]any, error) {
	if len(r.Files) == 0 || len(r.Files) > bundleFiles {
		return nil, badRequest("files: the files of the bundle (at most %d)", bundleFiles)
	}
	dir := strings.Trim(strings.ReplaceAll(r.Dir, `\`, "/"), "/")
	if dir == "" || jobFileRefused(dir) {
		return nil, badRequest("dir: a folder name of the job")
	}
	for rel, sha := range r.Files {
		if !hashRe.MatchString(sha) {
			return nil, badRequest("files: SHA-256 in lowercase hex")
		}
		if rel == "" || jobFileRefused(rel) {
			return nil, badRequest("files: no hidden file, package.json, node_modules or remotion.config (%s)",
				shortText(rel, 60))
		}
	}
	storeMu.Lock()
	defer storeMu.Unlock()
	if r.Path != "" {
		arc, err := inJob(r.Job, r.Path)
		if err != nil {
			return nil, err
		}
		err = unpackBlobs(arc)
		_ = os.Remove(arc)
		if err != nil {
			return nil, err
		}
	}
	now := time.Now()
	var total int64
	rels := make([]string, 0, len(r.Files))
	for rel := range r.Files {
		rels = append(rels, rel)
	}
	sort.Strings(rels)
	for _, rel := range rels {
		sha := r.Files[rel]
		dst, err := inJob(r.Job, dir+"/"+rel)
		if err != nil {
			return nil, err
		}
		src := blobPath(sha)
		fi, err := os.Stat(src)
		if err != nil {
			return nil, &opError{"missing", "a file of the bundle is not on this computer: send it again"}
		}
		if total += fi.Size(); total > bundleMax {
			return nil, badRequest("the bundle is larger than 2 GB")
		}
		_ = os.Chtimes(src, now, now) // recently used: kept by prune
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return nil, fileErr(err)
		}
		_ = os.Remove(dst)
		if err := os.Link(src, dst); err != nil {
			if err := copyFile(src, dst); err != nil {
				return nil, fileErr(err)
			}
		}
	}
	pruneStore(storeMax)
	return map[string]any{"files": len(rels), "bytes": total}, nil
}

// unpackBlobs stores the files of a .tar.gz named by their SHA-256, each checked against its name.
func unpackBlobs(arc string) error {
	f, err := os.Open(arc)
	if err != nil {
		return fileErr(err)
	}
	defer f.Close()
	gz, err := gzip.NewReader(f)
	if err != nil {
		return badRequest("the archive is not a .tar.gz")
	}
	defer gz.Close()
	tmp := filepath.Join(storeDir(), storeTmpName)
	if err := os.MkdirAll(tmp, 0o755); err != nil {
		return fileErr(err)
	}
	tr := tar.NewReader(gz)
	var total int64
	for n := 0; ; n++ {
		h, err := tr.Next()
		if errors.Is(err, io.EOF) {
			return nil
		}
		if err != nil {
			return badRequest("the archive is damaged: %s", shortErr(err))
		}
		if n >= bundleFiles {
			return badRequest("the archive holds more than %d files", bundleFiles)
		}
		if h.Typeflag != tar.TypeReg || !hashRe.MatchString(h.Name) {
			return badRequest("the archive holds something else than files named by their SHA-256")
		}
		if total += h.Size; h.Size < 0 || total > bundleMax {
			return badRequest("the archive is larger than 2 GB")
		}
		if err := storeBlob(tmp, h.Name, tr); err != nil {
			return err
		}
	}
}

func storeBlob(tmp, sha string, r io.Reader) error {
	t, err := os.CreateTemp(tmp, "blob-*")
	if err != nil {
		return fileErr(err)
	}
	defer os.Remove(t.Name())
	sum := sha256.New()
	_, err = io.Copy(io.MultiWriter(t, sum), r)
	if cerr := t.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return fileErr(err)
	}
	if hex.EncodeToString(sum.Sum(nil)) != sha {
		return badRequest("a file of the archive does not match its SHA-256")
	}
	if err := os.Chmod(t.Name(), 0o644); err != nil {
		return fileErr(err)
	}
	if err := os.Rename(t.Name(), blobPath(sha)); err != nil {
		return fileErr(err)
	}
	return nil
}

func copyFile(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o644)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}

// pruneStore removes the least recently used files of the store above max bytes.
func pruneStore(max int64) {
	ents, err := os.ReadDir(storeDir())
	if err != nil {
		return
	}
	type blob struct {
		p    string
		size int64
		at   time.Time
	}
	var blobs []blob
	var total int64
	for _, e := range ents {
		if !hashRe.MatchString(e.Name()) {
			continue
		}
		if fi, err := e.Info(); err == nil && fi.Mode().IsRegular() {
			blobs = append(blobs, blob{filepath.Join(storeDir(), e.Name()), fi.Size(), fi.ModTime()})
			total += fi.Size()
		}
	}
	sort.Slice(blobs, func(i, j int) bool { return blobs[i].at.Before(blobs[j].at) })
	for _, b := range blobs {
		if total <= max {
			return
		}
		if os.Remove(b.p) == nil {
			total -= b.size
		}
	}
}

// sweepWork removes the job folders older than a day and the unfinished files of the store (at start).
func sweepWork() int {
	_ = os.RemoveAll(filepath.Join(storeDir(), storeTmpName))
	jobs := filepath.Join(workDir(), "jobs")
	ents, err := os.ReadDir(jobs)
	if err != nil {
		return 0
	}
	n := 0
	cut := time.Now().Add(-staleJobAge)
	for _, e := range ents {
		if !e.IsDir() || e.Name() == "node_modules" { // package.json and the shared Chrome of Remotion stay
			continue
		}
		p := filepath.Join(jobs, e.Name())
		if newest(p).Before(cut) && os.RemoveAll(p) == nil {
			n++
		}
	}
	return n
}

// newest is the latest modification time of the folders inside p (p included): files are hard links to the store,
// whose time moves with every render that uses them.
func newest(p string) time.Time {
	var t time.Time
	_ = filepath.WalkDir(p, func(_ string, d fs.DirEntry, err error) error {
		if err != nil || !d.IsDir() {
			return nil
		}
		if fi, err := d.Info(); err == nil && fi.ModTime().After(t) {
			t = fi.ModTime()
		}
		return nil
	})
	return t
}
