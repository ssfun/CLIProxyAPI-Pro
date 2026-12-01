# Antigravity credits recovery publication ordering

The original regression left an unknown hint after successful Manager credit
recovery, although loadCodeAssist returned 2516 credits. The runner supports the
legacy observation point and the native atomic implementations present in
Core v8.1.8 and v8.1.9. All supported layouts require behavioral tests to execute
and pass.

Failure cases to verify:

1. Recovery reads an expired unavailable hint; an HTTP balance refresh publishes
   2516 credits before recovery invalidates its old observation. Preserve 2516.
2. Recovery removes an explicit failure and reads a fresh unavailable hint; the
   same concurrent publication must survive.
3. A newer unavailable balance publication must also survive old invalidation.
4. With no concurrent publication, expired hints and explicit failure hints still
   become unknown; fresh unavailable hints without an explicit failure survive.
5. Missing/blank IDs must remain harmless. Home mode must compare the exact stored
   value and use the existing server CAS; a CAS failure must not fall back to SET.
6. Run the native Manager Execute and ExecuteStream contracts for the recognized
   upstream version, including real HTTP recovery and its cooldown boundaries.

For the legacy implementation, the isolated concurrency reproducer uses a Go overlay containing only a scheduling
barrier after recovery reads its hint. A real HTTP loadCodeAssist response completes
in another goroutine before the recovery continues. No production hook or delay is
installed. The same fixture and barrier run against both unmodified and repaired
legacy sources.

## Native atomic recovery

Core v8.1.8 and v8.1.9 call
`ClearAntigravityCreditsUnavailableHintForAuthChecked` under its credits scope
lock and invalidates the cached balance only when the atomic clear succeeds.
Its Home path uses guarded CAS operations. The old observation barrier is no
longer an appropriate injection point.

When the exact native checked-clear/cache-delete and Home dispatch anchors, auth
helper declaration, and required native test declarations are present, the runner
executes the upstream tests directly without an overlay or source mutation:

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
| v8.1.9 | `TestAntigravityManagerExecuteAndStream_ToppedUpCreditsDoNotBypassQuotaCooldown` (`execute`, `execute_stream`); `TestMaybeRefreshAntigravityCreditsHint_RefreshesExpiredHintAndRecoversCredits`; `TestAntigravityManagerCreditsFallback_SwitchedVariantRecoversDespiteSourceModelCooldown_Issue8182` (`execute`, `stream`) | 10 top-level tests + 16 named subtests = 26 |

The v8.1.9 contract distinguishes billing recovery from model admission. A real
HTTP top-up restores the 2516-credit hint and clears the permanent credits failure,
but an independent model cooldown must still return the original denial without
another inference request. The expired-hint test also requires a successful
HTTP balance refresh. The switched-variant test requires successful Manager
Execute and ExecuteStream recovery on the actual eligible target model despite a
concurrent cooldown on the source variant: exactly two inference requests, with
paid credits enabled only on the retry. These positive recovery checks accompany
the no-bypass contract.

Unknown, mixed, duplicate, or incomplete layouts fail before Go runs, including
both top-up declarations together or a new declaration without its positive
recovery tests. Source anchors select the appropriate tests; they cannot
establish a successful validation result.

`events.jsonl` and `result.json` record the selected mode, native behavior version,
command, source/test hashes, and required outcomes. Native runs do not claim to
execute the legacy overlay fixture.

Run:

    python3 scripts/validation/e2e/antigravity-credits-recovery/run.py \
      --src /path/to/generated/core --output /tmp/credits-recovery-proof

Add `--race` for race detection or `--count N` to repeat the selected tests.
The runner runs these bounded integration scenarios and the Manager regression,
not the full E2E suite.

## Required-test gate failures (recorded before the gate change)

The runner rejects a successful process exit when any required test or named
subtest is absent, skipped, or has fewer passes than the requested count.
Any skipped descendant of a selected test also fails the gate. A fail event or
nonzero process exit still fails the run. The runner unit tests exercise every
required missing/skipped outcome, repetition counts, unknown/partial layouts,
and cleanup of the legacy placeholder on both success and failure.
