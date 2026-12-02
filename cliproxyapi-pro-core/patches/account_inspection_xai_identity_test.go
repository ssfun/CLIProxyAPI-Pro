package management

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/router-for-me/CLIProxyAPI/v6/internal/config"
	"github.com/router-for-me/CLIProxyAPI/v6/internal/embeddedusage"
	upstreamexecutor "github.com/router-for-me/CLIProxyAPI/v6/internal/runtime/executor"
	fileauth "github.com/router-for-me/CLIProxyAPI/v6/sdk/auth"
	coreauth "github.com/router-for-me/CLIProxyAPI/v6/sdk/cliproxy/auth"
)

// Written before implementation: a real same-name auth-file upload must bind
// SQLite reads and merged writes to its subject, never its filename/index.
// Token refresh and cosmetic labels must retain that subject's observations;
// legacy/unbound data must be replaced by fresh evidence without promotion.
func TestXAIUploadQuotaIdentityHTTPAndSQLite(t *testing.T) {
	for _, tc := range []struct {
		name, oldSubject, newSubject, oldEmail, newEmail string
		reuse, legacy, tokenSubject                      bool
	}{
		{name: "different subject and email", oldSubject: "old", newSubject: "new", oldEmail: "old@example.test", newEmail: "new@example.test"},
		{name: "different subject same email", oldSubject: "old", newSubject: "new", oldEmail: "same@example.test", newEmail: "same@example.test"},
		{name: "same subject changed email and name", oldSubject: "same", newSubject: "same", oldEmail: "old@example.test", newEmail: "new@example.test", reuse: true},
		{name: "jwt subject token refresh", oldSubject: "same", newSubject: "same", reuse: true, tokenSubject: true},
		{name: "email fallback", oldEmail: "SAME@example.test", newEmail: "same@example.test", reuse: true},
		{name: "missing identity"},
		{name: "legacy fingerprint", oldSubject: "same", newSubject: "same", legacy: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := startProQuotaTestService(t)
			manager := coreauth.NewManager(nil, nil, nil)
			h := NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: t.TempDir()}, manager)
			upload := func(subject, email, name, tokenSuffix string) accountInspectionAccount {
				t.Helper()
				metadata := map[string]any{"type": "xai", "using_api": false, "access_token": "token-" + tokenSuffix, "name": name}
				if email != "" {
					metadata["email"] = email
				}
				if subject != "" {
					if tc.tokenSubject {
						claims, _ := json.Marshal(map[string]any{"sub": subject, "tier": 0, "jti": tokenSuffix})
						metadata["access_token"] = "header." + base64.RawURLEncoding.EncodeToString(claims) + ".signature"
					} else {
						metadata["sub"] = subject
					}
				}
				body, _ := json.Marshal(metadata)
				rec := httptest.NewRecorder()
				c, _ := gin.CreateTestContext(rec)
				c.Request = httptest.NewRequest(http.MethodPost, "/v0/management/auth-files?name=same.json", strings.NewReader(string(body))).WithContext(ctx)
				c.Request.Header.Set("Content-Type", "application/json")
				h.UploadAuthFile(c)
				if rec.Code != http.StatusOK {
					t.Fatalf("upload status=%d body=%s", rec.Code, rec.Body.String())
				}
				return accountFromAuth(manager.List()[0])
			}
			old := upload(tc.oldSubject, tc.oldEmail, "Old display", "old")
			if err := persistQuotaState(ctx, old, quotaSuccessState(map[string]any{"billing": map[string]any{
				"planType": "free", "planLabel": "Old Plan", "freeQuota": map[string]any{"exhausted": true, "observedAt": 100},
			}})); err != nil {
				t.Fatal(err)
			}
			oldEntries, err := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
			if err != nil || len(oldEntries) != 1 {
				t.Fatalf("old entries=%v err=%v", oldEntries, err)
			}
			if tc.legacy {
				entry := oldEntries[0]
				entry.IdentityFingerprint = "legacy-filename-email-label"
				if err := embeddedusage.SetQuotaCache(ctx, entry); err != nil {
					t.Fatal(err)
				}
			}
			account := upload(tc.newSubject, tc.newEmail, "New display", "new")
			billing := mergeCachedXAIFreeQuota(ctx, account, map[string]any{"planType": "free", "usagePercent": 0})
			if (billing["freeQuota"] != nil) != tc.reuse {
				t.Fatalf("upload inherited wrong quota: billing=%v reuse=%v", billing, tc.reuse)
			}
			if err := persistQuotaState(ctx, account, quotaSuccessState(map[string]any{"billing": billing})); err != nil {
				t.Fatal(err)
			}
			entries, err := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
			if err != nil || len(entries) != 1 {
				t.Fatalf("entries=%v err=%v", entries, err)
			}
			var state map[string]any
			if err := json.Unmarshal(entries[0].Data, &state); err != nil {
				t.Fatal(err)
			}
			persisted := firstMap(state, "billing")
			if (persisted["freeQuota"] != nil) != tc.reuse || (persisted["planLabel"] != nil) != tc.reuse {
				t.Fatalf("wrong persisted identity data: %s", entries[0].Data)
			}
			if tc.reuse && oldEntries[0].IdentityFingerprint != entries[0].IdentityFingerprint {
				t.Fatal("stable identity changed during token/label refresh")
			}
			beforeObservation := entries[0].IdentityFingerprint
			_ = observeAccountXAIQuota(ctx, account, "grok-free", accountInspectionHTTPResult{
				StatusCode: http.StatusOK, Header: http.Header{"X-Ratelimit-Limit-Tokens": {"100"}, "X-Ratelimit-Remaining-Tokens": {"40"}},
			})
			observedEntries, err := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
			if err != nil || len(observedEntries) != 1 {
				t.Fatalf("observed entries=%v err=%v", observedEntries, err)
			}
			if observedEntries[0].IdentityFingerprint != beforeObservation {
				t.Fatal("observation and inspection used different identities")
			}
			t.Logf("uploaded=%s identity=%s persisted=%s observation=%s at=%s", account.FileName, beforeObservation, entries[0].Data, observedEntries[0].Data, time.Now().UTC().Format(time.RFC3339))
		})
	}
}

// Failure contract before the HTTP binding adapter: manual quota writes must
// carry their original observation identity, reject missing/stale identities,
// and merge with request observations only for the currently registered user.
func TestXAIQuotaCacheBindingHTTPAndSQLite(t *testing.T) {
	for _, tc := range []struct {
		name                                string
		missing, replaced, unknown, hydrate bool
	}{
		{name: "manual observer inspection same identity"},
		{name: "missing binding", missing: true},
		{name: "stale upload completion", replaced: true},
		{name: "unknown auth", unknown: true},
		{name: "hydrate after replacement", replaced: true, hydrate: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := startProQuotaTestService(t)
			manager := coreauth.NewManager(nil, nil, nil)
			h := NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: t.TempDir()}, manager)
			upload := func(subject string) accountInspectionAccount {
				t.Helper()
				rec := httptest.NewRecorder()
				c, _ := gin.CreateTestContext(rec)
				c.Request = httptest.NewRequest(http.MethodPost, "/v0/management/auth-files?name=same.json", strings.NewReader(`{"type":"xai","sub":"`+subject+`","email":"same@example.test","using_api":false,"access_token":"opaque"}`)).WithContext(ctx)
				c.Request.Header.Set("Content-Type", "application/json")
				h.UploadAuthFile(c)
				if rec.Code != http.StatusOK {
					t.Fatalf("upload=%d %s", rec.Code, rec.Body.String())
				}
				return accountFromAuth(manager.List()[0])
			}
			old := upload("old-subject")
			if err := persistQuotaState(ctx, old, quotaSuccessState(map[string]any{"billing": map[string]any{"planLabel": "Old Plan", "freeQuota": map[string]any{"exhausted": true, "observedAt": 100}}})); err != nil {
				t.Fatal(err)
			}
			oldEntries, _ := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
			account := old
			if tc.replaced {
				account = upload("new-subject")
			}
			router := gin.New()
			embeddedusage.RegisterGinRoutes(router.Group("/v0/management/usage", h.BindQuotaCacheIdentity))
			if tc.hydrate {
				rec := httptest.NewRecorder()
				router.ServeHTTP(rec, httptest.NewRequest(http.MethodGet, "/v0/management/usage/quota-cache?provider=xai", nil).WithContext(ctx))
				var response struct {
					Items []embeddedusage.QuotaCacheEntry `json:"items"`
				}
				_ = json.Unmarshal(rec.Body.Bytes(), &response)
				if rec.Code != http.StatusOK || len(response.Items) != 0 {
					t.Fatalf("stale identity hydrated: status=%d body=%s", rec.Code, rec.Body.String())
				}
				return
			}
			fingerprint, fileName := oldEntries[0].IdentityFingerprint, "same.json"
			if tc.missing {
				fingerprint = ""
			}
			if tc.unknown {
				fileName = "unknown.json"
			}
			body, _ := json.Marshal(map[string]any{"provider": "xai", "fileName": fileName, "identityFingerprint": fingerprint, "data": quotaSuccessState(map[string]any{"billing": map[string]any{"planType": "free", "usagePercent": 0}})})
			rec := httptest.NewRecorder()
			request := httptest.NewRequest(http.MethodPut, "/v0/management/usage/quota-cache", strings.NewReader(string(body))).WithContext(ctx)
			request.Header.Set("Content-Type", "application/json")
			router.ServeHTTP(rec, request)
			if tc.missing || tc.replaced || tc.unknown {
				if rec.Code != http.StatusConflict {
					t.Fatalf("unbound/stale write accepted: status=%d body=%s", rec.Code, rec.Body.String())
				}
				entries, _ := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
				if len(entries) != 1 || string(entries[0].Data) != string(oldEntries[0].Data) {
					t.Fatalf("rejected write modified cache: %v", entries)
				}
				return
			}
			if rec.Code != http.StatusOK {
				t.Fatalf("manual write=%d %s", rec.Code, rec.Body.String())
			}
			_ = observeAccountXAIQuota(ctx, account, "grok-free", accountInspectionHTTPResult{StatusCode: http.StatusOK, Header: http.Header{"X-Ratelimit-Limit-Tokens": {"100"}, "X-Ratelimit-Remaining-Tokens": {"40"}}})
			billing := mergeCachedXAIFreeQuota(ctx, account, map[string]any{"planType": "free"})
			if err := persistQuotaState(ctx, account, quotaSuccessState(map[string]any{"billing": billing})); err != nil {
				t.Fatal(err)
			}
			entries, _ := embeddedusage.GetQuotaCache(ctx, "xai", "same.json")
			var state map[string]any
			_ = json.Unmarshal(entries[0].Data, &state)
			persisted := firstMap(state, "billing")
			free := firstMap(persisted, "freeQuota")
			if persisted["planLabel"] != "Old Plan" || free["remainingTokens"] != float64(40) || entries[0].IdentityFingerprint != fingerprint {
				t.Fatalf("same identity lost data: %s", entries[0].Data)
			}
			t.Logf("manual→observer→inspection fingerprint=%s state=%s", fingerprint, entries[0].Data)
		})
	}
}

// Official API config auths legitimately have only Attributes.api_key. Their
// exact credential must support a bound manual cache, while rotation creates a
// new identity and wholly missing credentials remain unbound.
func TestXAIAPIKeyQuotaCacheIdentityHTTPAndSQLite(t *testing.T) {
	for _, tc := range []struct {
		name                                        string
		attributeKey, opaqueToken, rotated, missing bool
	}{
		{name: "official API key", attributeKey: true},
		{name: "official API key rotated", attributeKey: true, rotated: true},
		{name: "opaque OAuth token", opaqueToken: true},
		{name: "opaque OAuth token rotated", opaqueToken: true, rotated: true},
		{name: "no credential", missing: true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			ctx := startProQuotaTestService(t)
			manager := coreauth.NewManager(nil, nil, nil)
			auth := &coreauth.Auth{ID: "key-auth", Provider: "xai", Label: "xai-apikey", Attributes: map[string]string{"using_api": "true"}}
			if tc.attributeKey {
				auth.Attributes["api_key"] = "exact-key"
			}
			if tc.opaqueToken {
				auth.Metadata = map[string]any{"access_token": "exact-token"}
				auth.Attributes["using_api"] = "false"
			}
			registered, err := manager.Register(ctx, auth)
			if err != nil {
				t.Fatal(err)
			}
			account := accountFromAuth(registered)
			fingerprint := xaiAccountQuotaIdentityFingerprint(account)
			if (fingerprint == "") != tc.missing {
				t.Fatalf("credential identity missing=%v fingerprint=%q", tc.missing, fingerprint)
			}
			if !tc.missing {
				if err := persistQuotaState(ctx, account, quotaSuccessState(map[string]any{"billing": map[string]any{"planLabel": "API Health"}})); err != nil {
					t.Fatal(err)
				}
			}
			if tc.rotated {
				next := registered.Clone()
				if tc.attributeKey {
					next.Attributes["api_key"] = "different-key"
				} else {
					next.Metadata["access_token"] = "different-token"
				}
				if _, err := manager.Register(ctx, next); err != nil {
					t.Fatal(err)
				}
			}
			h := NewHandlerWithoutConfigFilePath(&config.Config{AuthDir: t.TempDir()}, manager)
			router := gin.New()
			embeddedusage.RegisterGinRoutes(router.Group("/v0/management/usage", h.BindQuotaCacheIdentity))
			body, _ := json.Marshal(map[string]any{"provider": "xai", "fileName": account.FileName, "identityFingerprint": fingerprint, "data": quotaSuccessState(map[string]any{"billing": map[string]any{"planType": "paid"}})})
			rec := httptest.NewRecorder()
			router.ServeHTTP(rec, httptest.NewRequest(http.MethodPut, "/v0/management/usage/quota-cache", strings.NewReader(string(body))).WithContext(ctx))
			want := http.StatusOK
			if tc.rotated || tc.missing {
				want = http.StatusConflict
			}
			if rec.Code != want {
				t.Fatalf("PUT status=%d want=%d body=%s", rec.Code, want, rec.Body.String())
			}
			entries, err := embeddedusage.GetQuotaCache(ctx, "xai", account.FileName)
			if err != nil {
				t.Fatal(err)
			}
			if tc.missing {
				if len(entries) != 0 {
					t.Fatalf("unbound credential wrote cache: %+v", entries)
				}
				return
			}
			if len(entries) != 1 || entries[0].IdentityFingerprint != fingerprint {
				t.Fatalf("credential binding lost: %+v", entries)
			}
			t.Logf("shape=%s fingerprint=%s PUT=%d data=%s", tc.name, fingerprint, rec.Code, entries[0].Data)
		})
	}
}

func TestXAICredentialListReportsExecutorRoute(t *testing.T) {
	cfg := &config.Config{AuthDir: t.TempDir()}
	manager := coreauth.NewManager(nil, nil, nil)
	live := NewHandlerWithoutConfigFilePath(cfg, manager)
	disk := NewHandlerWithoutConfigFilePath(cfg, nil)
	for _, tc := range []struct {
		name, raw, kind, attr string
		live, disk            bool
	}{
		{"oauth", `{"type":"xai"}`, "oauth", "", false, false},
		{"api", `{"type":"xai","using_api":"true"}`, "oauth", "", true, true},
		{"overridden", `{"type":"xai","using_api":true}`, "oauth", "false", false, true},
		{"config-key", `{"type":"xai","using_api":42}`, "api_key", "", true, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			id := tc.name + ".json"
			path := filepath.Join(cfg.AuthDir, id)
			if err := os.WriteFile(path, []byte(tc.raw), 0600); err != nil {
				t.Fatal(err)
			}
			var meta map[string]any
			if err := json.Unmarshal([]byte(tc.raw), &meta); err != nil {
				t.Fatal(err)
			}
			if _, err := manager.Register(coreauth.WithSkipPersist(t.Context()), &coreauth.Auth{ID: id, FileName: id, Provider: "xai", Metadata: meta, Attributes: map[string]string{"auth_kind": tc.kind, "using_api": tc.attr, "path": path}}); err != nil {
				t.Fatal(err)
			}
			for _, check := range []struct {
				h        *Handler
				v8, want bool
			}{{live, true, tc.live}, {disk, true, tc.disk}, {live, false, false}, {disk, false, false}} {
				rec := httptest.NewRecorder()
				c, _ := gin.CreateTestContext(rec)
				c.Set(ConfigV8ContextKey, check.v8)
				c.Request = httptest.NewRequest(http.MethodGet, "/credentials?name="+id, nil)
				check.h.ListAuthFiles(c)
				var body struct{ Files []map[string]any }
				if err := json.Unmarshal(rec.Body.Bytes(), &body); err != nil || rec.Code != 200 || len(body.Files) != 1 {
					t.Fatalf("list: status=%d rows=%v err=%v", rec.Code, body, err)
				}
				route, ok := body.Files[0]["using_api"].(bool)
				if ok != check.v8 || route != check.want {
					t.Fatalf("v8=%t live=%t using_api=%v, want present=%t value=%t", check.v8, check.h == live, body.Files[0]["using_api"], check.v8, check.want)
				}
			}
		})
	}
}

func TestXAIStartupFileRoutesBeforeWatcher(t *testing.T) {
	cfg := &config.Config{AuthDir: t.TempDir()}
	store := fileauth.NewFileTokenStore()
	store.SetBaseDir(cfg.AuthDir)
	for name, flags := range map[string]string{"implicit.json": "", "official.json": `,"using_api":true`, "cli.json": `,"using_api":false`} {
		if err := os.WriteFile(filepath.Join(cfg.AuthDir, name), []byte(`{"type":"xai","access_token":"fixture"`+flags+`}`), 0600); err != nil {
			t.Fatal(err)
		}
	}
	rows, err := store.List(t.Context())
	if err != nil || len(rows) != 3 {
		t.Fatalf("loaded %d rows: %v", len(rows), err)
	}
	for _, row := range rows {
		if got, want := xaiInspectionUsingAPI(row), row.FileName == "official.json"; got != want {
			t.Errorf("%s initial executor using_api=%t, want %t", row.FileName, got, want)
		}
	}
}

type xaiQuotaProbeTransport func(*http.Request) (*http.Response, error)

func TestXAIOfficialHealthPersistsCredentialTier(t *testing.T) {
	ctx := withInspectionProbeTrigger(startProQuotaTestService(t), inspectionTriggerManual)
	manager := coreauth.NewManager(nil, nil, nil)
	manager.RegisterExecutor(&xaiInspectionRoutingExecutor{})
	scheduler := &accountInspectionScheduler{h: &Handler{authManager: manager}}
	for _, tc := range []struct {
		name string
		deep bool
	}{{"chat", false}, {"responses", true}} {
		t.Run(tc.name, func(t *testing.T) {
			name := tc.name + ".json"
			token := "fixture." + base64.RawURLEncoding.EncodeToString([]byte(`{"sub":"fixture","tier":0}`)) + ".fixture"
			auth, err := manager.Register(coreauth.WithSkipPersist(ctx), &coreauth.Auth{ID: name, FileName: name, Provider: "xai", Metadata: map[string]any{"access_token": token, "using_api": true}})
			if err != nil {
				t.Fatal(err)
			}
			_, _, err = scheduler.inspectXAI(ctx, accountFromAuth(auth), accountInspectionSettings{Timeout: 3000, XAIDeepProbeEnabled: tc.deep})
			if err != nil {
				t.Fatal(err)
			}
			state, found, err := embeddedusage.GetXAIQuotaState(ctx, name)
			billing := firstMap(state, "billing")
			if err != nil || !found || billing["planType"] != "free" || billing["mode"] != "paid-health" {
				t.Fatalf("official health cache=%+v err=%v", billing, err)
			}
		})
	}
}

func (f xaiQuotaProbeTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestXAIInspectionAndManualProbeUseFinalOrigin(t *testing.T) {
	ctx := startProQuotaTestService(t)
	cfg := &config.Config{AuthDir: t.TempDir()}
	manager := coreauth.NewManager(nil, nil, nil)
	manager.RegisterExecutor(upstreamexecutor.NewXAIExecutor(cfg))
	h := NewHandlerWithoutConfigFilePath(cfg, manager)
	scheduler := &accountInspectionScheduler{h: h}
	const cli = "https://cli-chat-proxy.grok.com/v1/responses"
	for _, tc := range []struct {
		name, base, redirect, body string
		want                       bool
	}{
		{name: "cli", want: true}, {name: "redirect", redirect: "https://api.x.ai/v1/responses"}, {name: "custom", base: "https://gateway.test/v1"},
		{name: "redirect quoted output", redirect: "https://api.x.ai/v1/responses", body: `data: {"type":"response.output_text.delta","delta":"subscription:free-usage-exhausted"}`},
		{name: "redirect provider failure", redirect: "https://api.x.ai/v1/responses", want: true,
			body: "data: {\"type\":\"response.output_text.delta\",\"delta\":\"tokens (actual/limit): 1/2\"}\n\ndata: {\"type\":\"response.failed\",\"response\":{\"error\":{\"code\":\"subscription:free-usage-exhausted\",\"message\":\"tokens (actual/limit): 100/100\"}}}\n\n"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			auth, err := manager.Register(coreauth.WithSkipPersist(ctx), &coreauth.Auth{ID: tc.name + ".json", FileName: tc.name + ".json", Provider: "xai", Attributes: map[string]string{"auth_kind": "oauth", "base_url": tc.base}, Metadata: map[string]any{"sub": tc.name, "access_token": "fixture"}})
			if err != nil {
				t.Fatal(err)
			}
			rt := xaiQuotaProbeTransport(func(req *http.Request) (*http.Response, error) {
				status, body := 200, "data: {\"type\":\"response.completed\",\"response\":{\"status\":\"completed\"}}\n\n"
				if tc.body != "" {
					body = tc.body
				}
				header := http.Header{"X-Ratelimit-Limit-Tokens": {"100"}, "X-Ratelimit-Remaining-Tokens": {"65"}}
				if tc.redirect != "" && req.URL.String() == cli {
					status = http.StatusTemporaryRedirect
					header.Set("Location", tc.redirect)
				}
				return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: header}, nil
			})
			callCtx := context.WithValue(ctx, "cliproxy.roundtripper", rt)
			probe := scheduler.runXAIResponsesProbe(callCtx, accountFromAuth(auth), accountInspectionSettings{Timeout: 3000}, "grok-free", false)
			if probe.err != nil || probe.resp.StatusCode != 200 || (probe.freeQuota != nil) != tc.want {
				t.Fatalf("inspection=%+v", probe)
			}
			if tc.name == "redirect provider failure" && probe.freeQuota["limitTokens"] != int64(100) {
				t.Fatalf("error quota=%+v", probe.freeQuota)
			}
			_, found, err := embeddedusage.GetXAIQuotaState(ctx, auth.FileName)
			if err != nil || found != tc.want {
				t.Fatalf("SQLite found=%v err=%v", found, err)
			}
			data, _ := json.Marshal(map[string]any{"auth_index": auth.Index, "method": "POST", "url": cli, "useExecutor": true})
			rec := httptest.NewRecorder()
			c, _ := gin.CreateTestContext(rec)
			c.Set(ConfigV8ContextKey, true)
			c.Request = httptest.NewRequest(http.MethodPost, "/v8/management/requests/api-call", strings.NewReader(string(data))).WithContext(callCtx)
			h.APICall(c)
			var reply struct {
				Status int   `json:"status_code"`
				CLI    *bool `json:"xai_cli_quota_source"`
			}
			if err := json.Unmarshal(rec.Body.Bytes(), &reply); err != nil || rec.Code != 200 || reply.Status != 200 || reply.CLI == nil || *reply.CLI != tc.want {
				t.Fatalf("manual probe: %s err=%v", rec.Body, err)
			}
		})
	}
}
