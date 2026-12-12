#!/usr/bin/env python3
"""Compare Go test failures before and after applying a customization."""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path


Failure = tuple[str, str]


# Only retain explicit failure markers, independently of truncated display logs.
# Durations, addresses and temporary directories vary across the two checkouts.
ASSERTION = re.compile(r"(?:.*[/\\])?([^/\\\s:]+_test\.go:\d+):\s*.*\b(?:got|want|expected|actual)\b", re.I)


def failure_markers(line: str) -> set[str]:
    markers = set()
    line = line.strip()
    if line == "WARNING: DATA RACE" or "race detected during execution of test" in line:
        markers.add("data race")
    if line.startswith("panic:"):
        markers.add("panic")
    if line.startswith("fatal error:"):
        markers.add("fatal error")
    if re.search(r"\b(?:test timed out after|context deadline exceeded|timeout$)\b", line, re.I):
        markers.add("timeout")
    if match := ASSERTION.match(line):
        markers.add(match.group(1))
    return markers


def read_failures(path: Path, markers: dict[Failure, set[str]] | None = None) -> tuple[
    set[Failure], dict[Failure, list[str]], dict[str, list[str]]
]:
    failures: set[Failure] = set()
    output: dict[Failure, list[str]] = defaultdict(list)
    build_failures: set[str] = set()
    build_output: dict[str, list[str]] = defaultdict(list)
    legacy_build_summaries: dict[str, str] = {}

    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            event = json.loads(raw_line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue

        action = event.get("Action")
        if not isinstance(action, str):
            continue
        if action in {"build-output", "build-fail"}:
            # Build IDs can name a dependency or a test variant and differ from
            # TestEvent.Package. Keep the exact ID to join compiler diagnostics.
            import_path = event.get("ImportPath")
            if isinstance(import_path, str) and import_path:
                if action == "build-fail":
                    build_failures.add(import_path)
                elif event.get("Output") and len(build_output[import_path]) < 24:
                    build_output[import_path].append(str(event["Output"]).rstrip())
            continue

        package = str(event.get("Package", ""))
        test = str(event.get("Test", ""))
        key = (package, test)
        if not test and action in {"start", "pass", "skip"}:
            legacy_build_summaries.pop(package, None)

        if action == "output" and event.get("Output"):
            if markers is not None:
                for line in str(event["Output"]).splitlines():
                    found = failure_markers(line)
                    if found:
                        markers.setdefault(key, set()).update(found)
            if len(output[key]) < 24:
                output[key].append(str(event["Output"]).rstrip())
            # Older Go (also gotestjsonbuildtext=1) has no build events or
            # FailedBuild field. Only its exact package summary is evidence;
            # arbitrary test logs mentioning "build failed" are not.
            summary = str(event["Output"]).rstrip("\r\n")
            if package and not test and summary in {
                f"FAIL\t{package} [build failed]",
                f"FAIL\t{package} [setup failed]",
            }:
                legacy_build_summaries[package] = summary
            continue

        if action != "fail":
            continue

        failures.add(key)
        if package and not test:
            failed_build = event.get("FailedBuild")
            summary = legacy_build_summaries.pop(package, None)
            if isinstance(failed_build, str) and failed_build:
                build_failures.add(failed_build)
                if summary and not build_output[failed_build]:
                    build_output[failed_build].append(summary)
            elif summary:
                # Require a subsequent failure of this package before treating
                # a legacy summary as a build/setup failure.
                build_failures.add(package)
                if not build_output[package]:
                    build_output[package].append(summary)

    return (
        failures,
        {key: lines for key, lines in output.items() if key in failures},
        {package: build_output[package] for package in build_failures},
    )


def format_failure(key: Failure) -> str:
    package, test = key
    return f"{package}::{test}" if test else package


def print_build_failures(failures: dict[str, list[str]]) -> None:
    for import_path in sorted(failures):
        print(f"  - {import_path}")
        for line in failures[import_path]:
            if line:
                print(f"      {line}")


def compare(baseline_path: Path, candidate_path: Path) -> int:
    baseline_markers: dict[Failure, set[str]] = {}
    candidate_markers: dict[Failure, set[str]] = {}
    baseline, _, baseline_build_failures = read_failures(baseline_path, baseline_markers)
    candidate, candidate_output, candidate_build_failures = read_failures(candidate_path, candidate_markers)
    baseline_command_failures = sorted(
        failure for failure in baseline if failure[0].startswith("[command:")
    )
    if baseline_command_failures:
        print(
            "Clean upstream baseline could not be executed reliably; "
            "refusing to treat its command failures as tolerated upstream failures."
        )
        for failure in baseline_command_failures:
            print(f"  - {format_failure(failure)}")
        return 2

    if baseline_build_failures:
        print(
            "Clean upstream baseline has build/setup failures and could not execute reliably; "
            "refusing to treat them as tolerated upstream runtime failures."
        )
        print_build_failures(baseline_build_failures)
        return 2

    if candidate_build_failures:
        print("Candidate build/setup failures cannot be tolerated as known upstream runtime failures:")
        print_build_failures(candidate_build_failures)
        return 1

    new_failures = sorted(
        key for key in candidate
        if key not in baseline or candidate_markers.get(key, set()) - baseline_markers.get(key, set())
    )

    print(
        f"Go test baseline comparison: baseline failures={len(baseline)}, "
        f"candidate failures={len(candidate)}, new failures={len(new_failures)}"
    )
    if not new_failures:
        if baseline:
            print("OK: candidate contains only failures already present in clean upstream")
        return 0

    print("New failures introduced after applying CLIProxyAPI Pro customizations:")
    for failure in new_failures:
        print(f"  - {format_failure(failure)}")
        if failure in baseline:
            added = candidate_markers[failure] - baseline_markers.get(failure, set())
            print("      new failure evidence: " + ", ".join(sorted(added)))
        for line in candidate_output.get(failure, []):
            if line:
                print(f"      {line}")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    return compare(args.baseline, args.candidate)


if __name__ == "__main__":
    raise SystemExit(main())
