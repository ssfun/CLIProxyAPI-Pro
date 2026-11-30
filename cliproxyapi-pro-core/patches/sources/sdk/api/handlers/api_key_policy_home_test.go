package handlers

import (
	"bytes"
	"context"
	"errors"
	"net/http"
	"net/url"
	"strings"
	"testing"

	"github.com/MoeForge/moego/ojson"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/config"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/home"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/homeplugins"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/interfaces"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/pro/apikeypolicy"
	coreauth "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/auth"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executionregistry"
	coreexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/pluginapi"
)

type apiKeyPolicyHomeDispatcher struct {
	authorizations int
	credentialPops int
	requestedModel string
}

func (*apiKeyPolicyHomeDispatcher) HeartbeatOK() bool       { return true }
func (*apiKeyPolicyHomeDispatcher) AbortAmbiguousDispatch() {}
func (d *apiKeyPolicyHomeDispatcher) RPopAuth(context.Context, string, string, http.Header, int) ([]byte, error) {
	d.credentialPops++
	return nil, errors.New("unexpected Home credential dispatch")
}
func (d *apiKeyPolicyHomeDispatcher) AuthorizeLocalExecutor(_ context.Context, model string, _ http.Header, _ url.Values) (home.LocalExecutorDecision, error) {
	d.authorizations++
	d.requestedModel = model
	return home.LocalExecutorDecision{
		Kind: home.LocalExecutorDispatchKind, Plugin: "policy-home-plugin", Model: "agy/gemini-2.5-pro",
		Version: "1.0.0", ConfigDigest: "test-config", Principal: "test-caller", Access: "config-api-key",
	}, nil
}

type apiKeyPolicyRouteCaptureHost struct {
	routes    int
	calls     int
	route     pluginapi.ModelRouteRequest
	request   coreexecutor.Request
	options   coreexecutor.Options
	grant     homeplugins.LocalExecutorGrant
	homeLocal bool
}

func (*apiKeyPolicyRouteCaptureHost) HomeLocalExecutorFence() func() bool {
	return func() bool { return true }
}
func (*apiKeyPolicyRouteCaptureHost) HasModelRouters() bool { return true }
func (*apiKeyPolicyRouteCaptureHost) PluginExecutorProvider(string) (string, bool) {
	return "gemini", true
}
func (h *apiKeyPolicyRouteCaptureHost) RouteModel(_ context.Context, req pluginapi.ModelRouteRequest) (pluginapi.ModelRouteResponse, bool) {
	h.routes++
	h.route = req
	return pluginapi.ModelRouteResponse{Handled: true, TargetKind: pluginapi.ModelRouteTargetExecutor, Target: "policy-home-plugin"}, true
}
func (h *apiKeyPolicyRouteCaptureHost) capture(ctx context.Context, req coreexecutor.Request, opts coreexecutor.Options) {
	h.calls++
	h.request, h.options = req, opts
	h.grant, h.homeLocal = homeplugins.ExecutorGrant(ctx)
}
func (h *apiKeyPolicyRouteCaptureHost) ExecutePluginExecutor(ctx context.Context, _ string, req coreexecutor.Request, opts coreexecutor.Options) (coreexecutor.Response, error) {
	h.capture(ctx, req, opts)
	return coreexecutor.Response{Payload: []byte("ok")}, nil
}
func (h *apiKeyPolicyRouteCaptureHost) CountPluginExecutor(ctx context.Context, _ string, req coreexecutor.Request, opts coreexecutor.Options) (coreexecutor.Response, error) {
	h.capture(ctx, req, opts)
	return coreexecutor.Response{Payload: []byte("ok")}, nil
}
func (h *apiKeyPolicyRouteCaptureHost) ExecutePluginExecutorStream(ctx context.Context, _ string, req coreexecutor.Request, opts coreexecutor.Options) (*coreexecutor.StreamResult, error) {
	h.capture(ctx, req, opts)
	chunks := make(chan coreexecutor.StreamChunk, 1)
	chunks <- coreexecutor.StreamChunk{Payload: []byte("ok")}
	close(chunks)
	return &coreexecutor.StreamResult{Chunks: chunks}, nil
}

func executeAPIKeyPolicyTestRequest(ctx context.Context, handler *BaseAPIHandler, operation, protocol, model string, body []byte) *interfaces.ErrorMessage {
	switch operation {
	case "execute":
		_, _, errMsg := handler.ExecuteWithAuthManager(ctx, protocol, model, body, "")
		return errMsg
	case "count":
		_, _, errMsg := handler.ExecuteCountWithAuthManager(ctx, protocol, model, body, "")
		return errMsg
	default:
		data, _, errs := handler.ExecuteStreamWithAuthManager(ctx, protocol, model, body, "")
		if data != nil {
			for range data {
			}
		}
		return <-errs
	}
}

func TestAPIKeyPolicyHomeLocalRoutingPreservesAuthorizationAndGrant(t *testing.T) {
	const alias = "acp/agy/gemini-2.5-pro"
	cases := []struct {
		name      string
		requested string
		effective string
		mappings  map[string]string
	}{
		{name: "direct", requested: alias + "(high)", effective: alias + "(high)"},
		{name: "mapped-base", requested: "shortcut(high)", effective: alias + "(high)", mappings: map[string]string{"shortcut": alias}},
		{name: "mapped-suffix-added", requested: "shortcut", effective: alias + "(high)", mappings: map[string]string{"shortcut": alias + "(high)"}},
		{name: "mapped-suffix-replaced", requested: "shortcut(high)", effective: alias + "(low)", mappings: map[string]string{"shortcut(high)": alias + "(low)"}},
		{name: "mapped-suffix-removed", requested: "shortcut(high)", effective: alias, mappings: map[string]string{"shortcut(high)": alias}},
	}
	for _, operation := range []string{"execute", "count", "stream"} {
		for _, protocol := range []string{"openai", "openai-response", "claude", "gemini"} {
			for _, tc := range cases {
				t.Run(operation+"/"+protocol+"/"+tc.name, func(t *testing.T) {
					dispatcher := &apiKeyPolicyHomeDispatcher{}
					manager := coreauth.NewManager(nil, nil, nil)
					manager.SetConfig(&config.Config{Home: config.HomeConfig{Enabled: true}})
					manager.PublishHomeDispatch(dispatcher, executionregistry.New(), 1)
					host := &apiKeyPolicyRouteCaptureHost{}
					handler := NewBaseAPIHandlers(nil, manager)
					handler.SetModelRouterHost(host)
					decision := profileDecisionForTest([]string{"home"}, []string{alias, tc.effective}, tc.mappings)
					ctx := apikeypolicy.WithDecision(t.Context(), decision)
					body := []byte(`{"model":"` + tc.requested + `","request":{"model":"nested-client-model"},"input":"keep"}`)
					if errMsg := executeAPIKeyPolicyTestRequest(ctx, handler, operation, protocol, tc.requested, body); errMsg != nil {
						t.Fatalf("execution failed: %v", errMsg.Error)
					}
					if dispatcher.authorizations != 1 || dispatcher.credentialPops != 0 || dispatcher.requestedModel != alias {
						t.Fatalf("authorization calls=%d credential calls=%d requested=%q", dispatcher.authorizations, dispatcher.credentialPops, dispatcher.requestedModel)
					}
					if host.routes != 0 || host.calls != 1 || !host.homeLocal || host.grant.Plugin != "policy-home-plugin" || !host.grant.Valid() {
						t.Fatalf("routes=%d calls=%d Home grant=%+v present=%v", host.routes, host.calls, host.grant, host.homeLocal)
					}
					if host.request.Model != strings.TrimPrefix(tc.effective, "acp/") || host.options.Metadata[coreexecutor.RequestedModelMetadataKey] != tc.requested {
						t.Fatalf("executor model=%q metadata=%v", host.request.Model, host.options.Metadata)
					}
					// The native plugin adapter owns body normalization after receiving the grant.
					for _, payload := range [][]byte{host.request.Payload, host.options.OriginalRequest} {
						if got := ojson.GetBytesNoCopy(payload, "model").String(); got != tc.effective {
							t.Fatalf("model before plugin preparation=%q", got)
						}
						if got := ojson.GetBytesNoCopy(payload, "request.model").String(); got != "nested-client-model" {
							t.Fatalf("nested model changed before plugin preparation: %q", got)
						}
					}
				})
			}
		}
	}
}

func TestAPIKeyPolicyStandaloneACPPluginRoutePreservesRequest(t *testing.T) {
	const model = "acp/native"
	for _, operation := range []string{"execute", "count", "stream"} {
		for _, protocol := range []string{"openai", "openai-response", "claude", "gemini"} {
			t.Run(operation+"/"+protocol, func(t *testing.T) {
				host := &apiKeyPolicyRouteCaptureHost{}
				handler := NewBaseAPIHandlers(nil, coreauth.NewManager(nil, nil, nil))
				handler.SetModelRouterHost(host)
				body := []byte(`{"model":"acp/native","request":{"model":"nested-client-model"},"input":"keep"}`)
				original := []byte(`{"model":"acp/native","request":{"model":"original-client-model"},"input":"original"}`)
				ctx := WithOriginalRequest(t.Context(), original)
				if errMsg := executeAPIKeyPolicyTestRequest(ctx, handler, operation, protocol, model, body); errMsg != nil {
					t.Fatalf("execution failed: %v", errMsg.Error)
				}
				if host.routes != 1 || host.calls != 1 || host.homeLocal || host.route.RequestedModel != model || host.request.Model != model {
					t.Fatalf("routes=%d calls=%d Home grant=%v route=%q executor model=%q", host.routes, host.calls, host.homeLocal, host.route.RequestedModel, host.request.Model)
				}
				if !bytes.Equal(host.route.Body, body) || !bytes.Equal(host.request.Payload, body) || !bytes.Equal(host.options.OriginalRequest, original) {
					t.Fatalf("standalone plugin request changed: route=%s payload=%s original=%s", host.route.Body, host.request.Payload, host.options.OriginalRequest)
				}
			})
		}
	}
}

func TestAPIKeyPolicyRejectsForbiddenACPModelBeforeRouting(t *testing.T) {
	for _, operation := range []string{"execute", "count", "stream"} {
		t.Run(operation, func(t *testing.T) {
			host := &apiKeyPolicyRouteCaptureHost{}
			handler := NewBaseAPIHandlers(nil, coreauth.NewManager(nil, nil, nil))
			handler.SetModelRouterHost(host)
			ctx := apikeypolicy.WithDecision(t.Context(), profileDecisionForTest([]string{"gemini"}, []string{"allowed"}, nil))
			errMsg := executeAPIKeyPolicyTestRequest(ctx, handler, operation, "openai", "acp/forbidden", []byte(`{"model":"acp/forbidden"}`))
			if errMsg == nil || errMsg.StatusCode != http.StatusForbidden || host.routes != 0 || host.calls != 0 {
				t.Fatalf("error=%v routes=%d executor calls=%d", errMsg, host.routes, host.calls)
			}
		})
	}
}
