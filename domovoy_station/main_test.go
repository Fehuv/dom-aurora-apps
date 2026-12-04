package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestForcedCommand(t *testing.T) {
	for _, profile := range []string{"health", "wakeword_config", "activation_summary", "playback_correlation"} {
		if got := profileFor("domovoy-" + profile); got != profile {
			t.Errorf("valid profile %q rejected", profile)
		}
	}
	for _, command := range []string{"", "domovoy-other", "domovoy-health; id",
		"domovoy-health\nread", "domovoy-health /etc/passwd", " /bin/sh", "domovoy-health "} {
		if got := profileFor(command); got != "" {
			t.Errorf("invalid command accepted: %q", command)
		}
	}
}

func writeFixture(t *testing.T, path, text string) {
	t.Helper()
	if err := os.WriteFile(path, []byte(text), 0600); err != nil {
		t.Fatal(err)
	}
}

func TestPinnedBinary(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "wakeword")
	writeFixture(t, path, "fixture binary")
	pin := binary{path, fmt.Sprintf("%x", sha256.Sum256([]byte("fixture binary")))}
	if !verified(pin) {
		t.Fatal("expected digest accepted")
	}
	writeFixture(t, path, "different release")
	if verified(pin) {
		t.Fatal("different release accepted")
	}
	symlink := filepath.Join(dir, "alias")
	if err := os.Symlink(path, symlink); err != nil {
		t.Fatal(err)
	}
	if _, err := fileBytes(symlink, 64); err == nil {
		t.Fatal("symlink accepted")
	}
}

func TestProcessCounts(t *testing.T) {
	proc := t.TempDir()
	w := binary{Path: "/data/test/wakeword"}
	q := binary{Path: "/data/test/quasar-bridge"}
	for pid, path := range map[string]string{"10": w.Path, "11": w.Path, "12": q.Path, "13": "/other/wakeword"} {
		entry := filepath.Join(proc, pid)
		if err := os.Mkdir(entry, 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.Symlink(path, filepath.Join(entry, "exe")); err != nil {
			t.Fatal(err)
		}
	}
	counts, err := processCounts(proc, []binary{w, q})
	if err != nil || len(counts) != 2 || counts[0] != 2 || counts[1] != 1 {
		t.Fatalf("unexpected process counts: %v, %v", counts, err)
	}
	if err := os.Remove(filepath.Join(proc, "10", "exe")); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(w.Path+" (deleted)", filepath.Join(proc, "10", "exe")); err != nil {
		t.Fatal(err)
	}
	if _, err := processCounts(proc, []binary{w}); err == nil {
		t.Fatal("reported stale executable as current")
	}
}

const stateFixture = `{
	"station":"private-station-label",
	"audio":{"channel":"vqe_0","error":"private-error"},
	"words":[{"id":"домовой","name":"private-label","enabled":true,
	          "sensitivity":-0.1,"threshold":0.7,"score":0.6,"notes":["private-note"]}],
	"hits":[{"id":2,"word":"домовой","at":"2026-12-03T08:01:00+03:00","fired":true,"error":"private-hook"},
	        {"id":1,"word":"private-word","at":"2026-12-03T08:00:00+03:00","fired":false}]
}`

func TestSummarize(t *testing.T) {
	result := summarize([]byte(stateFixture))
	data, _ := result.Data.(map[string]any)
	if result.Status != "ok" || data["recent_local_detections"] != 2 ||
		data["domovoy_detections"] != 1 || data["alice_action_planned"] != 1 ||
		data["first_at"] != "2026-12-03T05:00:00Z" || data["buffer_full"] != false {
		t.Fatalf("bad aggregate: %+v", result)
	}
	assertPrivateFieldsExcluded(t, result)
	if d := summarize([]byte(`{"hits":[]}`)); d.Status != "ok" ||
		d.Data.(map[string]any)["recent_local_detections"] != 0 {
		t.Fatal("a confirmed empty buffer was not accepted")
	}
	for _, broken := range []string{`{"hits":null}`, `{}`, "{bad",
		strings.Replace(stateFixture, `"id":1`, `"id":2`, 1),
		strings.Replace(stateFixture, `"fired":true`, `"fired":"yes"`, 1)} {
		d := summarize([]byte(broken))
		if d.Reason != "invalid_station_state" || d.Data != nil {
			t.Fatal("malformed buffer was accepted")
		}
	}
}

func assertPrivateFieldsExcluded(t *testing.T, result reply) {
	t.Helper()
	raw, err := json.Marshal(result)
	if err != nil || strings.Contains(string(raw), "private-") {
		t.Fatal("unexpected data left the station")
	}
}

func TestReadWakeword(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "settings.json")
	if got := readWakeword(dir, 1); got.Reason != "file_unavailable" {
		t.Fatalf("missing file: %+v", got)
	}
	writeFixture(t, path, "{broken")
	if got := readWakeword(dir, 1); got.Reason != "invalid_file" {
		t.Fatalf("corrupted file: %+v", got)
	}
	settings := `{"channel":"vqe_0","gain":32,"dry_run":false,"on_hit_url":"private-token",
		"words":{"домовой":{"enabled":true,"sensitivity":-0.1}}}`
	writeFixture(t, path, settings)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" || r.URL.String() != "/api/state" {
			t.Error("unexpected request to Wakeword")
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, stateFixture)
	}))
	defer server.Close()
	port := server.Listener.Addr().(*net.TCPAddr).Port
	got := readWakeword(dir, port)
	data, _ := got.Data.(map[string]any)
	threshold, _ := data["effective_threshold"].(float64)
	if got.Status != "ok" || threshold < 0.799999 || threshold > 0.800001 ||
		data["configured_gain"] != 32.0 || data["current_score"] != 0.6 {
		t.Fatalf("unexpected settings view: %+v", got)
	}
	assertPrivateFieldsExcluded(t, got)
	writeFixture(t, path, strings.Replace(settings, "-0.1", "0.1", 1))
	if got := readWakeword(dir, port); got.Reason != "settings_state_mismatch" {
		t.Fatalf("runtime/disk mismatch: %+v", got)
	}
}

func TestReadStateNoRedirectAndSizeBound(t *testing.T) {
	oversized := false
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/state" {
			t.Error("followed a redirect")
		}
		if !oversized {
			http.Redirect(w, r, "/api/stream", http.StatusFound)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprint(w, strings.Repeat("x", maxState+1))
	}))
	defer server.Close()
	port := server.Listener.Addr().(*net.TCPAddr).Port
	if _, got := readState(port); got.Reason != "state_unavailable" {
		t.Fatalf("redirect: %+v", got)
	}
	oversized = true
	if _, got := readState(port); got.Reason != "invalid_station_state" {
		t.Fatalf("oversized: %+v", got)
	}
}
