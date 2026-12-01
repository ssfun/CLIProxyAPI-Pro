#!/usr/bin/env python3
"""Bind incremental CI checkpoints to their workflow run and tested Git tree."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import zipfile
from pathlib import Path

from classify_validation_changes import Decision, classify


SHA = re.compile(r"[0-9a-f]{40}\Z")
WORKFLOW = ".github/workflows/ci.yml"
INPUTS = (
    "core_sha", "management_sha", "pro_management_release_tag",
    "pro_management_asset_digest",
)


class UntrustedCheckpoint(ValueError):
    """The evidence cannot authorize skipping validation."""


def command(args: list[str], *, binary: bool = False) -> str | bytes:
    result = subprocess.run(args, check=True, capture_output=True, text=not binary)
    return result.stdout


def require_sha(value: object) -> str:
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise UntrustedCheckpoint("invalid commit identity")
    return value


class Git:
    def __init__(self, root: Path):
        self.root = root

    def run(self, *args: str) -> str:
        return str(command(["git", "-C", str(self.root), *args]))

    def commit(self, sha: str) -> tuple[str, list[str]]:
        require_sha(sha)
        try:
            raw = self.run("cat-file", "-p", sha)
        except subprocess.CalledProcessError:
            # Prior PR merge refs are not ancestors of a later merge ref.
            # Only fetch the exact, validated SHA from this checkout's origin.
            self.run("fetch", "--no-tags", "--depth=1", "origin", sha)
            raw = self.run("cat-file", "-p", sha)
        headers = raw.split("\n\n", 1)[0].splitlines()
        trees = [line[5:] for line in headers if line.startswith("tree ")]
        parents = [require_sha(line[7:]) for line in headers if line.startswith("parent ")]
        if len(trees) != 1:
            raise UntrustedCheckpoint("checkpoint does not identify a commit")
        return require_sha(trees[0]), parents

    def paths(self, before: str, after: str) -> list[str]:
        self.commit(before)
        self.commit(after)
        return [path for path in self.run(
            "diff", "--name-only", "--diff-filter=ACDMRTUXB", "-z",
            f"{before}..{after}", "--",
        ).split("\0") if path]

    def is_ancestor(self, before: str, after: str) -> bool:
        self.commit(before)
        self.commit(after)
        result = subprocess.run(
            ["git", "-C", str(self.root), "merge-base", "--is-ancestor", before, after],
            capture_output=True,
        )
        if result.returncode not in (0, 1):
            raise UntrustedCheckpoint("cannot establish checkpoint ancestry")
        return result.returncode == 0

    def validator_hash(self, sha: str) -> str:
        self.commit(sha)
        records = self.run(
            "ls-tree", "-rz", "--full-tree", sha, "--",
            ".github/workflows", "scripts/validation",
        ).split("\0")
        relevant = [record for record in records if record and not record.endswith(".md")]
        return hashlib.sha256("\0".join(sorted(relevant)).encode()).hexdigest()


class GitHub:
    def __init__(self, repository: str):
        self.repository = repository

    def api(self, path: str):
        return json.loads(command(["gh", "api", f"repos/{self.repository}/{path}"]))

    def runs(self) -> list[dict]:
        return self.api("actions/workflows/ci.yml/runs?status=success&per_page=50")["workflow_runs"]

    def merged_prs(self, sha: str) -> list[dict]:
        summaries = self.api(f"commits/{require_sha(sha)}/pulls?per_page=100")
        return [self.api(f"pulls/{int(pr['number'])}") for pr in summaries if pr.get("merged_at")]

    def state(self, run: dict) -> dict:
        artifacts = self.api(f"actions/runs/{int(run['id'])}/artifacts?per_page=100")["artifacts"]
        matches = [item for item in artifacts if item.get("name") == "validation-state" and not item.get("expired")]
        if len(matches) != 1:
            raise UntrustedCheckpoint("missing or ambiguous validation-state artifact")
        artifact = matches[0]
        binding = artifact.get("workflow_run", {})
        if binding.get("id") != run["id"] or binding.get("head_sha") != run["head_sha"]:
            raise UntrustedCheckpoint("artifact is not bound to the selected run")
        if binding.get("repository_id") != run["repository"]["id"] or binding.get("head_repository_id") != run["repository"]["id"]:
            raise UntrustedCheckpoint("artifact is not from this repository")
        archive = command([
            "gh", "api", f"repos/{self.repository}/actions/artifacts/{int(artifact['id'])}/zip",
        ], binary=True)
        if not isinstance(archive, bytes) or len(archive) > 1024 * 1024:
            raise UntrustedCheckpoint("invalid checkpoint archive size")
        digest = "sha256:" + hashlib.sha256(archive).hexdigest()
        if artifact.get("digest") != digest:
            raise UntrustedCheckpoint("checkpoint archive digest mismatch")
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            if zipped.namelist() != ["validation-state.json"]:
                raise UntrustedCheckpoint("unexpected checkpoint archive entries")
            info = zipped.getinfo("validation-state.json")
            if info.file_size > 32768:
                raise UntrustedCheckpoint("invalid checkpoint state size")
            state = json.loads(zipped.read(info))
        if not isinstance(state, dict):
            raise UntrustedCheckpoint("invalid checkpoint object")
        return state


def environment_context(git: Git) -> dict:
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    sha = require_sha(os.environ["GITHUB_SHA"])
    if git.run("rev-parse", "HEAD").strip() != sha:
        raise UntrustedCheckpoint("checkout differs from the workflow commit")
    context = {
        "schema_version": 2,
        "repository": os.environ["GITHUB_REPOSITORY"],
        "event_name": os.environ["GITHUB_EVENT_NAME"],
        "ref": os.environ["GITHUB_REF"],
        "run_id": int(os.environ["GITHUB_RUN_ID"]),
        "head_sha": sha,
        "tree_sha": git.commit(sha)[0],
        "validator_hash": git.validator_hash(sha),
        "source_head_sha": sha,
        "head_ref": os.environ["GITHUB_REF"].removeprefix("refs/heads/"),
        "pr_number": None,
        "base_sha": None,
    }
    for field in INPUTS:
        context[field] = os.environ[field.upper()]
    require_sha(context["core_sha"])
    require_sha(context["management_sha"])
    if not context["pro_management_release_tag"]:
        raise UntrustedCheckpoint("missing Management release identity")
    if context["event_name"] == "pull_request":
        pr = event["pull_request"]
        context.update({
            "source_head_sha": require_sha(pr["head"]["sha"]),
            "head_ref": pr["head"]["ref"],
            "head_repository": pr["head"]["repo"]["full_name"],
            "pr_number": int(pr["number"]),
            "base_sha": require_sha(pr["base"]["sha"]),
        })
        if git.commit(sha)[1] != [context["base_sha"], context["source_head_sha"]]:
            raise UntrustedCheckpoint("checkout is not the event's tested merge")
    return context


def same_run_repository(run: dict, repository: str) -> bool:
    return (
        run.get("status") == "completed" and run.get("conclusion") == "success"
        and run.get("path") == WORKFLOW
        and run.get("repository", {}).get("full_name") == repository
        and run.get("head_repository", {}).get("full_name") == repository
    )


def validate_state(state: dict, run: dict, current: dict, git: Git, *, legacy: bool = False) -> None:
    if not all(isinstance(state.get(field), str) for field in INPUTS):
        raise UntrustedCheckpoint("checkpoint input identities are missing")
    require_sha(state["core_sha"])
    require_sha(state["management_sha"])
    tree, parents = git.commit(require_sha(state.get("head_sha")))
    if state.get("schema_version") != 2:
        # Old receipts only retain their original main-to-descendant behavior.
        if legacy and run.get("event") == "push" and state["head_sha"] == run["head_sha"]:
            return
        raise UntrustedCheckpoint("checkpoint cannot authorize new reuse behavior")
    if not state["pro_management_release_tag"] or not re.fullmatch(r"sha256:[0-9a-f]{64}", state["pro_management_asset_digest"]):
        raise UntrustedCheckpoint("checkpoint Management asset identity is incomplete")
    if any(state.get(key) != value for key, value in {
        "run_id": run["id"], "repository": current["repository"],
        "event_name": run["event"], "source_head_sha": run["head_sha"],
        "head_ref": run["head_branch"],
        "tree_sha": tree, "validator_hash": git.validator_hash(state["head_sha"]),
    }.items()):
        raise UntrustedCheckpoint("checkpoint provenance does not match its run")
    if state["event_name"] == "pull_request":
        if not isinstance(state.get("pr_number"), int) or state.get("ref") != f"refs/pull/{state['pr_number']}/merge":
            raise UntrustedCheckpoint("checkpoint pull request ref does not match")
        if parents != [state.get("base_sha"), state["source_head_sha"]]:
            raise UntrustedCheckpoint("checkpoint merge parents do not match")
    elif state["head_sha"] != run["head_sha"]:
        raise UntrustedCheckpoint("checkpoint commit does not match its run")


def decision_from_state(paths: list[str], state: dict, current: dict) -> Decision:
    if (
        state.get("schema_version") == 2 and state.get("validator_hash") != current["validator_hash"]
    ) or any(
        path.startswith((".github/workflows/", "scripts/validation/")) and not path.endswith(".md")
        for path in paths
    ):
        return Decision(True, True, True, "validation implementation changed")
    return classify(
        paths,
        core_upstream_changed=state["core_sha"] != current["core_sha"],
        management_upstream_changed=state["management_sha"] != current["management_sha"],
        image_input_changed=any(state[field] != current[field] for field in INPUTS[2:]),
    )


def select_checkpoint(current: dict, git: Git, github: GitHub) -> tuple[Decision, list[str], int | None]:
    if current["event_name"] == "workflow_dispatch":
        return Decision(True, True, True, "manual full validation"), [], None
    runs = [run for run in github.runs() if same_run_repository(run, current["repository"])]
    if current["event_name"] == "pull_request" and current.get("head_repository") == current["repository"]:
        for run in runs:
            if run.get("event") != "pull_request" or run.get("head_branch") != current["head_ref"]:
                continue
            state = github.state(run)
            validate_state(state, run, current, git)
            if state.get("pr_number") != current["pr_number"] or state.get("head_ref") != current["head_ref"]:
                raise UntrustedCheckpoint("checkpoint belongs to a different pull request")
            paths = git.paths(state["head_sha"], current["head_sha"])
            return decision_from_state(paths, state, current), paths, run["id"]

    if current["event_name"] == "push" and current["ref"] == "refs/heads/main":
        tree, parents = git.commit(current["head_sha"])
        if len(parents) == 2 and not any(
            path.startswith((".github/workflows/", "scripts/validation/")) and not path.endswith(".md")
            for path in git.paths(parents[0], current["head_sha"])
        ):
            for pr in github.merged_prs(current["head_sha"]):
                if not (
                    pr.get("merged") and pr.get("merge_commit_sha") == current["head_sha"]
                    and pr.get("base", {}).get("ref") == "main"
                    and pr.get("base", {}).get("repo", {}).get("full_name") == current["repository"]
                    and pr.get("head", {}).get("repo", {}).get("full_name") == current["repository"]
                    and parents == [pr["base"]["sha"], pr["head"]["sha"]]
                ):
                    continue
                for run in runs:
                    if run.get("event") != "pull_request" or run.get("head_sha") != pr["head"]["sha"]:
                        continue
                    state = github.state(run)
                    validate_state(state, run, current, git)
                    if state.get("pr_number") != pr["number"] or state.get("head_ref") != pr["head"]["ref"]:
                        raise UntrustedCheckpoint("merged PR checkpoint identity does not match")
                    if git.commit(state["head_sha"]) != (tree, parents):
                        raise UntrustedCheckpoint("merged PR tested a different tree or parents")
                    if state["validator_hash"] != current["validator_hash"] or any(state[field] != current[field] for field in INPUTS):
                        raise UntrustedCheckpoint("merged PR validation inputs changed")
                    # Its customization commit timestamp differs from the PR merge.
                    return Decision(False, False, True, "same merged PR tree and inputs validated; rebuilding timestamped source image"), [], run["id"]

    # Retain conservative fallback to a successful main ancestor. A v1 receipt
    # never authorizes previous-PR or merged-PR reuse.
    for run in runs:
        if run.get("event") != "push" or run.get("head_branch") != "main":
            continue
        state = github.state(run)
        validate_state(state, run, current, git, legacy=True)
        if current["event_name"] == "pull_request":
            if not git.is_ancestor(state["head_sha"], current["base_sha"]):
                raise UntrustedCheckpoint("main checkpoint is not an ancestor of the PR base")
            # Include main changes since the last successful checkpoint too.
            paths = git.paths(state["head_sha"], current["head_sha"])
        elif current["event_name"] == "push" and current["ref"] == "refs/heads/main":
            if not git.is_ancestor(state["head_sha"], current["head_sha"]):
                raise UntrustedCheckpoint("main checkpoint is not an ancestor")
            paths = git.paths(state["head_sha"], current["head_sha"])
        else:
            break
        return decision_from_state(paths, state, current), paths, run["id"]
    return Decision(True, True, True, "no trusted prior validation state"), [], None


def route_checkpoint(current: dict, git: Git, github: GitHub) -> tuple[Decision, list[str], int | None]:
    try:
        return select_checkpoint(current, git, github)
    except (UntrustedCheckpoint, subprocess.CalledProcessError, OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print(f"NOTICE: checkpoint could not be trusted ({type(error).__name__}); running full validation")
        return Decision(True, True, True, "checkpoint unavailable or untrusted"), [], None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("route", "record"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    git = Git(Path.cwd())
    current = environment_context(git)
    if args.mode == "record":
        if args.output is None:
            parser.error("record requires --output")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(current, indent=2, sort_keys=True) + "\n")
        return 0
    decision, paths, run_id = route_checkpoint(current, git, GitHub(current["repository"]))
    values = {
        "core": str(decision.core).lower(), "management": str(decision.management).lower(),
        "source_image": str(decision.source_image).lower(), "reason": decision.reason,
        "previous_run_id": str(run_id or ""),
    }
    values = {key: value.replace("\r", " ").replace("\n", " ") for key, value in values.items()}
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.writelines(f"{key}={value}\n" for key, value in values.items())
    summary = "## Validation routing\n\n" + "\n".join(f"- {key}: {value}" for key, value in values.items())
    summary += "\n\nChanged paths:\n" + "\n".join(f"- `{path}`" for path in paths) + "\n"
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
        output.write(summary)
    print(json.dumps(values, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
