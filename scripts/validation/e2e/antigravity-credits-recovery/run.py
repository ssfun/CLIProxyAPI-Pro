#!/usr/bin/env python3
"""Validate each supported native credits recovery implementation with its upstream tests."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import textwrap

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / 'cliproxyapi-pro-core/patches'))
from antigravity_credits_contract import go_function, require_native_credits_recovery


EXECUTOR = 'internal/runtime/executor'
AUTH = 'sdk/cliproxy/auth'
CREDITS_TEST = EXECUTOR + '/antigravity_executor_credits_test.go'
NATIVE_AUTH = 'func ClearAntigravityCreditsUnavailableHintForAuthChecked(auth *Auth, clearFresh bool) bool {'
TOP_UP = 'TestAntigravityManagerExecuteAndStream_ToppedUpCreditsRecoverDuringQuotaCooldown'
TOP_UP_COOLDOWN = 'TestAntigravityManagerExecuteAndStream_ToppedUpCreditsDoNotBypassQuotaCooldown'
EXPIRED_HINT_RECOVERY = 'TestMaybeRefreshAntigravityCreditsHint_RefreshesExpiredHintAndRecoversCredits'
DIRECT_MODEL_CREDITS_ADMISSION = 'TestAntigravityExecutorDirectModelCreditsAdmission_Issue8182'
TERMINAL_DENIAL_ISOLATION = 'TestAntigravityCreditsFallbackDoesNotSendAcrossAccounts'
NATIVE_TEST_SOURCES = {
    CREDITS_TEST: {
        'TestClearAntigravityCreditsFailureState_DoesNotClobberConcurrentAvailableHint',
        TOP_UP,
    },
    EXECUTOR + '/antigravity_credits_cache_resurrection_test.go': {
        'TestAntigravityCreditsRemovedBalanceDoesNotResurrect',
        'TestAntigravityCreditsRemovedBalanceDoesNotResurrectHomeKV',
        'TestAntigravityCreditsClearFailureStateDeletesCachedBalance',
        'TestAntigravityCreditsClearFailureStateHomeKVDeleteErrorPreservesUnavailableHint',
        'TestAntigravityCreditsClearFailureStateHomeKVConcurrentRefreshDoesNotWipeFreshBalance',
    },
    AUTH + '/antigravity_credits_test.go': {
        'TestClearAntigravityCreditsUnavailableHintForAuth',
    },
}
NATIVE_SUBTESTS = {
    'TestAntigravityCreditsClearFailureStateDeletesCachedBalance': (
        'standalone', 'home_kv', 'after_permanent_failure_reset',
    ),
    'TestAntigravityCreditsClearFailureStateHomeKVDeleteErrorPreservesUnavailableHint': (
        'expired_unavailable_hint',
        'permanent_failure_retains_retry_state_on_invalidation_error',
        'unsupported_CAS_does_not_blindly_delete_balance_or_clear_hint',
        'transient_hint_recheck_error_after_CAS_mismatch_retains_failure_state',
    ),
    'TestAntigravityCreditsClearFailureStateHomeKVConcurrentRefreshDoesNotWipeFreshBalance': (
        'refresh_completes_before_guard_CAS',
        'refresh_completes_after_guard_CAS_before_balance_invalidation_with_changed_amount',
        'refresh_completes_after_guard_CAS_before_balance_invalidation_with_identical_amount',
        'rolling_upgrade_unversioned_legacy_balance_with_identical_amount',
        'refresh_skips_balance_write_when_hint_write_fails_in_Home_KV',
    ),
    TOP_UP: ('execute', 'execute_stream'),
}
NATIVE_V819_TEST_SOURCES = {
    **NATIVE_TEST_SOURCES,
    CREDITS_TEST: (
        NATIVE_TEST_SOURCES[CREDITS_TEST] - {TOP_UP}
    ) | {TOP_UP_COOLDOWN, EXPIRED_HINT_RECOVERY},
    EXECUTOR + '/antigravity_executor_issue8182_test.go': {DIRECT_MODEL_CREDITS_ADMISSION},
    EXECUTOR + '/antigravity_failover_e2e_test.go': {TERMINAL_DENIAL_ISOLATION},
}
NATIVE_V819_SUBTESTS = {
    **{parent: children for parent, children in NATIVE_SUBTESTS.items() if parent != TOP_UP},
    TOP_UP_COOLDOWN: ('execute', 'execute_stream', 'execute/post_top_up_cooldown', 'execute_stream/post_top_up_cooldown'),
    DIRECT_MODEL_CREDITS_ADMISSION: tuple(
        mode + '/' + case
        for mode in ('execute', 'stream')
        for case in (
            'model_status_disabled',
            'permanent_unavailability',
            'forced_model_cooldown',
            'active_non_quota_cooldown_403',
            'eligible_quota_429_cooldown',
            'eligible_capacity_503_cooldown',
        )
    ),
    TERMINAL_DENIAL_ISOLATION: ('non_stream', 'stream'),
}


def checked_native_sources(src, code):
    """Recognize either known native behavior and require its complete test set."""
    require_native_credits_recovery(code)
    sources = {}

    def read_source(relative):
        path = src / relative
        if not path.is_file():
            raise SystemExit('incomplete native credits recovery layout: missing ' + relative)
        sources[relative] = path.read_text()
        return sources[relative]

    credits_tests = read_source(CREDITS_TEST)
    top_up_layout = tuple(credits_tests.count('func ' + name + '(t *testing.T) {')
                          for name in (TOP_UP, TOP_UP_COOLDOWN))
    if top_up_layout == (1, 0):
        behavior, test_sources, subtests = 'v8.1.8', NATIVE_TEST_SOURCES, NATIVE_SUBTESTS
    elif top_up_layout == (0, 1):
        behavior, test_sources, subtests = 'v8.1.9', NATIVE_V819_TEST_SOURCES, NATIVE_V819_SUBTESTS
    else:
        raise SystemExit('unsupported or ambiguous native credits recovery coverage: top-up behavior')
    for relative in sorted({AUTH + '/antigravity_credits.go', *test_sources} - sources.keys()):
        read_source(relative)
    if sources[AUTH + '/antigravity_credits.go'].count(NATIVE_AUTH) != 1:
        raise SystemExit('incomplete native credits recovery layout: missing atomic hint helper')
    for relative, tests in test_sources.items():
        for name in sorted(tests):
            declaration = 'func ' + name + '(t *testing.T) {'
            if sources[relative].count(declaration) != 1:
                raise SystemExit('incomplete native credits recovery coverage: ' + name)
    return sources, behavior, test_sources, subtests


def observe_top_up_requests(src, out, source):
    body = go_function(source, TOP_UP_COOLDOWN)
    first_request = '\t\t\terrDenied := run('
    if body.count(first_request) != 1:
        raise SystemExit('unsupported native credits recovery coverage: missing unique Manager request setup')
    probe = Path(__file__).with_name('post_top_up.go.inc').read_bytes()
    observed = body.replace(first_request, textwrap.indent(probe.decode(), '\t\t\t') + first_request, 1)
    backing = out / 'observed-credits-test.go.txt'
    backing.write_text(source.replace(body, observed, 1))
    overlay = out / 'overlay.json'
    overlay.write_text(json.dumps({'Replace': {str(src / CREDITS_TEST): str(backing)}}) + '\n')
    return overlay, hashlib.sha256(probe).hexdigest()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--src', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--count', type=int, default=1)
    parser.add_argument('--race', action='store_true')
    args = parser.parse_args()
    if args.count < 1:
        parser.error('--count must be positive')
    src, out = args.src.resolve(), args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    relative = EXECUTOR + '/antigravity_executor_credits.go'
    code = (src / relative).read_text()
    sources, native_behavior, test_sources, subtests = checked_native_sources(src, code)
    sources[relative] = code
    top_level = set().union(*test_sources.values())
    required = top_level | {
        parent + '/' + child
        for parent, children in subtests.items() for child in children
    }

    command = ['go', 'test', '-json', '-timeout=120s', '-count=' + str(args.count)]
    if args.race:
        command.append('-race')
    fixture_sha256 = None
    if native_behavior == 'v8.1.9':
        overlay, fixture_sha256 = observe_top_up_requests(src, out, sources[CREDITS_TEST])
        command.extend(['-overlay', str(overlay)])
    command.extend(['./' + EXECUTOR, './' + AUTH, '-run', '^(' + '|'.join(re.escape(name) for name in sorted(top_level)) + ')$'])
    env = os.environ.copy()
    env.setdefault('GOTOOLCHAIN', 'auto')
    with (out / 'events.jsonl').open('w') as events_file:
        result = subprocess.run(command, cwd=src, env=env, stdout=events_file, stderr=subprocess.STDOUT)

    failures, skipped = [], set()
    passes = Counter()
    for line in (out / 'events.jsonl').read_text().splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        name = event.get('Test', '')
        if event.get('Action') == 'fail':
            failures.append(name or event.get('Package'))
        if name in required and event.get('Action') == 'pass':
            passes[name] += 1
        if event.get('Action') == 'skip' and name.split('/')[0] in top_level:
            skipped.add(name)
    missing = {name for name in required if passes[name] < args.count}
    exit_code = result.returncode or (1 if failures or missing or skipped else 0)
    summary = {
        'exit_code': exit_code, 'process_exit_code': result.returncode,
        'validation_mode': 'native-atomic', 'native_behavior': native_behavior, 'source': str(src),
        'source_sha256': hashlib.sha256(code.encode()).hexdigest(),
        'validated_sources_sha256': {path: hashlib.sha256(text.encode()).hexdigest() for path, text in sorted(sources.items())},
        'fixture_sha256': fixture_sha256,
        'command': command, 'failures': failures, 'required_count': args.count,
        'required_tests': sorted(required),
        'passed_required_tests': sorted(name for name in required if passes[name] >= args.count),
        'missing_required_tests': sorted(missing), 'skipped_required_tests': sorted(skipped),
    }
    (out / 'result.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
