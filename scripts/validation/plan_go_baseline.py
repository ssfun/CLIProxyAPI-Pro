#!/usr/bin/env python3
"""Select whole native packages needed to explain a failed candidate run."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from compare_go_test_results import format_failure, read_failures


def select_packages(candidate: Path, source: Path, native_packages: list[str]) -> list[str]:
    failures, _, build_failures = read_failures(candidate)
    if build_failures:
        raise ValueError("Candidate build/setup failures cannot use a runtime baseline: "
                         + ", ".join(sorted(build_failures)))
    if not failures:
        raise ValueError("Candidate failed without usable package failure events")

    declarations = re.findall(r"^module\s+(\S+)\s*$", (source / "go.mod").read_text(), re.M)
    if len(declarations) != 1:
        raise ValueError("Cannot identify the clean upstream module")
    module = declarations[0]
    allowed = {}
    for relative in native_packages:
        if not re.fullmatch(r"\./[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", relative):
            raise ValueError(f"Expected an exact native package, got {relative!r}")
        allowed[module + relative[1:]] = relative

    # The candidate still runs every affected package. Only a failed native
    # package needs an independent baseline; passing packages prove themselves.
    # Never turn a build error, incomplete command, or Pro-only failure into a
    # known upstream failure, and never narrow a package to selected test names.
    failed_packages = {package for package, _ in failures}
    unsupported = failures - {failure for failure in failures if failure[0] in allowed}
    if unsupported:
        raise ValueError("Failures without a native baseline: "
                         + ", ".join(format_failure(key) for key in sorted(unsupported)))
    incomplete = sorted(package for package in failed_packages if (package, "") not in failures)
    if incomplete:
        raise ValueError("Incomplete candidate package failure events: " + ", ".join(incomplete))

    selected = []
    for package, relative in allowed.items():
        if package not in failed_packages:
            continue
        directory = source / relative[2:]
        if not directory.is_dir() or not any(directory.glob("*.go")):
            raise ValueError(f"Failed package is absent from clean upstream: {package}")
        selected.append(relative)
    return selected


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--native-packages", nargs="+", required=True)
    args = parser.parse_args()
    # Remove stale output before examining a new candidate log.
    args.output.unlink(missing_ok=True)
    try:
        packages = select_packages(args.candidate, args.source, args.native_packages)
    except (OSError, ValueError) as error:
        print(f"Cannot authorize a clean upstream baseline: {error}", file=sys.stderr)
        return 1
    args.output.write_text("".join(package + "\n" for package in packages))
    print(json.dumps({"baseline_packages": packages, "candidate_coverage": "all affected packages",
                      "baseline_coverage": "all tests in each failed native package"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
