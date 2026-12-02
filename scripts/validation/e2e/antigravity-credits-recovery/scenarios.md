# Antigravity credits recovery publication ordering

A concurrent balance refresh once published 2516 credits, then recovery cleared
the fresh hint. The runner exercises the two native recovery implementations
found in Core v8.1.8 through v8.1.11.

## Regression inputs

- Keep the top-up test and both mode names, then remove its request after balance refresh. The gate must report the missing post-top-up observation for each mode. A successful inference, a different error, an unchanged balance, or another inference HTTP call must fail the observation.
- Add an equivalent unavailable-hint check in the balance reader. Generation and validation must accept it. A legacy clear inside the recovery function, a duplicate function, or a required clear moved to another function must fail preflight.

## Native atomic recovery

The executor calls `ClearAntigravityCreditsUnavailableHintForAuthChecked` under
the credits scope lock and invalidates the cached balance after a successful
clear. The Home path uses guarded CAS operations. The runner verifies the
checked-clear, cache deletion, Home dispatch, and auth helper before running
the following upstream tests on the generated tree.

| Required behavior | Native tests |
| --- | --- |
| Preserve a concurrent available local hint | `TestClearAntigravityCreditsFailureState_DoesNotClobberConcurrentAvailableHint` |
| Clear stale local/Home cached balances without later resurrection | `TestAntigravityCreditsClearFailureStateDeletesCachedBalance`, `TestAntigravityCreditsRemovedBalanceDoesNotResurrect`, `TestAntigravityCreditsRemovedBalanceDoesNotResurrectHomeKV` |
| Preserve state after failed or unsupported Home CAS; allow retry | `TestAntigravityCreditsClearFailureStateHomeKVDeleteErrorPreservesUnavailableHint` |
| Preserve refreshes before/after Home guard CAS, including changed and identical balances and legacy writers | `TestAntigravityCreditsClearFailureStateHomeKVConcurrentRefreshDoesNotWipeFreshBalance` |
| Preserve available/fresh hints and clear expired or explicitly failed hints | `TestClearAntigravityCreditsUnavailableHintForAuth` |

The common tests above retain all individual cache-invalidation and Home CAS
error/concurrency outcomes. The top-up test declaration selects one of two
complete native contracts:

| Native behavior | Additional required tests | Required outcomes |
| --- | --- | --- |
| v8.1.8 | `TestAntigravityManagerExecuteAndStream_ToppedUpCreditsRecoverDuringQuotaCooldown`, including `execute` and `execute_stream` | 8 top-level tests + 14 named subtests = 22 |
| v8.1.9 through v8.1.11 | `TestAntigravityManagerExecuteAndStream_ToppedUpCreditsDoNotBypassQuotaCooldown` (`execute` and `execute_stream`, each with `post_top_up_cooldown`), expired-hint recovery, direct-model admission (6 cases in each mode), and terminal denial isolation (`non_stream` and `stream`) | 11 top-level tests + 30 named subtests = 41 |

The v8.1.9 contract distinguishes billing recovery from model admission. A real
HTTP top-up restores the 2516-credit hint and clears the permanent credits failure,
but an independent model cooldown must still return the original denial without
another inference request. The expired-hint test also requires a successful
HTTP balance refresh. With explicit paid-usage authorization, the direct-model
test requires successful HTTP inference with `GOOGLE_ONE_AI` credits on eligible
quota/capacity states, and zero inference calls for disabled models, permanent
unavailability, forced cooldowns, or active non-quota cooldowns. All six cases
must pass through both Execute and ExecuteStream.

Core v8.1.9 also makes explicit upstream quota denials terminal: they do not
authorize an automatic paid retry or cross-account fallback. The real HTTP
isolation test requires the original 429 after exactly one call to account A and
zero calls to account B, even when B has an available credit balance. It then
requires a separately authorized normal request to B to succeed without account
A's conversation data or a paid-credits flag. Both non-streaming and streaming
paths must pass. The old Issue8182 Manager switched-variant automatic-retry test
still expects the superseded behavior and fails on clean v8.1.9; it remains in
the full-package baseline comparison, while this runner enforces the native
explicit-admission and terminal-denial contracts. No production policy is
changed to accommodate that old expectation.

Unknown, mixed, duplicate, or incomplete layouts fail before Go runs, including
both top-up declarations together or a new declaration without its positive
recovery tests. Source anchors select the appropriate tests; they cannot
establish a successful validation result.

For the cooldown profile, a Go test overlay wraps the native Manager request helper.
Each call after top-up records a named subtest that checks the restored balance,
the returned 429 and its original cause, and the inference HTTP call count.
Removing the follow-up call leaves a required subtest missing for that mode.

`events.jsonl` and `result.json` record the selected mode, native behavior version,
command, source and test hashes, and required outcomes. The cooldown run also
saves the overlay, its Go source, and the SHA-256 of `post_top_up.go.inc`.

Run:

    python3 scripts/validation/e2e/antigravity-credits-recovery/run.py \
      --src /path/to/generated/core --output /tmp/credits-recovery-proof

Add `--race` for race detection or `--count N` to repeat the selected tests.
Each repetition must pass every required outcome for the selected version.

## Required-test gate failures (recorded before the gate change)

The runner rejects a successful process exit when any required test or named
subtest is absent, skipped, or has fewer passes than the requested count.
Any skipped descendant of a selected test also fails the gate. A fail event or
nonzero process exit still fails the run. The runner unit tests exercise every
required missing or skipped outcome, repetition counts, and rejection of legacy,
mixed, and partial layouts before launching Go.
