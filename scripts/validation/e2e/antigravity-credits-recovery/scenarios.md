# Antigravity credits recovery publication ordering

The original regression left an unknown hint after successful Manager credit
recovery, although loadCodeAssist returned 2516 credits. The runner supports the
legacy observation point and the native atomic implementation present in
Core v8.1.8. Both modes require behavioral tests to execute and pass.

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
6. Run the unchanged real Manager Execute and ExecuteStream top-up recovery test.

For the legacy implementation, the isolated concurrency reproducer uses a Go overlay containing only a scheduling
barrier after recovery reads its hint. A real HTTP loadCodeAssist response completes
in another goroutine before the recovery continues. No production hook or delay is
installed. The same fixture and barrier run against both unmodified and repaired
legacy sources.

## Native atomic recovery

Core v8.1.8 calls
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
| Recover through real HTTP after top-up during quota cooldown | `TestAntigravityManagerExecuteAndStream_ToppedUpCreditsRecoverDuringQuotaCooldown` |

The required native outcomes include the individual cache-invalidation, Home
CAS error/concurrency, and HTTP execute/stream subtests. Unknown, mixed, or
incomplete layouts fail before Go runs. Source anchors select the appropriate
tests; they cannot establish a successful validation result.

`events.jsonl` and `result.json` record the selected mode, command, source/test
hashes, and required outcomes. Native runs do not claim to execute the legacy
overlay fixture.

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
