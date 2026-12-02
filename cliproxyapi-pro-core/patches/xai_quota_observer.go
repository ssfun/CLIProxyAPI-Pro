package executor

import (
	"context"
	"net/http"
	"net/url"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v6/internal/embeddedusage"
	"github.com/router-for-me/CLIProxyAPI/v6/internal/requestmeta"
	cliproxyauth "github.com/router-for-me/CLIProxyAPI/v6/sdk/cliproxy/auth"
	xaiauth "github.com/router-for-me/CLIProxyAPI/v7/internal/auth/xai"
	proquota "github.com/router-for-me/CLIProxyAPI/v7/internal/pro/quota"
	"github.com/router-for-me/CLIProxyAPI/v7/sdk/httptransport"
)

// xAI sends a CLI account's chat, compact and speech to different origins.
type xaiQuotaOrigin uint32

const (
	xaiOtherOrigin xaiQuotaOrigin = iota
	xaiCLIOrigin
	xaiAPIOrigin
)

func xaiResponseOrigin(target *url.URL) xaiQuotaOrigin {
	if target == nil || target.User != nil || !strings.EqualFold(target.Scheme, "https") || (target.Port() != "" && target.Port() != "443") {
		return xaiOtherOrigin
	}
	origin := "https://" + strings.ToLower(target.Hostname()) + "/"
	switch {
	case strings.HasPrefix(xaiauth.CLIChatProxyBaseURL+"/", origin):
		return xaiCLIOrigin
	case strings.HasPrefix(xaiauth.DefaultAPIBaseURL+"/", origin):
		return xaiAPIOrigin
	default:
		return xaiOtherOrigin
	}
}

// The transport runs once per redirect hop. Some custom transports leave
// Response.Request unset; only the transport that saw the hop can fill it.
type xaiQuotaTransport struct {
	next   http.RoundTripper
	origin *atomic.Uint32
}

func (t xaiQuotaTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	resp, err := t.next.RoundTrip(req)
	if err == nil && resp != nil {
		if resp.Request == nil {
			resp.Request = req
		}
		if t.origin != nil {
			t.origin.Store(uint32(xaiResponseOrigin(resp.Request.URL)))
		}
	}
	return resp, err
}

func withXAIResponseTracking(ctx context.Context, origin *atomic.Uint32) context.Context {
	return httptransport.WithDecorator(ctx, func(next http.RoundTripper) http.RoundTripper {
		// WithDecorator replaces its predecessor. Compose it with the selected
		// transport so request capture and provider proxy policy still apply.
		client := httptransport.Decorate(ctx, &http.Client{Transport: next})
		return xaiQuotaTransport{next: client.Transport, origin: origin}
	})
}

func withXAIQuotaObserver(ctx context.Context, auth *cliproxyauth.Auth, model string) context.Context {
	if !shouldObserveXAIQuota(auth) {
		return ctx
	}
	var origin atomic.Uint32
	return xaiQuotaObservationContext(withXAIResponseTracking(ctx, &origin), auth, model, &origin)
}

func withXAIWebsocketQuotaObserver(ctx context.Context, auth *cliproxyauth.Auth, model, httpURL string) context.Context {
	if !shouldObserveXAIQuota(auth) {
		return ctx
	}
	target, err := url.Parse(httpURL)
	if err != nil {
		return ctx
	}
	var origin atomic.Uint32
	origin.Store(uint32(xaiResponseOrigin(target)))
	return xaiQuotaObservationContext(ctx, auth, model, &origin)
}

func xaiQuotaObservationContext(ctx context.Context, auth *cliproxyauth.Auth, model string, origin *atomic.Uint32) context.Context {
	// Bind the attempt before I/O, including the registration epoch of this auth.
	fileName := filepath.Base(strings.TrimSpace(auth.FileName))
	if fileName == "." || fileName == "" {
		fileName = filepath.Base(strings.TrimSpace(auth.ID))
	}
	subject, email, credential := proquota.XAIQuotaAuthIdentity(auth.Metadata, auth.Attributes)
	binding := embeddedusage.XAIQuotaObservation{
		RegistrationEpoch: auth.RegistrationEpoch, FileName: fileName, AuthIndex: auth.Index,
		Subject: subject, Email: email, AccessToken: credential, Label: auth.Label, Model: model,
	}
	var responseStatus atomic.Int32
	return requestmeta.WithUpstreamResponseObserver(ctx, func(ctx context.Context, status int, header http.Header, body []byte) {
		// Body and frame callbacks arrive separately from HTTP/handshake metadata.
		if status != 0 {
			responseStatus.Store(int32(status))
		} else {
			status = int(responseStatus.Load())
		}
		switch xaiQuotaOrigin(origin.Load()) {
		case xaiCLIOrigin:
		case xaiAPIOrigin:
			// An explicit free-usage error still applies to a CLI account.
			if len(body) == 0 {
				return
			}
			header = nil
		default:
			return
		}
		observation := binding
		observation.Status, observation.Header, observation.Body, observation.ObservedAt = status, header, body, time.Now()
		_ = embeddedusage.ObserveXAIQuotaResponse(ctx, observation)
	})
}

// XAIResponseUsesCLIQuota identifies management probe results that can supply free quota.
func XAIResponseUsesCLIQuota(auth *cliproxyauth.Auth, resp *http.Response, body []byte) bool {
	if !shouldObserveXAIQuota(auth) || resp == nil || resp.Request == nil {
		return false
	}
	origin := xaiResponseOrigin(resp.Request.URL)
	return origin == xaiCLIOrigin || (origin == xaiAPIOrigin && proquota.XAIFreeQuotaExhausted(resp.StatusCode, body))
}

func shouldObserveXAIQuota(auth *cliproxyauth.Auth) bool {
	if auth == nil || !strings.EqualFold(strings.TrimSpace(auth.Provider), "xai") {
		return false
	}
	// Free-usage quota is a Grok CLI chat-proxy concept. Official API and
	// custom-gateway rate-limit headers must not contaminate this cache.
	return !xaiUsingAPI(auth) && xaiIsCLIChatProxyBaseURL(xaiChatBaseURL(auth))
}
