import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


MODULE_PATH = Path(__file__).with_name("compare_go_test_results.py")
SPEC = importlib.util.spec_from_file_location("compare_go_test_results", MODULE_PATH)
assert SPEC and SPEC.loader
COMPARE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COMPARE)


def write_events(path: Path, events: list[dict[str, str]]) -> None:
    path.write_text(
        "".join(json.dumps(event) + "\n" for event in events),
        encoding="utf-8",
    )


class GoTestBaselineComparisonTest(unittest.TestCase):
    def compare_events(self, baseline_events, candidate_events, candidate_text=""):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            baseline = root / "baseline.jsonl"
            candidate = root / "candidate.jsonl"
            write_events(baseline, baseline_events)
            write_events(candidate, candidate_events)
            if candidate_text:
                with candidate.open("a", encoding="utf-8") as stream:
                    stream.write(candidate_text)
            output = io.StringIO()
            with redirect_stdout(output):
                status = COMPARE.compare(baseline, candidate)
            return status, output.getvalue()

    @staticmethod
    def build_failure_cases():
        package = "example/pkg"
        build_id = "example/pkg [example/pkg.test]"
        diagnostic = {"Action": "build-output", "ImportPath": build_id,
                      "Output": "media_test.go:202:8: relay.downstreamAPI undefined\n"}
        package_failure = {"Action": "fail", "Package": package}
        summary = {"Action": "output", "Package": package,
                   "Output": f"FAIL\t{package} [build failed]\n"}
        return {
            # Shape emitted by the real v8.1.8 validation failure.
            "modern": [diagnostic, {"Action": "build-fail", "ImportPath": build_id},
                       summary, {**package_failure, "FailedBuild": build_id}],
            "failed-build-field": [diagnostic, {**package_failure, "FailedBuild": build_id}],
            "standalone-build-event": [diagnostic, {"Action": "build-fail", "ImportPath": build_id}],
            "legacy-build": [summary, package_failure],
            "legacy-setup": [{**summary, "Output": f"FAIL\t{package} [setup failed]\r\n"}, package_failure],
        }

    def test_runtime_regressions_cannot_hide_under_a_known_failure_name(self):
        def trace(message):
            event = {"Package": "example/pkg", "Test": "TestResult"}
            return [
                *[{**event, "Action": "output", "Output": "progress"}] * 25,
                {**event, "Action": "output", "Output": message},
                {**event, "Action": "fail"},
                {"Package": "example/pkg", "Action": "fail"},
            ]

        for message in ["different failure: timeout", "panic: test timed out after 1m",
                        "panic: runtime error", "fatal error: deadlock", "WARNING: DATA RACE",
                        "testing.go:12: race detected during execution of test",
                        "result_test.go:51: got 2"]:
            with self.subTest(message=message):
                status, output = self.compare_events(trace("want 1 got 2"), trace(message))
                self.assertEqual(1, status)
                self.assertIn("TestResult", output)
                self.assertEqual(0, self.compare_events(trace(message), trace(message))[0])
        self.assertEqual(0, self.compare_events(trace("result_test.go:42: elapsed 2s"),
                                                trace("result_test.go:42: elapsed 5s"))[0])

    def test_failure_exit_codes_are_independent_of_package_and_side(self):
        # e3fcaf4 and 7d400c8
        for pkg in ("mod/api", "mod/worker", "mod/sql"):
            failed = {"Package": pkg, "Action": "fail"}
            for fault in [
                [{"Action": "build-fail", "ImportPath": pkg}, failed],
                [{**failed, "FailedBuild": pkg}],
                [{"Action": "output", "Package": pkg, "Output": f"FAIL\t{pkg} [setup failed]"}, failed],
                [{**failed, "Package": f"[command:{pkg}]"}],
            ]:
                with self.subTest(pkg=pkg, fault=fault):
                    self.assertEqual(2, self.compare_events(fault, [failed])[0])
                    self.assertEqual(1, self.compare_events([failed], fault)[0])

    def test_existing_upstream_failure_does_not_block(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            baseline = root / "baseline.jsonl"
            candidate = root / "candidate.jsonl"
            event = {"Action": "fail", "Package": "example/pkg", "Test": "TestUpstream"}
            write_events(baseline, [event])
            write_events(candidate, [event])
            self.assertEqual(0, COMPARE.compare(baseline, candidate))

    def test_new_failure_blocks_and_reports_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            baseline = root / "baseline.jsonl"
            candidate = root / "candidate.jsonl"
            write_events(baseline, [])
            write_events(
                candidate,
                [
                    {
                        "Action": "output",
                        "Package": "example/pkg",
                        "Test": "TestNew",
                        "Output": "expected old, got new\n",
                    },
                    {"Action": "fail", "Package": "example/pkg", "Test": "TestNew"},
                ],
            )
            self.assertEqual(1, COMPARE.compare(baseline, candidate))

    def test_unreliable_baseline_never_allows_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            baseline = root / "baseline.jsonl"
            candidate = root / "candidate.jsonl"
            command_failure = {
                "Action": "fail",
                "Package": "[command:patch-relevant-upstream]",
            }
            write_events(baseline, [command_failure])
            write_events(candidate, [command_failure])
            self.assertEqual(2, COMPARE.compare(baseline, candidate))

    def test_candidate_build_failure_cannot_match_known_runtime_package_failure(self) -> None:
        baseline = [
            {"Action": "fail", "Package": "example/pkg", "Test": "TestUpstream"},
            {"Action": "fail", "Package": "example/pkg"},
        ]
        for name, events in self.build_failure_cases().items():
            with self.subTest(format=name):
                status, output = self.compare_events(baseline, events)
                self.assertEqual(1, status)
                self.assertIn("build", output)
                self.assertNotIn("OK: candidate contains only failures", output)

    def test_baseline_build_failure_is_unreliable_even_when_candidate_passes(self) -> None:
        for name, events in self.build_failure_cases().items():
            for candidate in ([], events):
                with self.subTest(format=name, same_failure=bool(candidate)):
                    status, output = self.compare_events(events, candidate)
                    self.assertEqual(2, status)
                    self.assertIn("baseline", output)
                    self.assertIn("build", output)

    def test_build_diagnostics_follow_exact_failed_dependency_id(self) -> None:
        dependency = "example/dependency [example/pkg.test]"
        events = [
            {"Action": "build-output", "ImportPath": "example/unrelated", "Output": "unrelated warning\n"},
            {"Action": "build-output", "ImportPath": dependency, "Output": "dependency.go:3:11: undefined: value\n"},
            {"Action": "fail", "Package": "example/pkg", "FailedBuild": dependency},
        ]
        status, output = self.compare_events([], events)
        self.assertEqual(1, status)
        self.assertIn(dependency, output)
        self.assertIn("dependency.go:3:11: undefined: value", output)
        self.assertNotIn("unrelated warning", output)

    def test_build_output_without_failure_and_runtime_logs_are_not_build_failures(self) -> None:
        package = "example/pkg"
        summary = f"FAIL\t{package} [build failed]\n"
        runtime_failures = [
            {"Action": "fail", "Package": package, "Test": "TestUpstream"},
            {"Action": "fail", "Package": package},
        ]
        cases = {
            "test-scoped-summary": [{"Action": "output", "Package": package, "Test": "TestUpstream", "Output": summary}],
            "test-scoped-failed-build-field": [{"Action": "fail", "Package": package, "Test": "TestUpstream", "FailedBuild": "example/dependency"}],
            "ordinary-log": [{"Action": "output", "Package": package, "Output": "fixture: build failed while checking expected error\n"}],
            "indented-summary": [{"Action": "output", "Package": package, "Output": "    " + summary}],
            "summary-in-other-text": [{"Action": "output", "Package": package, "Output": "expected output: " + summary}],
            "wrong-package": [{"Action": "output", "Package": package, "Output": "FAIL\texample/other [build failed]\n"}],
            "build-output-only": [{"Action": "build-output", "ImportPath": package, "Output": "compiler warning: build failed is a literal\n"}],
        }
        for name, prefix in cases.items():
            with self.subTest(case=name):
                status, _ = self.compare_events(runtime_failures, prefix + runtime_failures)
                self.assertEqual(0, status)

    def test_legacy_summary_requires_the_matching_package_failure(self) -> None:
        summary = {"Action": "output", "Package": "example/pkg", "Output": "FAIL\texample/pkg [build failed]\n"}
        for suffix in ([], [{"Action": "fail", "Package": "example/other"}]):
            with self.subTest(suffix=suffix):
                status, _ = self.compare_events(suffix, [summary, *suffix])
                self.assertEqual(0, status)

    def test_legacy_summary_does_not_leak_into_a_later_package_run(self) -> None:
        runtime_failure = {"Action": "fail", "Package": "example/pkg"}
        candidate = [
            {"Action": "output", "Package": "example/pkg", "Output": "FAIL\texample/pkg [build failed]\n"},
            {"Action": "pass", "Package": "example/pkg"},
            {"Action": "start", "Package": "example/pkg"},
            runtime_failure,
        ]
        status, _ = self.compare_events([runtime_failure], candidate)
        self.assertEqual(0, status)

    def test_raw_logs_and_non_object_json_do_not_classify_build_failures(self) -> None:
        status, _ = self.compare_events([], [], 'FAIL\texample/pkg [build failed]\nnull\n[]\n42\n"build failed"\n{"Action": []}\n{"Action": {}}\n')
        self.assertEqual(0, status)

    def test_known_runtime_failures_can_disappear_and_new_passing_tests_need_no_baseline(self) -> None:
        baseline = [
            {"Action": "fail", "Package": "example/pkg", "Test": "TestUpstream"},
            {"Action": "fail", "Package": "example/pkg"},
        ]
        candidate = [
            {"Action": "pass", "Package": "example/pkg", "Test": "TestNewProBehavior"},
            {"Action": "pass", "Package": "example/pkg"},
        ]
        status, _ = self.compare_events(baseline, candidate)
        self.assertEqual(0, status)

    def test_new_runtime_test_failure_still_blocks_in_known_failing_package(self) -> None:
        package_failure = {"Action": "fail", "Package": "example/pkg"}
        baseline = [package_failure, {**package_failure, "Test": "TestUpstream"}]
        candidate = [*baseline, {**package_failure, "Test": "TestNewProBehavior"}]
        status, output = self.compare_events(baseline, candidate)
        self.assertEqual(1, status)
        self.assertIn("example/pkg::TestNewProBehavior", output)


if __name__ == "__main__":
    unittest.main()
