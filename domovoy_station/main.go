// The station-side SSH forced command. It accepts exactly one of four profiles.
package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	configPath     = "/data/opt/domovoy-diagnostics/probe.json"
	wordID         = "домовой"
	wakeword       = "0.4.1"
	quasarBridge   = "0.8.2"
	maxState       = 64 * 1024
	maxExecutable  = 64 * 1024 * 1024
	recentCapacity = 20
)

type binary struct {
	Path   string `json:"path"`
	SHA256 string `json:"sha256"`
}

type config struct {
	Wakeword     binary `json:"wakeword"`
	QuasarBridge binary `json:"quasar_bridge"`
	WakewordData string `json:"wakeword_data"`
	WakewordPort int    `json:"wakeword_port"`
}

type reply struct {
	SchemaVersion int    `json:"schema_version"`
	Profile       string `json:"profile"`
	Status        string `json:"status"`
	CheckedAt     string `json:"checked_at"`
	Reason        string `json:"reason,omitempty"`
	Data          any    `json:"data,omitempty"`
}

func stamp(t time.Time) string { return t.UTC().Format("2006-01-02T15:04:05Z") }

func profileFor(command string) string {
	switch command {
	case "domovoy-health":
		return "health"
	case "domovoy-wakeword_config":
		return "wakeword_config"
	case "domovoy-activation_summary":
		return "activation_summary"
	case "domovoy-playback_correlation":
		return "playback_correlation"
	default:
		return ""
	}
}

func main() {
	profile := profileFor(os.Getenv("SSH_ORIGINAL_COMMAND"))
	if profile == "" || len(os.Args) != 1 {
		os.Exit(2)
	}
	result := run(profile)
	result.SchemaVersion, result.Profile, result.CheckedAt = 1, profile, stamp(time.Now())
	if json.NewEncoder(os.Stdout).Encode(result) != nil {
		os.Exit(1)
	}
}

func failure(status, reason string) reply { return reply{Status: status, Reason: reason} }

func run(profile string) reply {
	configuration, err := readConfig(configPath)
	if errors.Is(err, os.ErrNotExist) {
		return failure("unavailable", "station_not_configured")
	}
	if err != nil {
		return failure("error", "invalid_station_config")
	}
	paths := []binary{configuration.Wakeword}
	if profile == "health" || profile == "playback_correlation" {
		paths = append(paths, configuration.QuasarBridge)
	}
	for _, file := range paths {
		if !verified(file) {
			return failure("unsupported", "unverified_release")
		}
	}
	if profile == "playback_correlation" {
		return failure("unsupported", "no_correlation_source")
	}
	counts, err := processCounts("/proc", paths)
	if err != nil {
		return failure("unavailable", "process_unavailable")
	}
	if profile == "health" {
		_, offset := time.Now().Zone()
		return reply{Status: "ok", Data: map[string]any{
			"wakeword_version": wakeword, "quasar_bridge_version": quasarBridge,
			"wakeword_processes": counts[0], "quasar_bridge_processes": counts[1],
			"station_utc_offset_seconds": offset,
		}}
	}
	if counts[0] == 0 {
		return failure("unavailable", "process_unavailable")
	}
	if counts[0] != 1 {
		return failure("error", "ambiguous_process")
	}
	if profile == "wakeword_config" {
		return readWakeword(configuration.WakewordData, configuration.WakewordPort)
	}
	return activationSummary(configuration.WakewordPort)
}

func stationPath(path string) bool {
	return strings.HasPrefix(path, "/data/") && filepath.Clean(path) == path &&
		!strings.ContainsAny(path, "\x00\n\r")
}

func readConfig(path string) (config, error) {
	var c config
	raw, err := fileBytes(path, 4096)
	if err != nil {
		return c, err
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(&c); err != nil {
		return c, err
	}
	if d.Decode(new(any)) != io.EOF || !stationPath(c.WakewordData) ||
		c.Wakeword.Path == c.QuasarBridge.Path || c.WakewordPort < 1 || c.WakewordPort > 65535 {
		return c, errors.New("invalid probe config")
	}
	for _, b := range []binary{c.Wakeword, c.QuasarBridge} {
		decoded, err := hex.DecodeString(b.SHA256)
		if !stationPath(b.Path) || err != nil || len(decoded) != sha256.Size ||
			strings.ToLower(b.SHA256) != b.SHA256 {
			return c, errors.New("invalid executable pin")
		}
	}
	return c, nil
}

func openRegular(path string) (*os.File, error) {
	real, err := filepath.EvalSymlinks(path)
	if err != nil {
		return nil, err
	}
	if real != path {
		return nil, errors.New("unexpected symlink")
	}
	fd, err := syscall.Open(path, syscall.O_RDONLY|syscall.O_CLOEXEC|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil, err
	}
	f := os.NewFile(uintptr(fd), path)
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() {
		f.Close()
		return nil, errors.New("not a regular file")
	}
	return f, nil
}

func bounded(r io.Reader, limit int64) ([]byte, error) {
	buf, err := io.ReadAll(io.LimitReader(r, limit+1))
	if err != nil || int64(len(buf)) > limit {
		return nil, errors.New("unreadable or oversized input")
	}
	return buf, nil
}

func fileBytes(path string, limit int64) ([]byte, error) {
	f, err := openRegular(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	return bounded(f, limit)
}

func verified(b binary) bool {
	f, err := openRegular(b.Path)
	if err != nil {
		return false
	}
	defer f.Close()
	digest := sha256.New()
	n, err := io.Copy(digest, io.LimitReader(f, maxExecutable+1))
	return err == nil && n <= maxExecutable && hex.EncodeToString(digest.Sum(nil)) == b.SHA256
}

func processCounts(proc string, binaries []binary) ([]int, error) {
	entries, err := os.ReadDir(proc)
	if err != nil {
		return nil, err
	}
	counts := make([]int, len(binaries))
	for _, entry := range entries {
		if _, err := strconv.ParseUint(entry.Name(), 10, 32); err != nil || !entry.IsDir() {
			continue
		}
		path, err := os.Readlink(filepath.Join(proc, entry.Name(), "exe"))
		if errors.Is(err, os.ErrNotExist) {
			continue // kernel thread or exited between the two reads
		}
		if err != nil {
			return nil, err // incomplete visibility cannot establish a zero count
		}
		for i, b := range binaries {
			if path == b.Path+" (deleted)" {
				return nil, errors.New("unverified old process")
			}
			if path == b.Path {
				counts[i]++
			}
		}
	}
	return counts, nil
}

func readWakeword(dir string, port int) reply {
	var settings struct {
		Channel *string  `json:"channel"`
		Gain    *float64 `json:"gain"`
		DryRun  *bool    `json:"dry_run"`
		Words   map[string]struct {
			Enabled     *bool    `json:"enabled"`
			Sensitivity *float64 `json:"sensitivity"`
		} `json:"words"`
	}
	raw, err := fileBytes(filepath.Join(dir, "settings.json"), maxState)
	if errors.Is(err, os.ErrNotExist) {
		return failure("unavailable", "file_unavailable")
	}
	if err != nil || json.Unmarshal(raw, &settings) != nil {
		return failure("error", "invalid_file")
	}
	word, ok := settings.Words[wordID]
	if !ok || word.Enabled == nil || word.Sensitivity == nil ||
		settings.Channel == nil || settings.Gain == nil || settings.DryRun == nil ||
		*word.Sensitivity < -0.3 || *word.Sensitivity > 0.3 ||
		*settings.Gain < 0 || *settings.Gain > 65536 {
		return failure("error", "invalid_file")
	}
	switch *settings.Channel {
	case "vqe_0", "vqe_1", "raw":
	default:
		return failure("unsupported", "unexpected_channel")
	}
	raw, problem := readState(port)
	if problem.Status != "" {
		return problem
	}
	var state struct {
		Audio struct {
			Channel string `json:"channel"`
		} `json:"audio"`
		Words []struct {
			ID          string   `json:"id"`
			Enabled     *bool    `json:"enabled"`
			Sensitivity *float64 `json:"sensitivity"`
			Threshold   *float64 `json:"threshold"`
			Score       *float64 `json:"score"`
		} `json:"words"`
	}
	if json.Unmarshal(raw, &state) != nil || state.Audio.Channel == "" || state.Words == nil {
		return failure("error", "invalid_station_state")
	}
	var result reply
	for _, current := range state.Words {
		if current.ID != wordID {
			continue
		}
		if result.Status != "" || current.Enabled == nil || current.Sensitivity == nil ||
			current.Threshold == nil || current.Score == nil || *current.Threshold < 0 ||
			*current.Threshold > 1 || *current.Score < 0 || *current.Score > 1 {
			return failure("error", "invalid_station_state")
		}
		if state.Audio.Channel != *settings.Channel || *current.Enabled != *word.Enabled ||
			*current.Sensitivity != *word.Sensitivity {
			return failure("unavailable", "settings_state_mismatch")
		}
		result = reply{Status: "ok", Data: map[string]any{
			"source": "wakeword_state_and_settings", "wakeword_version": wakeword,
			"enabled": *current.Enabled, "configured_dry_run": *settings.DryRun,
			"channel": state.Audio.Channel, "configured_gain": *settings.Gain,
			"sensitivity":     *current.Sensitivity,
			"model_threshold": *current.Threshold, "current_score": *current.Score,
			"effective_threshold": min(0.99, max(0.05, *current.Threshold-*current.Sensitivity)),
		}}
	}
	if result.Status == "" {
		return failure("unavailable", "settings_state_mismatch")
	}
	return result
}

func readState(port int) ([]byte, reply) {
	client := &http.Client{
		Timeout:       2 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		Transport: &http.Transport{
			DisableKeepAlives: true,
			DialContext:       (&net.Dialer{Timeout: time.Second}).DialContext,
		},
	}
	res, err := client.Get(fmt.Sprintf("http://127.0.0.1:%d/api/state", port))
	if err != nil {
		return nil, failure("unavailable", "state_unavailable")
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return nil, failure("unavailable", "state_unavailable")
	}
	contentType, _, _ := mime.ParseMediaType(res.Header.Get("Content-Type"))
	raw, err := bounded(res.Body, maxState)
	if err != nil || contentType != "application/json" {
		return nil, failure("error", "invalid_station_state")
	}
	return raw, reply{}
}

func activationSummary(port int) reply {
	raw, problem := readState(port)
	if problem.Status != "" {
		return problem
	}
	return summarize(raw)
}

func summarize(raw []byte) reply {
	var state struct {
		Hits *[]struct {
			ID    int       `json:"id"`
			Word  string    `json:"word"`
			Fired *bool     `json:"fired"`
			At    time.Time `json:"at"`
		} `json:"hits"`
	}
	if err := json.Unmarshal(raw, &state); err != nil || state.Hits == nil ||
		len(*state.Hits) > recentCapacity {
		return failure("error", "invalid_station_state")
	}
	hits := *state.Hits
	planned, domovoy := 0, 0
	var firstAt, lastAt any
	for i, hit := range hits {
		if hit.ID < 1 || hit.Word == "" || hit.Fired == nil || hit.At.IsZero() ||
			(i > 0 && (hits[i-1].ID-hit.ID != 1 || hits[i-1].At.Before(hit.At))) {
			return failure("error", "invalid_station_state")
		}
		if *hit.Fired {
			planned++
		}
		if hit.Word == wordID {
			domovoy++
		}
	}
	if len(hits) > 0 {
		firstAt, lastAt = stamp(hits[len(hits)-1].At), stamp(hits[0].At)
	}
	return reply{Status: "ok", Data: map[string]any{
		"source": "wakeword_recent_buffer", "wakeword_version": wakeword,
		"recent_local_detections": len(hits), "domovoy_detections": domovoy,
		"alice_action_planned": planned, "buffer_full": len(hits) == recentCapacity,
		"first_at": firstAt, "last_at": lastAt,
	}}
}
