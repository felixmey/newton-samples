# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import base64
import copy
import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "update_dependency_notices", Path(__file__).resolve().parents[1] / "update_dependency_notices.py"
)
updater = importlib.util.module_from_spec(spec)
spec.loader.exec_module(updater)

REPO = "NVIDIA/newton-samples"
SHA = "a" * 40


def pull():
    return {
        "number": 1,
        "state": "open",
        "head": {"sha": SHA, "ref": "dependabot/uv/dependency-bump", "repo": {"full_name": REPO}},
        "base": {"ref": "main", "repo": {"full_name": REPO}},
    }


def github_client():
    github = Mock(repository=REPO)
    github.repo_request.return_value = pull()
    github.files.return_value = {
        "uv.lock": b"lock data",
        "pyproject.toml": b"project data",
        "THIRD_PARTY_NOTICES.md": b"manual notice and old inventory\n",
        updater.licenses.LICENSE_PATH: b"old license texts\n",
    }
    github.commit.return_value = {"url": "https://github.com/NVIDIA/newton-samples/commit/new", "oid": "b" * 40}
    return github


def generate(argv):
    root = Path(argv[argv.index("--root") + 1])
    (root / "THIRD_PARTY_NOTICES.md").write_bytes(b"manual notice and new inventory\n")
    path = root / updater.licenses.LICENSE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"new license texts\n")
    return 0


class UpdateNoticesTests(unittest.TestCase):
    def test_dependabot_branch_receives_only_notice_files_and_ci_is_dispatched(self):
        github = github_client()
        with patch.object(updater.licenses, "main", side_effect=generate):
            updater.update_pull(github, 1, SHA)
        branch, expected_sha, changes = github.commit.call_args.args
        self.assertEqual(branch, "dependabot/uv/dependency-bump")
        self.assertEqual(expected_sha, SHA)
        self.assertEqual(set(changes), set(updater.GENERATED_PATHS))
        dispatches = [call.args for call in github.repo_request.call_args_list if call.args[0] == "POST"]
        self.assertEqual(len(dispatches), 2)
        self.assertTrue(all(call[2] == {"ref": branch} for call in dispatches))
        self.assertFalse(any("tests.yml" in call[1] for call in dispatches))

    def test_closed_forked_and_outdated_prs_are_never_written(self):
        candidates = [pull() for _ in range(3)]
        candidates[0]["state"] = "closed"
        candidates[1]["head"]["repo"]["full_name"] = "fork/newton-samples"
        candidates[2]["head"]["sha"] = "c" * 40
        for candidate in candidates:
            github = github_client()
            github.repo_request.return_value = candidate
            updater.update_pull(github, 1, SHA)
            github.files.assert_not_called()
            github.commit.assert_not_called()

    def test_new_commit_during_generation_is_not_overwritten(self):
        github = github_client()
        fresh = copy.deepcopy(pull())
        fresh["head"]["sha"] = "c" * 40
        github.repo_request.side_effect = [pull(), fresh]
        with patch.object(updater.licenses, "main", side_effect=generate):
            updater.update_pull(github, 1, SHA)
        github.commit.assert_not_called()

    def test_failed_collection_never_commits_partial_notices(self):
        github = github_client()
        with (
            patch.object(updater.licenses, "main", return_value=1),
            self.assertRaisesRegex(RuntimeError, "collection failed"),
        ):
            updater.update_pull(github, 1, SHA)
        github.commit.assert_not_called()

    def test_current_notices_do_not_create_bot_commit_loops(self):
        github = github_client()
        github.files.return_value["THIRD_PARTY_NOTICES.md"] = b"manual notice and new inventory\n"
        github.files.return_value[updater.licenses.LICENSE_PATH] = b"new license texts\n"
        with patch.object(updater.licenses, "main", side_effect=generate):
            updater.update_pull(github, 1, SHA)
        github.commit.assert_not_called()
        self.assertFalse(any(call.args[0] == "POST" for call in github.repo_request.call_args_list))

    def test_graphql_commit_uses_expected_head_and_requires_verified_signature(self):
        github = updater.GitHub(REPO, "test-token")
        commit = {
            "oid": "b" * 40,
            "url": "https://example.com/commit",
            "signature": {"isValid": True, "wasSignedByGitHub": True},
        }
        with patch.object(
            github, "request", return_value={"data": {"createCommitOnBranch": {"commit": commit}}}
        ) as api:
            github.commit("dependabot/uv/bump", SHA, {"THIRD_PARTY_NOTICES.md": b"updated\n"})
        payload = api.call_args.args[2]["variables"]["input"]
        self.assertEqual(payload["expectedHeadOid"], SHA)
        self.assertEqual(payload["branch"]["branchName"], "dependabot/uv/bump")
        self.assertEqual(base64.b64decode(payload["fileChanges"]["additions"][0]["contents"]), b"updated\n")
        commit["signature"] = None
        with (
            patch.object(github, "request", return_value={"data": {"createCommitOnBranch": {"commit": commit}}}),
            self.assertRaisesRegex(RuntimeError, "signature was not verified"),
        ):
            github.commit("dependabot/uv/bump", SHA, {"THIRD_PARTY_NOTICES.md": b"updated\n"})

    def test_commit_rejects_non_notice_files(self):
        github = updater.GitHub(REPO, "test-token")
        with self.assertRaisesRegex(ValueError, "Only generated notice files"):
            github.commit("branch", SHA, {"pyproject.toml": b"unintended change"})

    def test_symlink_inputs_are_not_followed(self):
        github = updater.GitHub(REPO, "test-token")
        tree = {"tree": [{"path": "uv.lock", "mode": "120000", "type": "blob", "sha": "d" * 40}]}
        with (
            patch.object(github, "repo_request", return_value=tree),
            self.assertRaisesRegex(RuntimeError, "regular file"),
        ):
            github.files(SHA, ["uv.lock"])


if __name__ == "__main__":
    unittest.main()
