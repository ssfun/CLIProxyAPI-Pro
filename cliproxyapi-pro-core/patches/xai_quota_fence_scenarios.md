# xAI quota write identity fence

Failure scenarios written before the implementation:

1. A request captures auth A, waits at a real HTTP upstream, and completes after a same-file/same-index auth B replacement and B quota write. Its completion timestamp is newer, but SQLite must retain B's identity and quota.
2. Removing an account while its request is pending must prevent the response from recreating that account's cache.
3. Removing and registering the same subject again advances the registration epoch. The old registration's response must not change the new registration's quota.
4. Ordinary token/status refresh preserving the subject and registration epoch must still accept observations and preserve billing fields.
5. Inspection free-quota observation and inspection billing persistence from an old auth snapshot must fail the same fence as executor observations.
6. A manual PUT passes middleware identity validation, pauses before the Store write, and races a replacement. The Store must reject it and retain the new cache; client-supplied registration epochs must never override the server binding.
7. Holding the guard across the SQLite write must serialize auth mutation; reading current auth and later committing without the lock is insufficient.
8. Standalone Stores without a runtime manager retain existing identity replacement/merge behavior. Guard attachment belongs to a specific service Store so replacing the service cannot reuse an old manager.
9. An uploaded account with an opaque access token and an email only in id_token (map, JSON string, or JWT) must use the same identity for inspection, request observations, manual PUT, and the runtime guard. An email fallback supported by inspection must never be rejected by the guard or hidden by GET.

## xAI route regressions

- A CLI account can send TTS, compact and WebSocket requests to the official API. Ordinary token limits from these responses must leave its SQLite free quota untouched. An explicit free-usage exhaustion response on a trusted xAI route still updates it.
- CLI chat, SSE and image requests can legitimately return free-quota headers. Follow the actual HTTPS response origin through redirects, including when a selected transport omits `Response.Request`. Custom hosts, ports and untrusted redirect targets must not supply quota. Preserve previously installed transport decorators.
- A management billing GET or streaming probe must use the current upstream CLI identity, retain its own Accept, Content-Type and user ID, and honor credential header overrides. CLI identity must stay scoped to CLI requests.
- The v8 credential list must expose the executor's boolean route for file and runtime credentials. Explicit false, API-key defaults and disk-only OAuth defaults must agree with the executor. The dashboard must prefer that boolean over stale nested route flags while still reading older payloads.
- The first list after loading an implicit xAI OAuth file from the token store must select CLI before the watcher runs. An explicit official route and configuration API keys must keep their route. A successful official health check must retain a known credential plan.
- A successful compact response, text delta or completed response may quote the free-usage error. Its output must never become an exhausted SQLite observation. Genuine HTTP errors and failed SSE or WebSocket events must still record the error's quota details, even when an earlier message quotes different token counts.

Focused regression command (after generator replay):

```sh
go test -mod=mod -race ./internal/runtime/executor ./internal/runtime/executor/helps ./internal/api/handlers/management ./sdk/cliproxy/auth ./internal/pro/observability -run 'TestXAIRoutedExecutorHTTPAndSQLite|TestXAIWebsocketRetryQuotaSource|TestProXAIHTTPRequestIdentityOverridesStaleManagementHeaders|TestXAICredentialListReportsExecutorRoute|TestXAIStartupFileRoutesBeforeWatcher|TestXAIOfficialHealthPersistsCredentialTier|TestXAIInspectionAndManualProbeUseFinalOrigin|TestWebsocketUpgradeRejectionIsObservedOnce|TestXAIQuotaLateHTTPResponseFence|TestXAIQuotaInspectionAndManualWriteFence|TestXAIQuotaCommitSerializesReplacement|TestXAIQuotaIDTokenEmailHTTPAndSQLite|TestXAIUploadQuotaIdentityHTTPAndSQLite|TestXAIRequestObserverHTTPAndSQLiteIdentity|TestStoreMergeXAIQuotaCache|TestProQuotaEndpointPersists' -count=1 -v -json > xai-quota-fence.jsonl
```

The JSONL log records the authoritative SQLite identity/quota after each delayed writer, with channel synchronization instead of completion-order assumptions. The tests also print SQLite snapshots suitable for verification from repeated runs.
