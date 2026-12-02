"""Exercise layout selection and the runner's required Go-test outcome gate."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

RUNNER = Path(__file__).parent / 'e2e/antigravity-credits-recovery/run.py'
CONTRACT = runpy.run_path(str(RUNNER))
NATIVE_PROFILES = {
    'v8.1.8': (CONTRACT['NATIVE_TEST_SOURCES'], CONTRACT['NATIVE_SUBTESTS']),
    'v8.1.9': (CONTRACT['NATIVE_V819_TEST_SOURCES'], CONTRACT['NATIVE_V819_SUBTESTS']),
}
NATIVE_REQUIRED = {
    behavior: set().union(*sources.values()) | {
        parent + '/' + child
        for parent, children in subtests.items() for child in children
    }
    for behavior, (sources, subtests) in NATIVE_PROFILES.items()
}


class CreditsRecoveryRunnerTests(unittest.TestCase):
    def run_fixture(self, events, process_code=0, count=1, mutate=None, native_behavior='v8.1.8'):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            core = root / 'core'
            executor = core / 'internal/runtime/executor'
            executor.mkdir(parents=True)
            source = executor / 'antigravity_executor_credits.go'
            source.write_text(
                'func clearAntigravityCreditsFailureState(auth *cliproxyauth.Auth) {\n'
                '\tif client, homeMode, errClient := currentAntigravityKVClient(); homeMode {\n'
                '\t\tclearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)\n\t\treturn\n\t}\n'
                '\tif cliproxyauth.ClearAntigravityCreditsUnavailableHintForAuthChecked(auth, hadFailure) {\n'
                '\t\tantigravityCreditsBalanceByAuth.Delete(key)\n\t}\n}\n'
                'func anotherReader() {\n\tif ok && hint.Known && !hint.Available {\n\t\treturn\n\t}\n}\n'
            )
            auth_source = core / 'sdk/cliproxy/auth/antigravity_credits.go'
            auth_source.parent.mkdir(parents=True)
            auth_source.write_text('func ClearAntigravityCreditsUnavailableHintForAuthChecked(auth *Auth, clearFresh bool) bool {\n}\n')
            for relative, tests in NATIVE_PROFILES[native_behavior][0].items():
                (core / relative).write_text(''.join(
                    'func ' + name + '(t *testing.T) {\n' +
                    ('\t\t\terrDenied := run(cliproxyauth.WithAntigravityCredits(context.Background()))\n'
                     if name == CONTRACT['TOP_UP_COOLDOWN'] else '') + '}\n'
                    for name in sorted(tests)))
            if mutate:
                mutate(core)
            before = {str(path.relative_to(core)): path.read_bytes() for path in core.rglob('*') if path.is_file()}
            fake = root / 'go'
            fake.write_text(
                '#!' + sys.executable + '\nimport json,os,sys\nfrom pathlib import Path\n'
                'Path(os.environ["CREDITS_GATE_CALLED"]).write_text(json.dumps(sys.argv[1:]))\n'
                'print(os.environ["CREDITS_GATE_EVENTS"])\n'
                'sys.exit(int(os.environ["CREDITS_GATE_EXIT"]))\n'
            )
            fake.chmod(0o700)
            called = root / 'called.json'
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ.get('PATH', ''),
                       CREDITS_GATE_EVENTS='\n'.join(json.dumps(event) for event in events),
                       CREDITS_GATE_EXIT=str(process_code), CREDITS_GATE_CALLED=str(called))
            result = subprocess.run(
                [sys.executable, str(RUNNER), '--src', str(core), '--output', str(root / 'output'),
                 '--count', str(count), '--race'],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            after = {str(path.relative_to(core)): path.read_bytes() for path in core.rglob('*') if path.is_file()}
            self.assertEqual(before, after, 'runner changed the source tree')
            receipt_path = root / 'output/result.json'
            receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
            return result, receipt, json.loads(called.read_text()) if called.exists() else None

    def assert_gate(self, events, process_code=0, should_pass=True, count=1, native_behavior='v8.1.8'):
        result, receipt, command = self.run_fixture(events, process_code, count, native_behavior=native_behavior)
        self.assertIsNotNone(receipt, result.stdout + result.stderr)
        self.assertEqual(result.returncode == 0, should_pass, result.stdout + result.stderr)
        self.assertEqual(receipt['exit_code'] == 0, should_pass)
        self.assertEqual(receipt['validation_mode'], 'native-atomic')
        self.assertEqual(receipt['native_behavior'], native_behavior)
        self.assertIn('-race', command)
        self.assertEqual('-overlay' in command, native_behavior == 'v8.1.9')
        self.assertIn('./sdk/cliproxy/auth', command)
        return receipt

    def test_required_test_outcomes(self):
        expected_counts = {'v8.1.8': (8, 14), 'v8.1.9': (11, 30)}
        for behavior, required in NATIVE_REQUIRED.items():
            self.assertEqual((sum('/' not in name for name in required), sum('/' in name for name in required)), expected_counts[behavior])
            passes = [{'Action': 'pass', 'Test': name} for name in sorted(required)]
            with self.subTest(behavior=behavior, case='all_pass'):
                receipt = self.assert_gate(passes, native_behavior=behavior)
                self.assertEqual(set(receipt['required_tests']), required)
                self.assertEqual(len(receipt['validated_sources_sha256']), {'v8.1.8': 5, 'v8.1.9': 7}[behavior])
            with self.subTest(behavior=behavior, case='process_failure'):
                self.assert_gate(passes, process_code=1, should_pass=False, native_behavior=behavior)
            with self.subTest(behavior=behavior, case='failed_event'):
                self.assert_gate(passes + [{'Action': 'fail', 'Test': 'child'}], should_pass=False, native_behavior=behavior)
            for missing in sorted(required):
                remaining = [event for event in passes if event['Test'] != missing]
                with self.subTest(behavior=behavior, case='missing', test=missing):
                    receipt = self.assert_gate(remaining, should_pass=False, native_behavior=behavior)
                    self.assertIn(missing, receipt['missing_required_tests'])
                with self.subTest(behavior=behavior, case='skipped', test=missing):
                    receipt = self.assert_gate(remaining + [{'Action': 'skip', 'Test': missing}], should_pass=False, native_behavior=behavior)
                    self.assertIn(missing, receipt['skipped_required_tests'])

    def test_skipped_descendant_fails_even_when_required_tests_pass(self):
        for behavior, required in NATIVE_REQUIRED.items():
            passes = [{'Action': 'pass', 'Test': name} for name in sorted(required)]
            parent = sorted(name for name in required if '/' not in name)[0]
            with self.subTest(behavior=behavior):
                self.assert_gate(passes + [{'Action': 'skip', 'Test': parent + '/additional_case'}], should_pass=False, native_behavior=behavior)

    def test_every_requested_repetition_must_pass(self):
        for behavior, required in NATIVE_REQUIRED.items():
            passes = [{'Action': 'pass', 'Test': name} for name in sorted(required)]
            with self.subTest(behavior=behavior):
                self.assert_gate(passes, count=2, should_pass=False, native_behavior=behavior)
                self.assert_gate(passes * 2, count=2, native_behavior=behavior)

    def test_unknown_ambiguous_and_partial_layouts_fail_before_go(self):
        executor = 'internal/runtime/executor/antigravity_executor_credits.go'
        auth = 'sdk/cliproxy/auth/antigravity_credits.go'
        credits_tests = 'internal/runtime/executor/antigravity_executor_credits_test.go'
        cache_tests = 'internal/runtime/executor/antigravity_credits_cache_resurrection_test.go'
        cases = {
            'unknown': lambda core: (core / executor).write_text('package executor\n'),
            'legacy_only': lambda core: (core / executor).write_text('\tif ok && hint.Known && !hint.Available {\n'),
            'mixed_unpatched_legacy': lambda core: (core / executor).write_text((core / executor).read_text().replace(
                '\tif client,', '\tif hint, ok := cliproxyauth.GetAntigravityCreditsHintForAuth(auth); ok && hint.Known && !hint.Available {\n\t\treturn\n\t}\n\tif client,', 1)),
            'misplaced_native_recovery': lambda core: (core / executor).write_text((core / executor).read_text().replace(
                'func clearAntigravityCreditsFailureState(', 'func unrelated(')),
            'missing_cache_delete': lambda core: (core / executor).write_text((core / executor).read_text().replace('antigravityCreditsBalanceByAuth.Delete(key)', '')),
            'missing_home_path': lambda core: (core / executor).write_text((core / executor).read_text().replace('clearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)', '')),
            'missing_atomic_helper': lambda core: (core / auth).write_text('package auth\n'),
            'missing_test_file': lambda core: (core / cache_tests).unlink(),
            'missing_test': lambda core: (core / cache_tests).write_text((core / cache_tests).read_text().replace('TestAntigravityCreditsRemovedBalanceDoesNotResurrectHomeKV', 'TestRemoved')),
        }
        for behavior in NATIVE_PROFILES:
            top_up = CONTRACT['TOP_UP'] if behavior == 'v8.1.8' else CONTRACT['TOP_UP_COOLDOWN']
            other_top_up = CONTRACT['TOP_UP_COOLDOWN'] if behavior == 'v8.1.8' else CONTRACT['TOP_UP']
            layout_cases = {
                **cases,
                'missing_top_up': lambda core: (core / credits_tests).write_text((core / credits_tests).read_text().replace(top_up, 'TestRemoved')),
                'duplicate_top_up': lambda core: (core / credits_tests).write_text((core / credits_tests).read_text() + 'func ' + top_up + '(t *testing.T) {\n}\n'),
                'both_top_up_behaviors': lambda core: (core / credits_tests).write_text((core / credits_tests).read_text() + 'func ' + other_top_up + '(t *testing.T) {\n}\n'),
            }
            if behavior == 'v8.1.9':
                layout_cases.update({
                    'missing_request_observer_anchor': lambda core: (core / credits_tests).write_text(
                        (core / credits_tests).read_text().replace('errDenied := run(', 'errDenied := anotherCall(')),
                    'missing_expired_hint_recovery': lambda core: (core / credits_tests).write_text((core / credits_tests).read_text().replace(CONTRACT['EXPIRED_HINT_RECOVERY'], 'TestRemoved')),
                    'missing_direct_model_admission': lambda core: (core / 'internal/runtime/executor/antigravity_executor_issue8182_test.go').write_text('package executor\n'),
                    'missing_direct_model_file': lambda core: (core / 'internal/runtime/executor/antigravity_executor_issue8182_test.go').unlink(),
                    'missing_terminal_denial_isolation': lambda core: (core / 'internal/runtime/executor/antigravity_failover_e2e_test.go').write_text('package executor\n'),
                    'missing_terminal_denial_file': lambda core: (core / 'internal/runtime/executor/antigravity_failover_e2e_test.go').unlink(),
                })
            for name, mutate in layout_cases.items():
                with self.subTest(behavior=behavior, case=name):
                    result, receipt, command = self.run_fixture([], mutate=mutate, native_behavior=behavior)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIsNone(receipt)
                    self.assertIsNone(command)
                    self.assertRegex(result.stderr, 'credits recovery (layout|coverage)')


if __name__ == '__main__':
    unittest.main()
