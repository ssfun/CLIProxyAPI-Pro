package management

import (
	"encoding/json"
	"fmt"
	"strconv"
	"strings"

	proquota "github.com/router-for-me/CLIProxyAPI/v7/internal/pro/quota"
	coreauth "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/auth"
)

func xaiAuthFilePlanTypeFromRaw(accessToken string) string {
	plan, known := proquota.XAIPlanTypeFromAccessToken(accessToken)
	if !known {
		return ""
	}
	return plan
}

func xaiAuthFilePlanType(auth *coreauth.Auth) string {
	if auth == nil || !strings.EqualFold(strings.TrimSpace(auth.Provider), "xai") {
		return ""
	}
	if auth.Metadata != nil {
		for _, key := range []string{"access_token", "accessToken"} {
			if token, ok := auth.Metadata[key].(string); ok {
				if plan := xaiAuthFilePlanTypeFromRaw(token); plan != "" {
					return plan
				}
			}
		}
	}
	if auth.Attributes != nil {
		for _, key := range []string{"access_token", "accessToken"} {
			if plan := xaiAuthFilePlanTypeFromRaw(auth.Attributes[key]); plan != "" {
				return plan
			}
		}
	}
	return ""
}

func authFileLastError(auth *coreauth.Auth) *coreauth.Error {
	if auth == nil {
		return nil
	}
	if auth.LastError != nil {
		return auth.LastError
	}
	if auth.Metadata == nil {
		return nil
	}
	raw, ok := auth.Metadata["last_error"].(map[string]any)
	if !ok {
		return nil
	}
	lastError := &coreauth.Error{
		Code:       metadataString(raw["code"]),
		Message:    metadataString(raw["message"]),
		Retryable:  metadataBool(raw["retryable"]),
		HTTPStatus: metadataInt(raw["http_status"]),
	}
	if lastError.Code == "" && lastError.Message == "" && lastError.HTTPStatus == 0 {
		return nil
	}
	return lastError
}

func metadataString(value any) string {
	if value == nil {
		return ""
	}
	return strings.TrimSpace(fmt.Sprint(value))
}

func metadataBool(value any) bool {
	switch typed := value.(type) {
	case bool:
		return typed
	case string:
		return strings.EqualFold(strings.TrimSpace(typed), "true")
	default:
		return false
	}
}

func metadataInt(value any) int {
	switch typed := value.(type) {
	case int:
		return typed
	case int64:
		return int(typed)
	case float64:
		return int(typed)
	case json.Number:
		parsed, _ := typed.Int64()
		return int(parsed)
	case string:
		parsed, _ := strconv.Atoi(strings.TrimSpace(typed))
		return parsed
	default:
		return 0
	}
}
