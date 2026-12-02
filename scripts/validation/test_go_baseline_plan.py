import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from compare_go_test_results import compare
from plan_go_baseline import select_packages


ROOT = Path(__file__).resolve().parents[2]
MODULE = "example.test/core/v8"


class BaselinePackagePlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "go.mod").write_text("module " + MODULE + "\n\ngo 1.26.0\n")
        self.native = ["./internal/passing", "./internal/failing", "./sdk/other"]
        for relative in self.native:
            directory = self.root / relative[2:]
            directory.mkdir(parents=True)
            (directory / "main.go").write_text("package example\n")
        self.log = self.root / "candidate.jsonl"

    def events(self, events):
        self.log.write_text("".join(json.dumps(event) + "\n" for event in events))

    def failure(self, relative="internal/failing", test="TestNative"):
        package = MODULE + "/" + relative
        return [{"Action": "fail", "Package": package, "Test": test},
                {"Action": "fail", "Package": package}]

    def test_only_failing_whole_native_packages_are_selected_in_original_order(self):
        self.events([{"Action": "pass", "Package": MODULE + "/internal/passing"},
                     *self.failure("sdk/other"), *self.failure(),
                     *self.failure(test="TestNative/child")])
        self.assertEqual(["./internal/failing", "./sdk/other"],
                         select_packages(self.log, self.root, self.native))

    def test_new_pro_test_in_native_package_still_fails_comparison(self):
        baseline = self.root / "baseline.jsonl"
        self.events(self.failure())
        baseline.write_bytes(self.log.read_bytes())
        self.events([*self.failure(), *self.failure(test="TestProRegression")])
        self.assertEqual(["./internal/failing"], select_packages(self.log, self.root, self.native))
        self.assertEqual(1, compare(baseline, self.log))

    def test_build_setup_and_incomplete_commands_cannot_request_a_baseline(self):
        package = MODULE + "/internal/failing"
        cases = [
            [{"Action": "build-fail", "ImportPath": "example.test/dependency"}],
            [{"Action": "fail", "Package": package, "FailedBuild": "example.test/dependency"}],
            [{"Action": "output", "Package": package, "Output": "FAIL\t" + package + " [setup failed]\n"},
             {"Action": "fail", "Package": package}],
            [{"Action": "fail", "Package": "[command:runtime-executor]"}],
            [{"Action": "fail", "Package": package, "Test": "TestIncomplete"}],
            [],
        ]
        for events in cases:
            with self.subTest(events=events):
                self.events(events)
                with self.assertRaises(ValueError):
                    select_packages(self.log, self.root, self.native)

    def test_missing_pro_only_and_foreign_packages_are_rejected(self):
        for package in [MODULE + "/internal/pro/new", "other.test/module/internal/failing", ""]:
            with self.subTest(package=package):
                self.events([{"Action": "fail", "Package": package}])
                with self.assertRaisesRegex(ValueError, "without a native baseline"):
                    select_packages(self.log, self.root, self.native)
        self.events(self.failure())
        (self.root / "internal/failing/main.go").unlink()
        with self.assertRaisesRegex(ValueError, "absent from clean upstream"):
            select_packages(self.log, self.root, self.native)

    def test_package_arguments_cannot_expand_to_untested_paths(self):
        self.events(self.failure())
        for relative in ["./internal/...", "./internal/../failing", "-run=TestOne", "./internal/failing\n./sdk/other"]:
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                select_packages(self.log, self.root, [relative])

    def test_cli_failure_removes_stale_selection(self):
        self.events(self.failure("internal/pro/new"))
        output = self.root / "selected.txt"
        output.write_text("./internal/failing\n")
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/validation/plan_go_baseline.py"),
             str(self.log), "--source", str(self.root), "--output", str(output),
             "--native-packages", *self.native], capture_output=True, text=True,
        )
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(output.exists())
        self.assertIn("Cannot authorize", result.stderr)


class BaselineGroupExecutionTests(unittest.TestCase):
    def run_groups(self, selected=None, include_pro=False, go_status=0):
        source = (ROOT / "scripts/validation/core.sh").read_text()
        group_function = source.split("run_go_test_group() {\n", 1)[1].split(
            "\napply_validation_fixture_adjustments() {", 1)[0]
        groups = source.split("native_test_packages=(\n", 1)[1].split(
            "\nprepare_baseline_worktree() {", 1)[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fake = root / "go"
            fake.write_text(
                "#!" + sys.executable + "\nimport json,os,sys\n"
                "with open(os.environ['GO_CALLS'], 'a') as out:\n"
                "    out.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                "if int(os.environ['GO_STATUS']):\n"
                "    print(json.dumps({'Action':'fail','Package':'example.test/package'}))\n"
                "sys.exit(int(os.environ['GO_STATUS']))\n"
            )
            fake.chmod(0o700)
            selection = root / "selection.txt"
            if selected is not None:
                selection.write_text("".join(package + "\n" for package in selected))
            script = root / "run.sh"
            script.write_text(
                "set -euo pipefail\ntest_flags=(-count=1 -parallel=1 -race)\n"
                "run_go_test_group() {\n" + group_function +
                "\nnative_test_packages=(\n" + groups +
                '\nstatus=0\nrun_upstream_test_groups "$TEST_SOURCE" "$TEST_LOG" '
                '"$INCLUDE_PRO" "$SELECTION_FILE" || status=$?\nexit "$status"\n'
            )
            log = root / "tests.jsonl"
            calls = root / "calls.jsonl"
            env = dict(os.environ, PATH=str(root) + os.pathsep + os.environ.get("PATH", ""),
                       GO_CALLS=str(calls), GO_STATUS=str(go_status), TEST_SOURCE=str(root),
                       TEST_LOG=str(log), INCLUDE_PRO="1" if include_pro else "0",
                       SELECTION_FILE=str(selection) if selected is not None else "")
            result = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
            commands = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
            events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
            return result, commands, events

    def test_candidate_retains_every_group_and_pro_packages(self):
        result, commands, _ = self.run_groups(include_pro=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(3, len(commands))
        self.assertIn("./internal/config", commands[0])
        self.assertIn("./internal/pro/...", commands[0])
        self.assertEqual("./internal/runtime/executor", commands[1][-1])
        self.assertEqual("./sdk/cliproxy", commands[2][-1])

    def test_baseline_runs_entire_selected_packages_with_isolation_and_race(self):
        selected = ["./internal/pluginhost", "./internal/runtime/executor", "./sdk/cliproxy"]
        result, commands, _ = self.run_groups(selected=selected, go_status=1)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(3, len(commands))
        self.assertEqual(selected, [command[-1] for command in commands])
        for command in commands:
            self.assertIn("-race", command)
            self.assertIn("-parallel=1", command)
            self.assertIn("-count=1", command)
            self.assertNotIn("-run", command)
            self.assertNotIn("./internal/config", command)

    def test_empty_broad_group_does_not_start_an_unscoped_go_test(self):
        result, commands, _ = self.run_groups(selected=["./internal/runtime/executor"], go_status=1)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(1, len(commands))
        self.assertEqual("./internal/runtime/executor", commands[0][-1])

    def test_killed_go_command_is_not_tolerated_even_after_runtime_failures(self):
        result, _, events = self.run_groups(selected=["./internal/runtime/executor"], go_status=137)
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertIn({"Action": "fail", "Package": "[command:runtime-executor]"}, events)

    def test_a_selection_cannot_reduce_candidate_coverage(self):
        result, commands, _ = self.run_groups(selected=["./internal/pluginhost"], include_pro=True)
        self.assertEqual(2, result.returncode, result.stderr)
        self.assertEqual([], commands)

    def test_cleanup_rejects_premature_success_and_preserves_failure_status(self):
        source = (ROOT / "scripts/validation/core.sh").read_text()
        cleanup = source[source.index("cleanup() {"):source.index("run_timed() {")]
        for completed, status, expected in ((0, 0, 1), (1, 0, 0), (0, 7, 7)):
            with self.subTest(completed=completed, status=status), tempfile.TemporaryDirectory() as tmp:
                script = ('set -eu\nrender_summary() { :; }\nbaseline_root=""\ncleanup_validation_tmp=0\n'
                          'build_tmp="$1/build"\nvalidation_complete="$2"\n' + cleanup + '\nexit "$3"\n')
                result = subprocess.run(["bash", "-c", script, "core-check", tmp, str(completed), str(status)])
                self.assertEqual(expected, result.returncode)


if __name__ == "__main__":
    unittest.main()
