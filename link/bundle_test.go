package main

import (
	"archive/tar"
	"bytes"
	"compress/gzip"
	"crypto/sha256"
	"encoding/hex"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func shaOf(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

func tgz(t *testing.T, files map[string][]byte, typ byte) []byte {
	t.Helper()
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	tw := tar.NewWriter(gz)
	for name, b := range files {
		h := &tar.Header{Name: name, Mode: 0o644, Size: int64(len(b)), Typeflag: typ}
		if typ == tar.TypeSymlink {
			h.Size, h.Linkname = 0, "/etc/passwd"
		}
		if err := tw.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		if typ == tar.TypeReg {
			tw.Write(b)
		}
	}
	tw.Close()
	gz.Close()
	return buf.Bytes()
}

func bundleAgent(t *testing.T) *agent {
	t.Helper()
	t.Setenv("HARNESS_LINK_WORK_DIR", t.TempDir())
	a := newAgent(&Config{Server: "https://a.example.com"}, newFakeBackend(), testLog)
	a.fn = newFunctions(t.TempDir(), "https://a.example.com")
	return a
}

func putArchive(t *testing.T, job string, data []byte) {
	t.Helper()
	p, err := inJob(job, "blobs.tar.gz")
	if err != nil {
		t.Fatal(err)
	}
	os.MkdirAll(filepath.Dir(p), 0o755)
	if err := os.WriteFile(p, data, 0o644); err != nil {
		t.Fatal(err)
	}
}

func TestBundleSentOnceThenReused(t *testing.T) {
	a := bundleAgent(t)
	html, js := []byte("<html></html>"), []byte("console.log(1)")
	files := map[string]string{"index.html": shaOf(html), "a/b.bundle.js": shaOf(js)}
	r, err := a.blobsHave(request{Hashes: []string{shaOf(html), shaOf(js)}})
	if err != nil || len(r["missing"].([]string)) != 2 {
		t.Fatalf("have: %v %v", r, err)
	}
	putArchive(t, "j1", tgz(t, map[string][]byte{shaOf(html): html, shaOf(js): js}, tar.TypeReg))
	if _, err := a.bundleBuild(request{Job: "j1", Path: "blobs.tar.gz", Dir: "bundle", Files: files}); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(filepath.Join(workDir(), "jobs", "j1", "bundle", "a", "b.bundle.js"))
	if !bytes.Equal(got, js) {
		t.Fatalf("bundle file %q", got)
	}
	if _, err := os.Stat(filepath.Join(workDir(), "jobs", "j1", "blobs.tar.gz")); !os.IsNotExist(err) {
		t.Fatal("the archive stays")
	}
	// the next render of the same project sends nothing
	r, _ = a.blobsHave(request{Hashes: []string{shaOf(html), shaOf(js)}})
	if len(r["missing"].([]string)) != 0 {
		t.Fatalf("missing again: %v", r)
	}
	if _, err := a.bundleBuild(request{Job: "j2", Dir: "bundle", Files: files}); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(workDir(), "jobs", "j2", "bundle", "index.html")); !bytes.Equal(got, html) {
		t.Fatalf("second bundle %q", got)
	}
}

func TestBundleRefusesBadArchivesAndNames(t *testing.T) {
	a := bundleAgent(t)
	b := []byte("x")
	// a file whose content does not match its name
	putArchive(t, "j", tgz(t, map[string][]byte{shaOf([]byte("y")): b}, tar.TypeReg))
	if _, err := a.bundleBuild(request{Job: "j", Path: "blobs.tar.gz", Dir: "bundle",
		Files: map[string]string{"x.js": shaOf(b)}}); err == nil {
		t.Fatal("mismatched hash accepted")
	}
	// a link in the archive
	putArchive(t, "j", tgz(t, map[string][]byte{shaOf(b): nil}, tar.TypeSymlink))
	if _, err := a.bundleBuild(request{Job: "j", Path: "blobs.tar.gz", Dir: "bundle",
		Files: map[string]string{"x.js": shaOf(b)}}); err == nil {
		t.Fatal("link accepted")
	}
	// names that leave the job folder or that Node would read
	for _, rel := range []string{"../x.js", "package.json", ".env", "node_modules/a.js", "remotion.config.js"} {
		if _, err := a.bundleBuild(request{Job: "j", Dir: "bundle", Files: map[string]string{rel: shaOf(b)}}); err == nil {
			t.Errorf("%s accepted", rel)
		}
	}
	if _, err := a.bundleBuild(request{Job: "j", Dir: "..", Files: map[string]string{"x.js": shaOf(b)}}); err == nil {
		t.Error("dir .. accepted")
	}
	// a file the computer never received
	if _, err := a.bundleBuild(request{Job: "j", Dir: "bundle", Files: map[string]string{"x.js": shaOf(b)}}); err == nil {
		t.Error("missing file accepted")
	}
}

func TestPruneAndSweep(t *testing.T) {
	t.Setenv("HARNESS_LINK_WORK_DIR", t.TempDir())
	os.MkdirAll(storeDir(), 0o755)
	old := time.Now().Add(-time.Hour)
	for i, b := range [][]byte{[]byte("aaaa"), []byte("bbbb"), []byte("cccc")} {
		p := blobPath(shaOf(b))
		os.WriteFile(p, b, 0o644)
		at := old.Add(time.Duration(i) * time.Minute)
		os.Chtimes(p, at, at)
	}
	pruneStore(8)
	if _, err := os.Stat(blobPath(shaOf([]byte("aaaa")))); !os.IsNotExist(err) {
		t.Error("the oldest file stays")
	}
	if _, err := os.Stat(blobPath(shaOf([]byte("cccc")))); err != nil {
		t.Error("the newest file went")
	}
	if err := sharedBrowserHome(); err != nil {
		t.Fatal(err)
	}
	chrome := filepath.Join(workDir(), "jobs", "node_modules", ".remotion")
	os.MkdirAll(chrome, 0o755)
	stale, fresh := filepath.Join(workDir(), "jobs", "rold"), filepath.Join(workDir(), "jobs", "rnew")
	os.MkdirAll(filepath.Join(stale, "bundle"), 0o755)
	os.MkdirAll(fresh, 0o755)
	day := time.Now().Add(-25 * time.Hour)
	os.Chtimes(filepath.Join(stale, "bundle"), day, day)
	os.Chtimes(stale, day, day)
	if n := sweepWork(); n != 1 {
		t.Fatalf("swept %d", n)
	}
	if _, err := os.Stat(fresh); err != nil {
		t.Error("a recent job went")
	}
	day = time.Now().Add(-48 * time.Hour)
	os.Chtimes(chrome, day, day)
	os.Chtimes(filepath.Dir(chrome), day, day)
	sweepWork()
	if _, err := os.Stat(chrome); err != nil {
		t.Error("the shared Chrome of Remotion went")
	}
	if _, err := os.Stat(filepath.Join(workDir(), "jobs", "package.json")); err != nil {
		t.Error("package.json went")
	}
	for _, j := range []string{"node_modules", "public"} {
		if _, err := jobDir(j); err == nil {
			t.Errorf("job %s accepted", j)
		}
	}
}
