// Package quota owns provider quota parsing and merge policy independently of
// the shared SQLite adapter and request transport.
package quota

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"regexp"
	"strconv"
	"strings"
	"time"
)

const (
	// CacheParserVersion is the shared version of normalized quota cache
	// records. Provider-specific parser versions may diverge from it later.
	CacheParserVersion = 7
	XAIParserVersion   = CacheParserVersion
)

type XAIObservation struct {
	RegistrationEpoch uint64
	FileName          string
	AuthIndex         string
	Subject           string
	Email             string
	AccessToken       string
	Label             string
	Model             string
	Status            int
	Header            http.Header
	Body              []byte
	ObservedAt        time.Time
}

type CacheMutation struct {
	ID                  string
	Provider            string
	FileName            string
	AuthIndex           string
	IdentityFingerprint string
	Data                json.RawMessage
	CachedAt            int64
	ObservedAt          int64
	AccessedAt          int64
	Version             int
}

var (
	xaiExhaustionPattern     = regexp.MustCompile(`(?i)subscription:free-usage-exhausted|used all the included free usage`)
	xaiFreeQuotaUsagePattern = regexp.MustCompile(`(?i)tokens\s*\(actual/limit\)\s*:\s*([0-9]+)\s*/\s*([0-9]+)`)
	xaiFreeQuotaModelPattern = regexp.MustCompile(`(?i)for\s+model\s+([a-z0-9._-]+)`)
)

func BuildXAIMutation(observation XAIObservation) (CacheMutation, bool, error) {
	fileName := strings.TrimSpace(observation.FileName)
	if fileName == "" {
		return CacheMutation{}, false, nil
	}
	observedAt := observation.ObservedAt
	if observedAt.IsZero() {
		observedAt = time.Now()
	}
	freeQuota := XAIQuotaSnapshot(observation.Status, observation.Header, observation.Body, observation.Model, observedAt)
	if freeQuota == nil {
		return CacheMutation{}, false, nil
	}
	now := observedAt.UnixMilli()
	raw, err := json.Marshal(map[string]any{
		"status": "success", "schemaVersion": 2, "parserVersion": XAIParserVersion,
		"cachedAt": now, "billing": map[string]any{"freeQuota": freeQuota},
	})
	if err != nil {
		return CacheMutation{}, false, err
	}
	return CacheMutation{
		ID: "xai:" + fileName, Provider: "xai", FileName: fileName,
		AuthIndex:           strings.TrimSpace(observation.AuthIndex),
		IdentityFingerprint: XAIQuotaIdentityFingerprint(fileName, observation.Subject, observation.Email, observation.AccessToken),
		Data:                raw, CachedAt: now, ObservedAt: now, AccessedAt: now, Version: 2,
	}, true, nil
}

// XAIQuotaIdentityFingerprint binds all cache writers to the stable xAI
// subject. Display names and auth indexes are mutable and are not identities.
// Older filename/email/label fingerprints intentionally do not match this
// version. Without a stable subject/email, an exact credential hash allows
// API-key accounts to cache safely; credential rotation then starts fresh.
func XAIQuotaIdentityFingerprint(fileName, subject, email, accessToken string) string {
	subject = strings.TrimSpace(subject)
	if subject == "" {
		parts := strings.Split(strings.TrimSpace(accessToken), ".")
		if len(parts) >= 2 {
			payload, err := base64.RawURLEncoding.DecodeString(parts[1])
			if err == nil {
				var claims map[string]any
				if json.Unmarshal(payload, &claims) == nil {
					subject, _ = claims["sub"].(string)
					subject = strings.TrimSpace(subject)
				}
			}
		}
	}
	kind, identity := "subject", subject
	if identity == "" {
		kind, identity = "email", strings.ToLower(strings.TrimSpace(email))
	}
	if identity == "" {
		kind, identity = "credential", strings.TrimSpace(accessToken)
	}
	if identity == "" || strings.TrimSpace(fileName) == "" {
		return ""
	}
	raw, _ := json.Marshal([]string{"xai", strings.ToLower(strings.TrimSpace(fileName)), kind, identity})
	fingerprint := sha256.Sum256(raw)
	return "xai:v2:" + hex.EncodeToString(fingerprint[:])
}

// XAIQuotaAuthIdentity is shared by request, inspection and runtime-fence
// writers, including uploaded credentials whose email exists only in id_token.
func XAIQuotaAuthIdentity(metadata map[string]any, attributes map[string]string) (subject, email, credential string) {
	first := func(keys ...string) string {
		for _, key := range keys {
			if value, ok := metadata[key].(string); ok && strings.TrimSpace(value) != "" {
				return strings.TrimSpace(value)
			}
			if value := strings.TrimSpace(attributes[key]); value != "" {
				return value
			}
		}
		return ""
	}
	subject = first("subject", "sub", "user_id", "userId")
	email = first("email")
	if email == "" {
		claims, _ := metadata["id_token"].(map[string]any)
		if token, ok := metadata["id_token"].(string); ok {
			if json.Unmarshal([]byte(strings.TrimSpace(token)), &claims) != nil {
				parts := strings.Split(strings.TrimSpace(token), ".")
				if len(parts) >= 2 {
					if payload, err := base64.RawURLEncoding.DecodeString(parts[1]); err == nil {
						_ = json.Unmarshal(payload, &claims)
					}
				}
			}
		}
		email, _ = claims["email"].(string)
		email = strings.TrimSpace(email)
	}
	return subject, email, XAIQuotaCredential(metadata, attributes)
}

// XAIQuotaCredential mirrors xAI's API-key precedence and handles the access
// token aliases used by auth-file inspection. Every quota writer uses it so a
// config API key and an OAuth credential receive the same identity binding.
func XAIQuotaCredential(metadata map[string]any, attributes map[string]string) string {
	if value := strings.TrimSpace(attributes["api_key"]); value != "" {
		return value
	}
	for _, key := range []string{"access_token", "accessToken", "api_key"} {
		if value, ok := metadata[key].(string); ok && strings.TrimSpace(value) != "" {
			return strings.TrimSpace(value)
		}
		if value := strings.TrimSpace(attributes[key]); value != "" {
			return value
		}
	}
	return ""
}

func MergeXAIState(existing, incoming map[string]any) map[string]any {
	merged := cloneMap(existing)
	for key, value := range incoming {
		merged[key] = value
	}
	existingBilling, _ := existing["billing"].(map[string]any)
	incomingBilling, _ := incoming["billing"].(map[string]any)
	if existingBilling == nil && incomingBilling == nil {
		return merged
	}
	billing := cloneMap(existingBilling)
	for key, value := range incomingBilling {
		billing[key] = value
	}
	existingFree, _ := existingBilling["freeQuota"].(map[string]any)
	incomingFree, _ := incomingBilling["freeQuota"].(map[string]any)
	if existingFree != nil && (incomingFree == nil || observedAt(existingFree) > observedAt(incomingFree)) {
		billing["freeQuota"] = existingFree
	}
	merged["billing"] = billing
	return merged
}

func XAIHeadersStatus(status int) bool {
	return status == http.StatusSwitchingProtocols || (status >= 200 && status < 300)
}

func XAIRateLimitSnapshot(header http.Header, model string, observed time.Time) map[string]any {
	limitTokens, okLimit := headerInt64(header, "x-ratelimit-limit-tokens")
	remainingTokens, okRemaining := headerInt64(header, "x-ratelimit-remaining-tokens")
	if !okLimit || !okRemaining || limitTokens <= 0 {
		return nil
	}
	if remainingTokens > limitTokens {
		remainingTokens = limitTokens
	}
	snapshot := map[string]any{
		"source": "rate_limit_headers", "windowKind": "rolling_24h",
		"usedTokens": limitTokens - remainingTokens, "limitTokens": limitTokens,
		"remainingTokens": remainingTokens, "observedAt": observed.UnixMilli(),
		"exhausted": remainingTokens == 0,
	}
	if value, ok := headerInt64(header, "x-ratelimit-limit-requests"); ok {
		snapshot["limitRequests"] = value
	}
	if value, ok := headerInt64(header, "x-ratelimit-remaining-requests"); ok {
		snapshot["remainingRequests"] = value
	}
	if model = strings.TrimSpace(model); model != "" {
		snapshot["model"] = model
	}
	return snapshot
}

func XAIQuotaSnapshot(status int, header http.Header, body []byte, fallbackModel string, observed time.Time) map[string]any {
	message, model := xaiExhaustionDiagnostic(status, body)
	if message == "" {
		if XAIHeadersStatus(status) {
			return XAIRateLimitSnapshot(header, fallbackModel, observed)
		}
		return nil
	}
	snapshot := map[string]any{
		"source": "free_usage_exhausted", "windowKind": "rolling_24h",
		"observedAt": observed.UnixMilli(), "exhausted": true,
	}
	if matches := xaiFreeQuotaUsagePattern.FindStringSubmatch(message); len(matches) == 3 {
		used, usedErr := strconv.ParseInt(matches[1], 10, 64)
		limit, limitErr := strconv.ParseInt(matches[2], 10, 64)
		if usedErr == nil && limitErr == nil && limit > 0 {
			snapshot["usedTokens"] = used
			snapshot["limitTokens"] = limit
			snapshot["remainingTokens"] = int64(0)
		}
	}
	if model == "" {
		if matches := xaiFreeQuotaModelPattern.FindStringSubmatch(message); len(matches) == 2 {
			model = matches[1]
		}
	}
	if model == "" {
		model = strings.TrimSpace(fallbackModel)
	}
	model = strings.TrimRight(model, ".,;:!?\"'()[]{}")
	if model != "" {
		snapshot["model"] = model
	}
	return snapshot
}

func XAIFreeQuotaExhausted(status int, body []byte) bool {
	message, _ := xaiExhaustionDiagnostic(status, body)
	return message != ""
}

// Only the provider's diagnostic can supply quota usage. Successful model
// output can quote the same message, even earlier in the same Responses stream.
func xaiExhaustionDiagnostic(status int, body []byte) (string, string) {
	if !xaiExhaustionPattern.Match(body) && !bytes.Contains(body, []byte(`\u`)) {
		return "", ""
	}
	body = bytes.TrimSpace(body)
	httpError := status >= 400 && status < 600
	if body[0] == '{' {
		return xaiJSONExhaustion(body, httpError)
	}
	if body[0] == '"' {
		var message string
		if httpError && json.Unmarshal(body, &message) == nil && xaiExhaustionPattern.MatchString(message) {
			return message, ""
		}
		return "", ""
	}
	if bytes.HasPrefix(body, []byte("data:")) || bytes.HasPrefix(body, []byte("event:")) ||
		bytes.HasPrefix(body, []byte(":")) || bytes.HasPrefix(body, []byte("id:")) || bytes.HasPrefix(body, []byte("retry:")) {
		for frame := range strings.SplitSeq(strings.ReplaceAll(string(body), "\r\n", "\n"), "\n\n") {
			var data []string
			var event string
			for line := range strings.SplitSeq(frame, "\n") {
				if value, ok := strings.CutPrefix(line, "data:"); ok {
					data = append(data, strings.TrimPrefix(value, " "))
				} else if value, ok := strings.CutPrefix(line, "event:"); ok {
					event = strings.TrimSpace(value)
				}
			}
			if message, model := xaiJSONExhaustion([]byte(strings.Join(data, "\n")), event == "error" || event == "response.failed"); message != "" {
				return message, model
			}
		}
		return "", ""
	}
	if httpError && body[0] != '[' && xaiExhaustionPattern.Match(body) {
		return string(body), ""
	}
	return "", ""
}

func xaiJSONExhaustion(data []byte, failed bool) (string, string) {
	var record map[string]any
	if json.Unmarshal(data, &record) != nil {
		return "", ""
	}
	event := billingString(record["type"])
	if event == "response.failed" {
		if response := billingFirstMap(record, "response"); response != nil {
			record = response
		}
	} else if strings.HasPrefix(event, "response.") {
		return "", ""
	}
	code := billingString(record["code"])
	if !failed && record["error"] == nil && event != "error" && event != "response.failed" &&
		record["status"] != "failed" && !strings.EqualFold(code, "subscription:free-usage-exhausted") {
		return "", ""
	}
	detail := billingFirstMap(record, "error")
	message := strings.Join([]string{code, billingString(detail["code"]), billingString(detail["message"]),
		billingString(record["error"]), billingString(record["message"])}, " ")
	if !xaiExhaustionPattern.MatchString(message) {
		return "", ""
	}
	return message, billingFirstString(billingString(detail["model"]), billingString(record["model"]))
}

func cloneMap(source map[string]any) map[string]any {
	cloned := make(map[string]any, len(source))
	for key, value := range source {
		cloned[key] = value
	}
	return cloned
}

func observedAt(value map[string]any) int64 {
	switch typed := value["observedAt"].(type) {
	case float64:
		return int64(typed)
	case int64:
		return typed
	case int:
		return int64(typed)
	case string:
		parsed, _ := strconv.ParseInt(strings.TrimSpace(typed), 10, 64)
		return parsed
	default:
		return 0
	}
}

func headerInt64(header http.Header, key string) (int64, bool) {
	if header == nil {
		return 0, false
	}
	value, err := strconv.ParseInt(strings.TrimSpace(header.Get(key)), 10, 64)
	return value, err == nil && value >= 0
}
