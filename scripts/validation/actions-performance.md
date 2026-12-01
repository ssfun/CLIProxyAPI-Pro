# Actions performance investigation

## Measured baseline

The December 1, 2026 runs below use Core v8.1.9
`bdf40d5214b32a449547cca11cd53a1361ede83d`. The main and release runs use
customizations `af342031ab6a912543cfb00e4214acf8d0a858ba`; the preceding PR
tested the identical Git tree.

| Run | Workflow wall time | Core job | Core validation script |
| --- | ---: | ---: | ---: |
| [PR validation 46562278643](https://github.com/ssfun/CLIProxyAPI-Pro/actions/runs/46562278643) | 13m 45s | 13m 05s | 10m 20s |
| [Main validation 46564126376](https://github.com/ssfun/CLIProxyAPI-Pro/actions/runs/46564126376) | 15m 22s | 14m 34s | 12m 34s |
| [Release 46566920832](https://github.com/ssfun/CLIProxyAPI-Pro/actions/runs/46566920832) | 14m 44s | 8m 07s | 7m 37s |

Runner startup delays in these runs were only a few seconds. The release
publication job finished after 12m 32s; the subsequent backup job took 120s.
The complete workflow time should not be reported as compilation time.

### Main costs

1. The main CI candidate tests took 356s, followed by 307s of clean upstream
   tests. This accounts for 663s of the 754s validation script. Known upstream
   runtime failures cause the fallback baseline to execute on these inputs.
2. The strict credits runner overrode an unset `GOCACHE` with a separate `/tmp`
   directory. Release validation had already populated Go's default cache,
   but this override forced another compilation: 69s for the strict gate,
   versus 3–4s in CI, which explicitly exported its cache path.
3. Management's full tests and build took 75s, but its job waited for Core
   validation and the Linux binary before starting. Only the later HTTP
   contract tests actually require those Core artifacts.
4. PR and main rerun complete validation even when their tested source trees
   are equal. The previous PR lookup also depends on a run's `pull_requests`
   association list, which was empty for the inspected merged PR run.
5. Cache transfer has a measurable cost. Main restored approximately 1.6 GiB
   of Go build cache in 51s, then saved a roughly 2.0 GiB snapshot in 22s.
   The PR's module-cache upload took 72s. A cache hit is not proof that every
   current target or validation phase can reuse the restored compilation.

The eleven platform archives were already built concurrently. All of them
finished 160s before Core validation in this release, so reducing the platform
matrix would not shorten its critical path.

## Implemented changes and boundaries

### Compare only failed native packages against clean upstream

The candidate continues to run all affected packages and Pro packages with
the original race, repetition, and package-test parallelism flags. If it
fails, `plan_go_baseline.py` selects every failed native package for an
independent clean-upstream run. Each selected package still runs all of its
tests; no test-name filter is introduced. The executor and SDK integration
groups keep their existing isolation.

Build/setup failures, abnormal Go process exits, Pro-only package failures,
unknown packages, incomplete package failures, and missing native packages
cannot be authorized as known upstream runtime failures. The unchanged
comparison rejects every candidate failure absent from that fresh baseline.

Both historical CI logs select these five packages:

```text
./internal/pluginhost
./sdk/api/handlers
./sdk/api/handlers/openai
./sdk/cliproxy/auth
./internal/runtime/executor
```

Historical replay preserves all 148 PR baseline failure keys and all 150 main
baseline failure keys, with zero newly tolerated failures. A fresh local race
run of the selected packages also reproduced all 148 PR failure keys. These
checks establish comparison equivalence; local runtime is not a hosted speed
benchmark.

This optimization becomes unnecessary when the entire candidate passes and
the existing successful-candidate path can omit the baseline altogether.

### Use the caller's Go cache

The credits runner no longer assigns its own default `GOCACHE`. An explicit
caller setting is preserved; otherwise Go selects its normal default, which
is also the cache restored by setup-go. The 39 required v8.1.9 outcomes,
source-layout checks, race mode, and missing/skipped-test rejection are unchanged.

### Start complete Management validation in parallel

`build-management` runs the original full frontend tests, lint, and production
build while Core validation and platform builds run. It transfers the
validated source workspace and built HTML in a separate archive, excluding
Git metadata and `node_modules`.

The existing `validate-management` job restores that workspace and its frozen
dependencies, then runs the original HTTP contracts against candidate and
current published Core binaries. Only this successful gate creates
`management-release-asset`, which remains the image and publication input.
The intermediate workspace cannot be published as a release asset.

The tested workspace archive is 4,162,610 bytes. Local round-trip verification
preserved the content and mode of all 1,056 files, including the built HTML;
restored-source transport and SQLite-restart checks passed. Hosted transfer
and scheduling costs must be included when measuring the actual saving.

## Deferred changes

PR checkpoint reuse is deliberately not part of this change. A checkpoint's
ZIP digest and run identity establish artifact integrity, but do not establish
which historical PR base and synthetic merge were actually tested. In the
inspected run, both run and job `head_sha` identify the source commit rather
than that merge. Constructed-merge and retarget tests showed that trusting an
artifact's own claim could skip necessary validation. Existing CI routing and
main checks therefore remain in place until historical execution provenance
can be independently established.

Separate per-target build caches and reduced archive compression remain
possible follow-ups. They should be measured against cache transfer/storage
cost and the actual publication critical path before changing the workflow.
Do not remove race coverage, release HTTP contracts, complete-asset checks,
or freshness checks to obtain shorter timings.

## Verification

Repository validation exercises package selection, real shell group dispatch,
new-failure rejection, interrupted processes, and workspace transfer failures:

```sh
VALIDATION_REQUIRE_TOOLS=1 bash scripts/validation/repo.sh
```

The optimization PR records its hosted run and phase timings. The measured
baseline above is historical evidence, not a claim about the optimized run.

References:

- [GitHub cache scope and key behavior](https://docs.github.com/en/actions/reference/workflows-and-actions/dependency-caching)
- [Go test and build-cache behavior](https://pkg.go.dev/cmd/go)
