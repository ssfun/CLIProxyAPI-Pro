import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

import validation_checkpoint as checkpoint


REPOSITORY = "owner/project"
ROOT = Path(__file__).resolve().parents[2]


class FakeGitHub:
    def __init__(self, runs=(), states=None, prs=()):
        self.items = list(runs)
        self.states = states or {}
        self.prs = list(prs)

    def runs(self):
        return copy.deepcopy(self.items)

    def state(self, run):
        return copy.deepcopy(self.states[run["id"]])

    def merged_prs(self, sha):
        return copy.deepcopy(self.prs)


class CheckpointGitTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git = checkpoint.Git(self.root)
        self.run_git("init", "-b", "main")
        self.run_git("config", "user.name", "Checkpoint Tests")
        self.run_git("config", "user.email", "checkpoint@example.invalid")
        self.write(".github/workflows/ci.yml", "name: validation\n")
        self.write("scripts/validation/core.sh", "echo validation\n")
        self.write("cliproxyapi-pro-core/main.go", "package main\n")
        self.write("cliproxyapi-pro-management/App.tsx", "export const value = 1\n")
        self.base = self.commit("base")
        self.run_git("checkout", "-b", "feature")
        self.write("cliproxyapi-pro-core/main.go", "package main\n// implementation\n")
        self.source = self.commit("feature")
        self.tested = self.merge(self.base, self.source, "tested PR merge")
        self.state = self.context(self.tested, source=self.source, base=self.base)
        self.run = self.metadata(10, "pull_request", self.source, "feature")
        self.github = FakeGitHub([self.run], {10: self.state})

    def run_git(self, *args):
        return self.git.run(*args).strip()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self, message):
        self.run_git("add", ".")
        self.run_git("commit", "-m", message)
        return self.run_git("rev-parse", "HEAD")

    def merge(self, base, head, message):
        tree = self.run_git("merge-tree", "--write-tree", base, head).splitlines()[0]
        return self.run_git("commit-tree", tree, "-p", base, "-p", head, "-m", message)

    def metadata(self, run_id, event, sha, branch):
        return {
            "id": run_id, "status": "completed", "conclusion": "success",
            "event": event, "path": checkpoint.WORKFLOW,
            "repository": {"full_name": REPOSITORY, "id": 123},
            "head_repository": {"full_name": REPOSITORY, "id": 123},
            "head_sha": sha, "head_branch": branch,
            # GitHub often leaves this empty after a PR is merged.
            "pull_requests": [],
        }

    def context(self, sha, *, source=None, base=None, event="pull_request", run_id=10):
        return {
            "schema_version": 2, "repository": REPOSITORY, "event_name": event,
            "ref": "refs/pull/7/merge" if event == "pull_request" else "refs/heads/main",
            "run_id": run_id, "head_sha": sha, "source_head_sha": source or sha,
            "tree_sha": self.git.commit(sha)[0], "validator_hash": self.git.validator_hash(sha),
            "head_ref": "feature" if event == "pull_request" else "main",
            "head_repository": REPOSITORY,
            "pr_number": 7 if event == "pull_request" else None, "base_sha": base,
            "core_sha": "a" * 40, "management_sha": "b" * 40,
            "pro_management_release_tag": "v1-pro", "pro_management_asset_digest": "sha256:" + "c" * 64,
        }

    def route(self, current, github=None):
        return checkpoint.route_checkpoint(current, self.git, github or self.github)

    def assert_full(self, current, github=None):
        decision, _, _ = self.route(current, github)
        self.assertTrue(decision.core)
        self.assertTrue(decision.management)
        self.assertTrue(decision.source_image)

    def merged_context(self):
        actual = self.merge(self.base, self.source, "actual main merge")
        self.assertNotEqual(actual, self.tested)
        current = self.context(actual, event="push", run_id=11)
        pr = {
            "number": 7, "merged": True, "merge_commit_sha": actual,
            "base": {"ref": "main", "sha": self.base, "repo": {"full_name": REPOSITORY}},
            "head": {"ref": "feature", "sha": self.source, "repo": {"full_name": REPOSITORY}},
        }
        self.github.prs = [pr]
        return current

    def test_same_pr_uses_previous_tested_tree_even_when_api_pr_list_is_empty(self):
        self.write("README.md", "documentation update\n")
        source = self.commit("docs")
        current = self.context(self.merge(self.base, source, "second PR merge"), source=source, base=self.base, run_id=11)
        decision, paths, previous = self.route(current)
        self.assertEqual(["README.md"], paths)
        self.assertEqual(10, previous)
        self.assertEqual((False, False, False), (decision.core, decision.management, decision.source_image))

    def test_changed_base_is_included_in_incremental_diff(self):
        self.run_git("checkout", "main")
        self.write("cliproxyapi-pro-management/App.tsx", "export const value = 2\n")
        new_base = self.commit("main management update")
        current = self.context(self.merge(new_base, self.source, "updated PR merge"), source=self.source, base=new_base, run_id=11)
        decision, paths, _ = self.route(current)
        self.assertIn("cliproxyapi-pro-management/App.tsx", paths)
        self.assertEqual((False, True, False), (decision.core, decision.management, decision.source_image))

    def test_rebased_head_uses_tree_delta_without_ancestry_requirement(self):
        self.run_git("checkout", "--detach", self.base)
        self.write("cliproxyapi-pro-core/main.go", "package main\n// implementation\n")
        self.write("README.md", "rebased documentation\n")
        source = self.commit("rewritten feature")
        self.assertFalse(self.git.is_ancestor(self.source, source))
        current = self.context(self.merge(self.base, source, "rebased PR merge"), source=source, base=self.base, run_id=11)
        decision, paths, _ = self.route(current)
        self.assertEqual(["README.md"], paths)
        self.assertFalse(decision.core)

    def test_same_tree_merged_pr_reuses_components_but_rebuilds_timestamped_image(self):
        current = self.merged_context()
        decision, paths, run_id = self.route(current)
        self.assertEqual((False, False, True), (decision.core, decision.management, decision.source_image))
        self.assertEqual([], paths)
        self.assertEqual(10, run_id)

    def test_untrusted_state_fields_never_authorize_reuse(self):
        current = self.merged_context()
        for field, wrong in {
            "run_id": 999, "repository": "other/repo", "event_name": "push",
            "source_head_sha": self.base, "tree_sha": "f" * 40,
            "validator_hash": "wrong", "pr_number": 8,
            "head_ref": "another-branch", "ref": "refs/pull/8/merge",
            "core_sha": "d" * 40, "management_sha": "e" * 40,
            "pro_management_release_tag": "v2-pro", "pro_management_asset_digest": "changed",
        }.items():
            with self.subTest(field=field):
                bad = copy.deepcopy(self.state)
                bad[field] = wrong
                self.assert_full(current, FakeGitHub([self.run], {10: bad}, self.github.prs))

    def test_fork_pr_or_different_workflow_cannot_authorize_merged_reuse(self):
        current = self.merged_context()
        for mutate in (
            lambda run: run["head_repository"].update(full_name="fork/project"),
            lambda run: run.update(path=".github/workflows/other.yml"),
            lambda run: run.update(conclusion="failure"),
            lambda run: run.update(status="in_progress"),
        ):
            run = copy.deepcopy(self.run)
            mutate(run)
            self.assert_full(current, FakeGitHub([run], {10: self.state}, self.github.prs))

    def test_same_tree_with_different_merge_parents_is_rejected(self):
        current = self.merged_context()
        alternate_base = self.run_git("commit-tree", self.git.commit(self.base)[0], "-m", "different base")
        forged_merge = self.run_git("commit-tree", self.state["tree_sha"], "-p", alternate_base, "-p", self.source, "-m", "different parents")
        state = self.context(forged_merge, source=self.source, base=alternate_base)
        self.assert_full(current, FakeGitHub([self.run], {10: state}, self.github.prs))

    def test_validation_script_changes_force_full_validation_even_for_matching_merge(self):
        self.write("scripts/validation/core.sh", "echo new validation\n")
        source = self.commit("validation update")
        tested = self.merge(self.base, source, "tested validation merge")
        actual = self.merge(self.base, source, "main validation merge")
        current = self.context(actual, event="push", run_id=11)
        state = self.context(tested, source=source, base=self.base)
        pr = {"number": 7, "merged": True, "merge_commit_sha": actual,
              "base": {"ref": "main", "sha": self.base, "repo": {"full_name": REPOSITORY}},
              "head": {"ref": "feature", "sha": source, "repo": {"full_name": REPOSITORY}}}
        run = self.metadata(10, "pull_request", source, "feature")
        self.assert_full(current, FakeGitHub([run], {10: state}, [pr]))
        self.assert_full(self.context(tested, source=source, base=self.base, run_id=11))

    def test_v1_receipt_only_keeps_main_ancestor_fallback(self):
        current = self.merged_context()
        legacy = {key: value for key, value in self.state.items() if key in (*checkpoint.INPUTS, "head_sha")}
        self.assert_full(current, FakeGitHub([self.run], {10: legacy}, self.github.prs))
        legacy["head_sha"] = self.base
        main_run = self.metadata(9, "push", self.base, "main")
        decision, paths, previous = self.route(current, FakeGitHub([main_run], {9: legacy}))
        self.assertEqual((True, False, True), (decision.core, decision.management, decision.source_image))
        self.assertEqual(["cliproxyapi-pro-core/main.go"], paths)
        self.assertEqual(9, previous)

    def test_manual_dispatch_never_reads_or_reuses_checkpoints(self):
        current = self.context(self.tested, event="workflow_dispatch")
        github = mock.Mock()
        self.assert_full(current, github)
        github.runs.assert_not_called()

    def test_missing_artifact_and_api_failure_fall_back_to_full(self):
        self.assert_full(self.state, FakeGitHub([self.run], {}))
        github = mock.Mock()
        github.runs.side_effect = subprocess.CalledProcessError(1, ["gh", "api"])
        self.assert_full(self.state, github)

    def test_missing_commit_and_malformed_sha_fall_back_to_full(self):
        self.run_git("remote", "add", "origin", str(self.root / "missing-remote"))
        for bad_sha in ("f" * 40, "--upload-pack=untrusted", ""):
            with self.subTest(sha=bad_sha):
                state = copy.deepcopy(self.state)
                state["head_sha"] = bad_sha
                self.assert_full(self.state, FakeGitHub([self.run], {10: state}))

    def test_prior_merge_can_be_fetched_by_sha_without_losing_its_real_parents(self):
        self.run_git("update-ref", "refs/heads/tested-checkpoint", self.tested)
        clone = self.root / "shallow-clone"
        subprocess.run([
            "git", "clone", "--quiet", "--no-local", "--single-branch", "--branch", "main",
            "--depth=1", self.root.as_uri(), str(clone),
        ], check=True, capture_output=True)
        missing = subprocess.run(["git", "-C", str(clone), "cat-file", "-e", self.tested], capture_output=True)
        self.assertNotEqual(0, missing.returncode)
        restored = checkpoint.Git(clone)
        self.assertEqual((self.state["tree_sha"], [self.base, self.source]), restored.commit(self.tested))
        self.assertEqual(["cliproxyapi-pro-core/main.go"], restored.paths(self.base, self.tested))

    def test_a_fork_pr_does_not_reuse_same_named_local_branch_receipt(self):
        current = copy.deepcopy(self.state)
        current["head_repository"] = "fork/project"
        self.assert_full(current)

    def test_malformed_archive_or_unavailable_asset_never_becomes_a_checkpoint(self):
        current = self.merged_context()
        for error in (zipfile.BadZipFile("invalid"), ValueError("invalid JSON"), checkpoint.UntrustedCheckpoint("missing artifact")):
            with self.subTest(error=type(error).__name__):
                github = FakeGitHub([self.run], {10: self.state}, self.github.prs)
                with mock.patch.object(github, "state", side_effect=error):
                    self.assert_full(current, github)

    def test_record_cli_binds_actual_checked_out_merge_and_event(self):
        self.run_git("checkout", "--detach", self.tested)
        event_file = self.root / "event.json"
        event_file.write_text(json.dumps({"pull_request": {
            "number": 7, "head": {"sha": self.source, "ref": "feature", "repo": {"full_name": REPOSITORY}},
            "base": {"sha": self.base},
        }}))
        env = os.environ.copy()
        env.update({
            "GITHUB_EVENT_PATH": str(event_file), "GITHUB_SHA": self.tested,
            "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REF": "refs/pull/7/merge", "GITHUB_RUN_ID": "10",
            **{field.upper(): self.state[field] for field in checkpoint.INPUTS},
        })
        target = self.root / "result/validation-state.json"
        subprocess.run([sys.executable, str(ROOT / "scripts/validation/validation_checkpoint.py"), "record", "--output", str(target)], cwd=self.root, env=env, check=True, capture_output=True)
        written = json.loads(target.read_text())
        self.assertEqual(self.state, written)


class CheckpointArtifactTests(unittest.TestCase):
    def archive(self, state, name="validation-state.json"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zipped:
            zipped.writestr(name, json.dumps(state))
        return buffer.getvalue()

    def test_artifact_digest_run_binding_and_exact_zip_entry_are_required(self):
        run = {"id": 10, "head_sha": "a" * 40, "repository": {"id": 123}}
        valid = self.archive({"head_sha": "a" * 40})
        for case in ("valid", "digest", "run", "head", "fork", "path"):
            with self.subTest(case=case):
                archive = self.archive({}, "../validation-state.json") if case == "path" else valid
                item = {"id": 90, "name": "validation-state", "expired": False,
                        "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                        "workflow_run": {"id": 10, "head_sha": "a" * 40, "repository_id": 123, "head_repository_id": 123}}
                if case == "digest": item["digest"] = "sha256:wrong"
                if case == "run": item["workflow_run"]["id"] = 11
                if case == "head": item["workflow_run"]["head_sha"] = "b" * 40
                if case == "fork": item["workflow_run"]["head_repository_id"] = 999
                github = checkpoint.GitHub(REPOSITORY)
                with mock.patch.object(github, "api", return_value={"artifacts": [item]}), mock.patch.object(checkpoint, "command", return_value=archive):
                    if case == "valid":
                        self.assertEqual({"head_sha": "a" * 40}, github.state(run))
                    else:
                        with self.assertRaises(checkpoint.UntrustedCheckpoint):
                            github.state(run)


if __name__ == "__main__":
    unittest.main()
