package executor

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/router-for-me/CLIProxyAPI/v7/internal/config"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/embeddedusage"
	proquota "github.com/router-for-me/CLIProxyAPI/v7/internal/pro/quota"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/requestmeta"
	"github.com/router-for-me/CLIProxyAPI/v7/internal/runtime/executor/helps"
	cliproxyauth "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/auth"
	coreexec "github.com/router-for-me/CLIProxyAPI/v7/sdk/cliproxy/executor"
	"github.com/router-for-me/CLIProxyAPI/v7/sdk/httptransport"
	"github.com/router-for-me/CLIProxyAPI/v7/sdk/translator"
)

// Preserve the real destination on the HTTP request while serving it on loopback.
func xaiQuotaLoopbackClient(ctx context.Context, server *httptest.Server) *http.Client {
	tr := server.Client().Transport.(*http.Transport).Clone()
	tr.TLSClientConfig.ServerName = "example.com"
	tr.DialContext = func(ctx context.Context, network, _ string) (net.Conn, error) {
		return new(net.Dialer).DialContext(ctx, network, server.Listener.Addr().String())
	}
	return httptransport.Decorate(ctx, &http.Client{Transport: tr})
}

// HTTP headers observed through the real request observer must merge with the
// same SQLite identity used by inspection/manual writers, whether metadata,
// attributes, or the access JWT carries the stable subject.
func TestXAIRequestObserverHTTPAndSQLiteIdentity(t *testing.T) {
	for _, source := range []string{"metadata", "attributes", "jwt", "email"} {
		t.Run(source, func(t *testing.T) {
			t.Setenv("USAGE_DB_PATH", filepath.Join(t.TempDir(), "usage.sqlite"))
			t.Setenv("USAGE_SERVICE_ENABLED", "false")
			ctx, cancel := context.WithCancel(context.Background())
			service, err := embeddedusage.Start(ctx)
			if err != nil {
				t.Fatal(err)
			}
			embeddedusage.SetDefaultService(service)
			t.Cleanup(func() { embeddedusage.SetDefaultService(nil); cancel() })
			auth := &cliproxyauth.Auth{ID: "same.json", FileName: "same.json", Provider: "xai", Index: "same-index", Label: "Cosmetic label", Metadata: map[string]any{}, Attributes: map[string]string{"using_api": "false"}}
			subject, email, token := "stable-subject", "", ""
			switch source {
			case "metadata":
				auth.Metadata["sub"] = subject
			case "attributes":
				auth.Attributes["sub"] = subject
			case "jwt":
				token = "header." + base64.RawURLEncoding.EncodeToString([]byte(`{"sub":"stable-subject","tier":0}`)) + ".signature"
				auth.Metadata["access_token"] = token
			case "email":
				subject, email = "", "stable@example.test"
				auth.Metadata["email"] = email
			}
			fingerprint := proquota.XAIQuotaIdentityFingerprint(auth.FileName, subject, email, token)
			now := time.Now().UnixMilli()
			if err := embeddedusage.MergeXAIQuotaCache(ctx, embeddedusage.QuotaCacheEntry{Provider: "xai", FileName: auth.FileName, AuthIndex: auth.Index, IdentityFingerprint: fingerprint, Data: json.RawMessage(`{"billing":{"planLabel":"Same Plan"}}`), CachedAt: now, ObservedAt: now}); err != nil {
				t.Fatal(err)
			}
			server := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("X-Ratelimit-Limit-Tokens", "100")
				w.Header().Set("X-Ratelimit-Remaining-Tokens", "40")
				w.WriteHeader(http.StatusOK)
			}))
			defer server.Close()
			observerCtx := withXAIQuotaObserver(ctx, auth, "grok-free")
			request, _ := http.NewRequestWithContext(observerCtx, http.MethodGet, xaiChatBaseURL(auth)+"/responses", nil)
			response, err := xaiQuotaLoopbackClient(observerCtx, server).Do(request)
			if err != nil {
				t.Fatal(err)
			}
			response.Body.Close()
			requestmeta.ObserveUpstreamResponse(observerCtx, response.StatusCode, response.Header, nil)
			entries, err := embeddedusage.GetQuotaCache(ctx, "xai", auth.FileName)
			if err != nil || len(entries) != 1 {
				t.Fatalf("entries=%v err=%v", entries, err)
			}
			var state map[string]any
			_ = json.Unmarshal(entries[0].Data, &state)
			billing := state["billing"].(map[string]any)
			if entries[0].IdentityFingerprint != fingerprint || billing["planLabel"] != "Same Plan" || billing["freeQuota"] == nil {
				t.Fatalf("observer identity mismatch: source=%s entry=%+v", source, entries[0])
			}
			t.Logf("source=%s fingerprint=%s state=%s", source, fingerprint, entries[0].Data)
		})
	}
}

func TestProXAIHTTPRequestIdentityOverridesStaleManagementHeaders(t *testing.T) {
	t.Cleanup(helps.SetXAIClientVersionForTest("1.2.34"))
	executor := NewXAIExecutor(&config.Config{})
	for _, tc := range []struct {
		name, target, base, usingAPI, customVersion string
		wantCLI                                     bool
	}{
		{name: "billing", target: "https://cli-chat-proxy.grok.com/v1/billing", wantCLI: true},
		{name: "stream with header override", target: "https://cli-chat-proxy.grok.com:443/v1/responses", customVersion: "override", wantCLI: true},
		{name: "official", target: "https://api.x.ai/v1/me"},
		{name: "other port", target: "https://cli-chat-proxy.grok.com:8443/v1/responses"},
		{name: "custom account", target: "https://cli-chat-proxy.grok.com/v1/responses", base: "https://gateway.test/v1"},
		{name: "official account", target: "https://cli-chat-proxy.grok.com/v1/responses", usingAPI: "true"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			auth := &cliproxyauth.Auth{Provider: "xai", Attributes: map[string]string{"auth_kind": "oauth", "using_api": tc.usingAPI, "base_url": tc.base, "api_key": "fixture"}}
			method, accept := http.MethodGet, "application/json"
			if strings.HasSuffix(tc.target, "/responses") {
				method, accept = http.MethodPost, "text/event-stream"
			}
			req, err := http.NewRequest(method, tc.target, nil)
			if err != nil {
				t.Fatal(err)
			}
			req.Header.Set("Accept", accept)
			req.Header.Set("Content-Type", "application/x-fixture")
			req.Header.Set("x-userid", "fixture-id")
			req.Header.Set("User-Agent", "old-client")
			if tc.wantCLI {
				req.Header.Set(xaiClientVersionHeader, "old")
			}
			if tc.customVersion != "" {
				auth.Attributes["header:"+xaiClientVersionHeader] = tc.customVersion
			}
			if err := executor.PrepareRequest(req, auth); err != nil {
				t.Fatal(err)
			}
			for key, want := range map[string]string{"Accept": accept, "Content-Type": "application/x-fixture", "x-userid": "fixture-id", "Authorization": "Bearer fixture"} {
				if got := req.Header.Get(key); got != want {
					t.Errorf("%s = %q, want %q", key, got, want)
				}
			}
			if tc.wantCLI {
				native := XAIChatRequestHeaders(auth, "fixture", method == http.MethodPost)
				for _, key := range []string{xaiTokenAuthHeader, xaiClientVersionHeader, "User-Agent", xaiClientIdentifierHeader, xaiAuthenticateResponseHeader} {
					if got, want := req.Header.Get(key), native.Get(key); want == "" || got != want {
						t.Errorf("%s = %q, native %q", key, got, want)
					}
				}
				if req.Header.Get("User-Agent") != "xai-grok-workspace/1.2.34" {
					t.Errorf("unexpected active version: %s", req.Header.Get("User-Agent"))
				}
			} else if req.Header.Get(xaiTokenAuthHeader) != "" || req.Header.Get(xaiClientVersionHeader) != "" {
				t.Fatalf("CLI identity on %s", tc.target)
			}
		})
	}
}

func TestShouldObserveXAIQuotaOnlyForCLIChatProxy(t *testing.T) {
	tests := []struct {
		name string
		auth *cliproxyauth.Auth
		want bool
	}{
		{
			name: "explicit cli mode",
			auth: &cliproxyauth.Auth{Provider: "xai", Attributes: map[string]string{"using_api": "false"}},
			want: true,
		},
		{
			name: "oauth default",
			auth: &cliproxyauth.Auth{Provider: "xai", Attributes: map[string]string{"auth_kind": "oauth"}},
			want: true,
		},
		{
			name: "official api",
			auth: &cliproxyauth.Auth{Provider: "xai", Attributes: map[string]string{"using_api": "true"}},
		},
		{
			name: "custom gateway",
			auth: &cliproxyauth.Auth{Provider: "xai", Attributes: map[string]string{"using_api": "false", "base_url": "https://gateway.example/v1"}},
		},
		{name: "other provider", auth: &cliproxyauth.Auth{Provider: "codex"}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			if got := shouldObserveXAIQuota(tt.auth); got != tt.want {
				t.Fatalf("shouldObserveXAIQuota() = %v, want %v", got, tt.want)
			}
		})
	}
}

func TestWithXAIQuotaObserverLeavesNonXAIContextUnchanged(t *testing.T) {
	ctx := context.Background()
	got := withXAIQuotaObserver(ctx, &cliproxyauth.Auth{Provider: "codex"}, "gpt-5")
	if got != ctx {
		t.Fatal("non-xAI request received an upstream response observer")
	}
}

func TestXAIRoutedExecutorHTTPAndSQLite(t *testing.T) {
	t.Setenv("USAGE_DB_PATH", filepath.Join(t.TempDir(), "usage.sqlite"))
	t.Setenv("USAGE_SERVICE_ENABLED", "false")
	ctx, cancel := context.WithCancel(context.Background())
	service, err := embeddedusage.Start(ctx)
	if err != nil {
		t.Fatal(err)
	}
	embeddedusage.SetDefaultService(service)
	t.Cleanup(func() { embeddedusage.SetDefaultService(nil); cancel() })
	const cli = "https://cli-chat-proxy.grok.com/v1"
	const api = "https://api.x.ai/v1"
	const completed = "data: {\"type\":\"response.completed\",\"response\":{\"id\":\"fixture\",\"object\":\"response\",\"status\":\"completed\",\"output\":[]}}\n\n"
	for _, tc := range []struct {
		name, format, alt, base, wantURL, redirect, response, wantSource string
		stream, official, exhausted                                      bool
	}{
		{name: "chat", wantURL: cli + "/responses", response: completed, wantSource: "rate_limit_headers"},
		{name: "stream", stream: true, wantURL: cli + "/responses", response: completed, wantSource: "rate_limit_headers"},
		{name: "image", format: "openai-image", wantURL: cli + "/images/generations", response: `{"created":1,"data":[{"b64_json":"AA=="}]}`, wantSource: "rate_limit_headers"},
		{name: "speech", format: "openai-speech", wantURL: api + "/tts", response: "audio"},
		{name: "compact", alt: "responses/compact", wantURL: api + "/responses/compact", response: `{"id":"r","object":"response.compaction","output":[]}`},
		{name: "compact quotes exhaustion", alt: "responses/compact", wantURL: api + "/responses/compact", response: `{"id":"r","object":"response.compaction","output":[{"type":"message","content":[{"type":"output_text","text":"used all the included free usage"}]}]}`},
		{name: "CLI stream quotes exhaustion", stream: true, wantURL: cli + "/responses", response: "data: {\"type\":\"response.output_text.delta\",\"delta\":\"subscription:free-usage-exhausted\"}\n\n" + completed, wantSource: "rate_limit_headers"},
		{name: "compact exhausted", alt: "responses/compact", wantURL: api + "/responses/compact", exhausted: true, wantSource: "free_usage_exhausted"},
		{name: "official account", official: true, wantURL: api + "/responses", response: completed},
		{name: "custom gateway", base: "https://gateway.test/v1", wantURL: "https://gateway.test/v1/responses", response: completed},
		{name: "redirect to official", wantURL: cli + "/responses", redirect: api + "/responses", response: completed},
		{name: "redirect stays CLI", wantURL: cli + "/responses", redirect: cli + "/redirected", response: completed, wantSource: "rate_limit_headers"},
		{name: "redirect untrusted exhaustion", wantURL: cli + "/responses", redirect: "https://gateway.test/responses", exhausted: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			auth := &cliproxyauth.Auth{ID: tc.name + ".json", FileName: tc.name + ".json", Provider: "xai", Attributes: map[string]string{"auth_kind": "oauth", "base_url": tc.base}, Metadata: map[string]any{"sub": tc.name, "access_token": "fixture", "using_api": tc.official}}
			var urls []string
			selected := roundTripperFunc(func(req *http.Request) (*http.Response, error) {
				urls = append(urls, req.URL.String())
				header := http.Header{"X-Ratelimit-Limit-Tokens": {"100"}, "X-Ratelimit-Remaining-Tokens": {"65"}}
				status, body := 200, tc.response
				if tc.redirect != "" && len(urls) == 1 {
					status = http.StatusTemporaryRedirect
					header.Set("Location", tc.redirect)
				} else if tc.exhausted {
					status, body = 429, `{"code":"subscription:free-usage-exhausted","error":"tokens (actual/limit): 100/100"}`
				}
				// A custom transport can omit Response.Request, including after a redirect.
				return &http.Response{StatusCode: status, Header: header, Body: io.NopCloser(strings.NewReader(body))}, nil
			})
			callCtx := context.WithValue(ctx, "cliproxy.roundtripper", selected)
			decorated := 0
			callCtx = httptransport.WithDecorator(callCtx, func(next http.RoundTripper) http.RoundTripper {
				return roundTripperFunc(func(req *http.Request) (*http.Response, error) { decorated++; return next.RoundTrip(req) })
			})
			exec := NewXAIExecutor(&config.Config{})
			input := coreexec.Request{Model: "grok-4.5", Payload: []byte(`{"model":"grok-4.5","input":[{"role":"user","content":"hi"}]}`)}
			opts := coreexec.Options{SourceFormat: translator.FormatOpenAIResponse, Alt: tc.alt, Stream: tc.stream}
			switch tc.format {
			case "openai-image":
				input.Model, input.Payload = "grok-imagine-image", []byte(`{"model":"grok-imagine-image","prompt":"fixture"}`)
				opts.Metadata = map[string]any{coreexec.RequestPathMetadataKey: "/v1/images/generations"}
			case "openai-speech":
				input.Model, input.Payload = "grok-tts", []byte(`{"text":"hello","voice_id":"eve"}`)
			}
			if tc.format != "" {
				opts.SourceFormat = translator.FromString(tc.format)
			}
			var execErr error
			if tc.stream {
				var stream *coreexec.StreamResult
				stream, execErr = exec.ExecuteStream(callCtx, auth, input, opts)
				if execErr == nil {
					for chunk := range stream.Chunks {
						if chunk.Err != nil {
							t.Fatal(chunk.Err)
						}
					}
				}
			} else {
				_, execErr = exec.Execute(callCtx, auth, input, opts)
			}
			if (execErr != nil) != tc.exhausted {
				t.Fatalf("execution error = %v", execErr)
			}
			if len(urls) == 0 || urls[0] != tc.wantURL || decorated != len(urls) || (tc.redirect != "" && (len(urls) != 2 || urls[1] != tc.redirect)) {
				t.Fatalf("wire=%v decorator calls=%d", urls, decorated)
			}
			state, found, err := embeddedusage.GetXAIQuotaState(ctx, auth.FileName)
			if err != nil {
				t.Fatal(err)
			}
			billing, _ := state["billing"].(map[string]any)
			free, _ := billing["freeQuota"].(map[string]any)
			t.Logf("wire=%v freeQuota=%v", urls, free)
			if found != (tc.wantSource != "") || (found && free["source"] != tc.wantSource) {
				t.Fatalf("unexpected SQLite quota: %v", state)
			}
			if tc.wantSource == "rate_limit_headers" && free["remainingTokens"] != float64(65) {
				t.Fatalf("quota=%v", free)
			}
		})
	}
}

func TestXAIWebsocketRetryQuotaSource(t *testing.T) {
	t.Setenv("USAGE_DB_PATH", filepath.Join(t.TempDir(), "usage.sqlite"))
	t.Setenv("USAGE_SERVICE_ENABLED", "false")
	ctx, cancel := context.WithCancel(context.Background())
	service, err := embeddedusage.Start(ctx)
	if err != nil {
		t.Fatal(err)
	}
	embeddedusage.SetDefaultService(service)
	t.Cleanup(func() { embeddedusage.SetDefaultService(nil); cancel() })
	auth := &cliproxyauth.Auth{ID: "websocket.json", FileName: "websocket.json", Provider: "xai", Attributes: map[string]string{"auth_kind": "oauth"}, Metadata: map[string]any{"sub": "websocket"}}
	const target = "https://api.x.ai/v1/responses"
	ctx = withXAIWebsocketQuotaObserver(ctx, auth, "grok-free", target)
	cfg := &config.Config{}
	headers := http.Header{"X-Ratelimit-Limit-Tokens": {"100"}, "X-Ratelimit-Remaining-Tokens": {"65"}}
	helps.RecordAPIWebsocketHandshake(ctx, cfg, 101, headers)
	helps.AppendAPIWebsocketResponse(ctx, cfg, []byte(`{"type":"response.output_text.delta","delta":"subscription:free-usage-exhausted"}`))
	if _, found, err := embeddedusage.GetXAIQuotaState(ctx, auth.FileName); err != nil || found {
		t.Fatalf("official handshake entered free quota: found=%v err=%v", found, err)
	}
	resp := &http.Response{StatusCode: 429, Header: headers, Body: io.NopCloser(strings.NewReader(`{"code":"subscription:free-usage-exhausted"}`))}
	recordWebsocketDialRetryFailure(ctx, cfg, helps.UpstreamRequestLog{URL: target}, resp, io.EOF)
	state, found, err := embeddedusage.GetXAIQuotaState(ctx, auth.FileName)
	if err != nil || !found {
		t.Fatalf("exhaustion missing: %v %v", state, err)
	}
	billing, _ := state["billing"].(map[string]any)
	free, _ := billing["freeQuota"].(map[string]any)
	if free["exhausted"] != true {
		t.Fatalf("exhaustion=%v", free)
	}
	helps.AppendAPIWebsocketResponse(ctx, cfg, []byte(`{"type":"error","error":{"code":"subscription:free-usage-exhausted","message":"tokens (actual/limit): 300/300"}}`))
	state, _, err = embeddedusage.GetXAIQuotaState(ctx, auth.FileName)
	if err != nil || state["billing"].(map[string]any)["freeQuota"].(map[string]any)["limitTokens"] != float64(300) {
		t.Fatalf("WebSocket error frame: %v %v", state, err)
	}
}
