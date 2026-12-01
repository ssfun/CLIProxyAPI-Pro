package auth

import (
	"context"
	"fmt"
	"net/http"
	"slices"
	"sync"
	"testing"

	"github.com/router-for-me/CLIProxyAPI/v8/internal/auth/copilot"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/config"
	"github.com/router-for-me/CLIProxyAPI/v8/internal/registry"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executionregistry"
	cliproxyexecutor "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/executor"
	coreusage "github.com/router-for-me/CLIProxyAPI/v8/sdk/cliproxy/usage"
)

type proRouteAttempt struct {
	authID  string
	index   int64
	present bool
	err     error
}

type proRouteAttemptExecutor struct {
	routePlanningTestExecutor
	attemptMu sync.Mutex
	attempts  []proRouteAttempt
}

func (e *proRouteAttemptExecutor) recordAttempt(ctx context.Context, auth *Auth) {
	index, present := coreusage.AttemptIndexFromContext(ctx)
	e.attemptMu.Lock()
	defer e.attemptMu.Unlock()
	e.attempts = append(e.attempts, proRouteAttempt{authID: auth.ID, index: index, present: present, err: ctx.Err()})
}

func (e *proRouteAttemptExecutor) Execute(ctx context.Context, auth *Auth, req cliproxyexecutor.Request, opts cliproxyexecutor.Options) (cliproxyexecutor.Response, error) {
	e.recordAttempt(ctx, auth)
	return e.afterAuthTestExecutor.Execute(ctx, auth, req, opts)
}

func (e *proRouteAttemptExecutor) CountTokens(ctx context.Context, auth *Auth, req cliproxyexecutor.Request, opts cliproxyexecutor.Options) (cliproxyexecutor.Response, error) {
	e.recordAttempt(ctx, auth)
	return e.afterAuthTestExecutor.CountTokens(ctx, auth, req, opts)
}

func (e *proRouteAttemptExecutor) ExecuteStream(ctx context.Context, auth *Auth, req cliproxyexecutor.Request, opts cliproxyexecutor.Options) (*cliproxyexecutor.StreamResult, error) {
	e.recordAttempt(ctx, auth)
	return e.afterAuthTestExecutor.ExecuteStream(ctx, auth, req, opts)
}

// v8.1.9 can route a credential-scoped planning failure through normal result
// accounting before selecting another credential, without executing the first.
func TestProRouteFailureDoesNotConsumeExecutionAttempt(t *testing.T) {
	for _, homeMode := range []bool{false, true} {
		for _, mode := range []string{"execute", "count", "stream"} {
			t.Run(fmt.Sprintf("home=%t/%s", homeMode, mode), func(t *testing.T) {
				provider := "pro-route-attempt"
				if homeMode {
					provider = "home-retry-contract"
				}
				model := t.Name()
				executor := &proRouteAttemptExecutor{routePlanningTestExecutor: routePlanningTestExecutor{
					afterAuthTestExecutor: afterAuthTestExecutor{id: provider},
					routeErr:              copilot.HTTPError{Code: http.StatusTooManyRequests},
				}}
				hook := &recordingResultHook{}
				manager := NewManager(nil, &FillFirstSelector{}, hook)
				manager.SetConfig(&config.Config{Home: config.HomeConfig{Enabled: homeMode}})
				manager.SetRetryConfig(4, 0, 0)
				manager.RegisterExecutor(executor)
				if homeMode {
					manager.PublishHomeDispatch(&retryContractHomeDispatcher{authIDs: []string{"cred-a", "cred-b"}}, executionregistry.New(), 1)
				} else {
					for _, id := range []string{"cred-a", "cred-b"} {
						registry.GetGlobalRegistry().RegisterClient(id, provider, []*registry.ModelInfo{{ID: model}})
						t.Cleanup(func() { registry.GetGlobalRegistry().UnregisterClient(id) })
						if _, errRegister := manager.Register(t.Context(), &Auth{ID: id, Provider: provider, Status: StatusActive}); errRegister != nil {
							t.Fatal(errRegister)
						}
					}
				}

				if _, errInvoke := invokeAfterAuthMode(manager, provider, model, mode, cliproxyexecutor.Options{}); errInvoke != nil {
					t.Fatal(errInvoke)
				}
				if !slices.Equal(executor.planned, []string{"cred-a", "cred-b"}) || !slices.Equal(executor.Calls(), []string{"cred-b"}) {
					t.Fatalf("planned=%v executed=%v, want planning failure followed by one execution", executor.planned, executor.Calls())
				}
				executor.attemptMu.Lock()
				attempts := slices.Clone(executor.attempts)
				executor.attemptMu.Unlock()
				if len(attempts) != 1 || attempts[0].authID != "cred-b" || !attempts[0].present || attempts[0].index != 0 || attempts[0].err != nil {
					t.Fatalf("actual execution attempts = %+v, want credential b with index 0 and a live context", attempts)
				}
				if !homeMode {
					results := hook.Results()
					if len(results) != 2 || results[0].Success || !results[0].CredentialScope || !results[1].Success {
						t.Fatalf("native route failure accounting was lost: %+v", results)
					}
				}
			})
		}
	}
}

func TestProStreamUnauthorizedRefreshAllocatesNewAttempt(t *testing.T) {
	for _, failureStage := range []string{"execute_stream", "bootstrap"} {
		t.Run(failureStage, func(t *testing.T) {
			provider := "pro-stream-attempt-retry"
			id, model := "pro-stream-attempt-"+failureStage, t.Name()
			var mu sync.Mutex
			var attempts []proRouteAttempt
			var contexts []context.Context
			var tokens []string
			var refreshCalls int
			var refreshContextError error
			var refreshSawCanceledAttempt bool
			executor := &issue7745StreamExecutor{
				identifier: provider,
				refreshFn: func(ctx context.Context, auth *Auth) (*Auth, error) {
					mu.Lock()
					refreshCalls++
					refreshContextError = ctx.Err()
					refreshSawCanceledAttempt = len(contexts) == 1 && contexts[0].Err() == context.Canceled
					mu.Unlock()
					updated := auth.Clone()
					updated.Metadata["access_token"] = "new-token"
					return updated, nil
				},
				streamFn: func(ctx context.Context, auth *Auth, _ cliproxyexecutor.Request, _ cliproxyexecutor.Options) (*cliproxyexecutor.StreamResult, error) {
					index, present := coreusage.AttemptIndexFromContext(ctx)
					mu.Lock()
					attempts = append(attempts, proRouteAttempt{authID: auth.ID, index: index, present: present, err: ctx.Err()})
					contexts = append(contexts, ctx)
					token, _ := auth.Metadata["access_token"].(string)
					tokens = append(tokens, token)
					first := len(attempts) == 1
					mu.Unlock()
					cliproxyexecutor.MarkUpstreamAttempt(ctx)
					unauthorized := customStatusError{code: http.StatusUnauthorized, msg: "expired_token"}
					if first && failureStage == "execute_stream" {
						return nil, unauthorized
					}
					chunks := make(chan cliproxyexecutor.StreamChunk, 1)
					if first {
						chunks <- cliproxyexecutor.StreamChunk{Err: unauthorized}
					} else {
						chunks <- cliproxyexecutor.StreamChunk{Payload: []byte("data: {\"type\":\"response.completed\",\"response\":{\"status\":\"completed\"}}\n\n")}
					}
					close(chunks)
					return &cliproxyexecutor.StreamResult{Chunks: chunks}, nil
				},
			}
			manager := NewManager(nil, &FillFirstSelector{}, nil)
			manager.RegisterExecutor(executor)
			registry.GetGlobalRegistry().RegisterClient(id, provider, []*registry.ModelInfo{{ID: model}})
			t.Cleanup(func() { registry.GetGlobalRegistry().UnregisterClient(id) })
			if _, errRegister := manager.Register(t.Context(), &Auth{
				ID: id, Provider: provider, Status: StatusActive,
				Metadata: map[string]any{"access_token": "old-token", "refresh_token": "refresh-token"},
			}); errRegister != nil {
				t.Fatal(errRegister)
			}
			stream, errStream := manager.ExecuteStream(t.Context(), []string{provider}, cliproxyexecutor.Request{Model: model}, cliproxyexecutor.Options{Stream: true})
			if errStream != nil {
				t.Fatal(errStream)
			}
			for chunk := range stream.Chunks {
				if chunk.Err != nil {
					t.Fatal(chunk.Err)
				}
			}
			mu.Lock()
			defer mu.Unlock()
			if refreshCalls != 1 || refreshContextError != nil || !refreshSawCanceledAttempt {
				t.Fatalf("refresh calls=%d context error=%v canceled previous=%v", refreshCalls, refreshContextError, refreshSawCanceledAttempt)
			}
			if len(attempts) != 2 || len(contexts) != 2 || contexts[0] == contexts[1] || !slices.Equal(tokens, []string{"old-token", "new-token"}) {
				t.Fatalf("attempts=%+v tokens=%v, want two independent contexts using the refreshed credential", attempts, tokens)
			}
			for index, attempt := range attempts {
				if !attempt.present || attempt.index != int64(index) || attempt.err != nil || attempt.authID != id {
					t.Fatalf("attempt %d = %+v, want a live context with consecutive index and the same credential", index, attempt)
				}
			}
		})
	}
}
