package executor

import (
	"net/http"
	"strconv"
	"strings"
	"time"
)

func parseCodexRetryAfterHeader(raw string, now time.Time) *time.Duration {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return nil
	}
	const maxRetryAfterSeconds = int64(1<<63-1) / int64(time.Second)
	deltaSeconds := true
	for _, digit := range raw {
		if digit < '0' || digit > '9' {
			deltaSeconds = false
			break
		}
	}
	if deltaSeconds {
		if seconds, err := strconv.ParseInt(raw, 10, 64); err == nil && seconds > 0 && seconds <= maxRetryAfterSeconds {
			delay := time.Duration(seconds) * time.Second
			return &delay
		}
	}
	if resetAt, err := http.ParseTime(raw); err == nil {
		if delay := resetAt.Sub(now); delay > 0 {
			return &delay
		}
	}
	return nil
}
