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
LEGACY_REQUIRED = {
    'TestProCreditsRecoveryPublicationOrdering',
    'TestAntigravityManagerExecuteAndStream_ToppedUpCreditsRecoverDuringQuotaCooldown',
}
NATIVE_REQUIRED = set().union(*CONTRACT['NATIVE_TEST_SOURCES'].values()) | {
    parent + '/' + child
    for parent, children in CONTRACT['NATIVE_SUBTESTS'].items() for child in children
}


class CreditsRecoveryRunnerTests(unittest.TestCase):
    def run_fixture(self, mode, events, process_code=0, count=1, mutate=None):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            core = root / 'core'
            executor = core / 'internal/runtime/executor'
            executor.mkdir(parents=True)
            source = executor / 'antigravity_executor_credits.go'
            if mode == 'legacy-overlay':
                source.write_text('\tif ok && hint.Known && !hint.Available {\n')
            else:
                source.write_text(
                    '\tif client, homeMode, errClient := currentAntigravityKVClient(); homeMode {\n'
                    '\t\tclearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)\n\t\treturn\n\t}\n'
                    '\tif cliproxyauth.ClearAntigravityCreditsUnavailableHintForAuthChecked(auth, hadFailure) {\n'
                    '\t\tantigravityCreditsBalanceByAuth.Delete(key)\n\t}\n'
                )
                auth_source = core / 'sdk/cliproxy/auth/antigravity_credits.go'
                auth_source.parent.mkdir(parents=True)
                auth_source.write_text('func ClearAntigravityCreditsUnavailableHintForAuthChecked(auth *Auth, clearFresh bool) bool {\n}\n')
                for relative, tests in CONTRACT['NATIVE_TEST_SOURCES'].items():
                    (core / relative).write_text(''.join('func ' + name + '(t *testing.T) {\n}\n' for name in sorted(tests)))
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

    def assert_gate(self, mode, events, process_code=0, should_pass=True, count=1):
        result, receipt, command = self.run_fixture(mode, events, process_code, count)
        self.assertIsNotNone(receipt, result.stdout + result.stderr)
        self.assertEqual(result.returncode == 0, should_pass, result.stdout + result.stderr)
        self.assertEqual(receipt['exit_code'] == 0, should_pass)
        self.assertEqual(receipt['validation_mode'], mode)
        self.assertIn('-race', command)
        self.assertEqual('-overlay' in command, mode == 'legacy-overlay')
        self.assertEqual('./sdk/cliproxy/auth' in command, mode == 'native-atomic')
        return receipt

    def test_required_test_outcomes(self):
        for mode, required in [('legacy-overlay', LEGACY_REQUIRED), ('native-atomic', NATIVE_REQUIRED)]:
            passes = [{'Action': 'pass', 'Test': name} for name in sorted(required)]
            with self.subTest(mode=mode, case='all_pass'):
                receipt = self.assert_gate(mode, passes)
                self.assertEqual(set(receipt['required_tests']), required)
                self.assertEqual(len(receipt['validated_sources_sha256']), 1 if mode == 'legacy-overlay' else 5)
            with self.subTest(mode=mode, case='process_failure'):
                self.assert_gate(mode, passes, process_code=1, should_pass=False)
            with self.subTest(mode=mode, case='failed_event'):
                self.assert_gate(mode, passes + [{'Action': 'fail', 'Test': 'child'}], should_pass=False)
            for missing in sorted(required):
                remaining = [event for event in passes if event['Test'] != missing]
                with self.subTest(mode=mode, case='missing', test=missing):
                    receipt = self.assert_gate(mode, remaining, should_pass=False)
                    self.assertIn(missing, receipt['missing_required_tests'])
                with self.subTest(mode=mode, case='skipped', test=missing):
                    receipt = self.assert_gate(mode, remaining + [{'Action': 'skip', 'Test': missing}], should_pass=False)
                    self.assertIn(missing, receipt['skipped_required_tests'])

    def test_skipped_descendant_fails_even_when_required_tests_pass(self):
        for mode, required in [('legacy-overlay', LEGACY_REQUIRED), ('native-atomic', NATIVE_REQUIRED)]:
            passes = [{'Action': 'pass', 'Test': name} for name in sorted(required)]
            parent = sorted(name for name in required if '/' not in name)[0]
            with self.subTest(mode=mode):
                self.assert_gate(mode, passes + [{'Action': 'skip', 'Test': parent + '/additional_case'}], should_pass=False)

    def test_every_requested_repetition_must_pass(self):
        passes = [{'Action': 'pass', 'Test': name} for name in sorted(NATIVE_REQUIRED)]
        self.assert_gate('native-atomic', passes, count=2, should_pass=False)
        self.assert_gate('native-atomic', passes * 2, count=2)

    def test_unknown_ambiguous_and_partial_layouts_fail_before_go(self):
        executor = 'internal/runtime/executor/antigravity_executor_credits.go'
        auth = 'sdk/cliproxy/auth/antigravity_credits.go'
        cache_tests = 'internal/runtime/executor/antigravity_credits_cache_resurrection_test.go'
        cases = {
            'unknown': lambda core: (core / executor).write_text('package executor\n'),
            'ambiguous': lambda core: (core / executor).write_text((core / executor).read_text() + '\tif ok && hint.Known && !hint.Available {\n'),
            'missing_cache_delete': lambda core: (core / executor).write_text((core / executor).read_text().replace('antigravityCreditsBalanceByAuth.Delete(key)', '')),
            'missing_home_path': lambda core: (core / executor).write_text((core / executor).read_text().replace('clearAntigravityCreditsFailureStateHomeKV(auth, client, errClient)', '')),
            'missing_atomic_helper': lambda core: (core / auth).write_text('package auth\n'),
            'missing_test_file': lambda core: (core / cache_tests).unlink(),
            'missing_test': lambda core: (core / cache_tests).write_text((core / cache_tests).read_text().replace('TestAntigravityCreditsRemovedBalanceDoesNotResurrectHomeKV', 'TestRemoved')),
        }
        for name, mutate in cases.items():
            with self.subTest(case=name):
                result, receipt, command = self.run_fixture('native-atomic', [], mutate=mutate)
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(receipt)
                self.assertIsNone(command)
                self.assertRegex(result.stderr, 'credits recovery (layout|coverage)')
        with self.subTest(case='duplicate_legacy_anchor'):
            result, _, command = self.run_fixture(
                'legacy-overlay', [],
                mutate=lambda core: (core / executor).write_text('\tif ok && hint.Known && !hint.Available {\n' * 2),
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIsNone(command)

    def test_legacy_overlay_preserves_an_existing_fixture(self):
        def add_existing(core):
            (core / 'internal/runtime/executor/pro_credits_recovery_order_test.go').write_text('package executor\n// existing fixture\n')
        events = [{'Action': 'pass', 'Test': name} for name in sorted(LEGACY_REQUIRED)]
        result, receipt, _ = self.run_fixture('legacy-overlay', events, process_code=1, mutate=add_existing)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(receipt['process_exit_code'], 1)


if __name__ == '__main__':
    unittest.main()
