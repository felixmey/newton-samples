# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Update generated notices in same-repository PRs using only trusted base-branch code.

Run from workflow_run, never from a PR checkout. PR files are data only. Only
the notices Markdown and license-text file can be committed. No PR artifacts,
dependencies, scripts, or workflow code are executed in this privileged job.
"""

import base64
import importlib.util
import json
import os
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import quote

spec = importlib.util.spec_from_file_location("dependency_licenses", Path(__file__).with_name("dependency_licenses.py"))
licenses = importlib.util.module_from_spec(spec)
spec.loader.exec_module(licenses)

GENERATED_PATHS = ("THIRD_PARTY_NOTICES.md", licenses.LICENSE_PATH)
INPUT_PATHS = ("uv.lock", "pyproject.toml", *GENERATED_PATHS)
CI_WORKFLOWS = ("dependency-notices.yml", "quality.yml")


class GitHub:
    def __init__(self, repository, token):
        self.repository = repository
        self.token = token

    def request(self, method, path, data=None):
        request = urllib.request.Request(
            "https://api.github.com" + path,
            method=method,
            data=None if data is None else json.dumps(data).encode(),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {self.token}",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or "null")

    def repo_request(self, method, path, data=None):
        return self.request(method, f"/repos/{self.repository}{path}", data)

    def files(self, sha, paths):
        tree = self.repo_request("GET", f"/git/trees/{sha}?recursive=1")
        if tree.get("truncated"):
            raise RuntimeError("Repository tree is truncated; refusing incomplete inputs")
        entries = {entry["path"]: entry for entry in tree["tree"]}
        result = {}
        for path in paths:
            if path not in entries:
                continue
            entry = entries[path]
            if entry["type"] != "blob" or entry["mode"] not in {"100644", "100755"}:
                raise RuntimeError(f"Expected a regular file: {path}")
            if entry.get("size", 0) > 20 * 1024 * 1024:
                raise RuntimeError(f"Input is too large: {path}")
            blob = self.repo_request("GET", f"/git/blobs/{entry['sha']}")
            if blob.get("encoding") != "base64":
                raise RuntimeError(f"Unsupported blob encoding: {path}")
            result[path] = base64.b64decode(blob["content"]).replace(b"\r\n", b"\n")
        return result

    def commit(self, branch, expected_sha, changes):
        if not changes or not set(changes) <= set(GENERATED_PATHS):
            raise ValueError("Only generated notice files may be committed")
        query = """
        mutation($input: CreateCommitOnBranchInput!) {
          createCommitOnBranch(input: $input) {
            commit { oid url signature { isValid wasSignedByGitHub } }
          }
        }
        """
        variables = {
            "input": {
                "branch": {"repositoryNameWithOwner": self.repository, "branchName": branch},
                "expectedHeadOid": expected_sha,
                "message": {
                    "headline": "Update third-party notices for locked dependencies",
                    "body": "Signed-off-by: github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>",
                },
                "fileChanges": {
                    "additions": [
                        {"path": path, "contents": base64.b64encode(content).decode()}
                        for path, content in sorted(changes.items())
                    ]
                },
            }
        }
        response = self.request("POST", "/graphql", {"query": query, "variables": variables})
        if response.get("errors"):
            raise RuntimeError(f"Could not update PR branch: {response['errors']}")
        commit = response["data"]["createCommitOnBranch"]["commit"]
        signature = commit.get("signature") or {}
        if not signature.get("isValid") or not signature.get("wasSignedByGitHub"):
            raise RuntimeError(f"Bot commit signature was not verified: {commit['url']}")
        return commit


def eligible(pull, repository, expected_sha):
    head = pull.get("head") or {}
    return (
        pull.get("state") == "open"
        and (head.get("repo") or {}).get("full_name") == repository
        and (pull.get("base", {}).get("repo") or {}).get("full_name") == repository
        and head.get("sha") == expected_sha
        and head.get("ref") != pull.get("base", {}).get("ref")
        and head.get("ref") != (head.get("repo") or {}).get("default_branch")
    )


def update_pull(github, number, run_sha):
    pull = github.repo_request("GET", f"/pulls/{number}")
    if not eligible(pull, github.repository, run_sha):
        print(f"Skipping PR #{number}: closed, forked, or newer commits exist.")
        return
    originals = github.files(run_sha, INPUT_PATHS)
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        for path in INPUT_PATHS[:3]:
            if path not in originals:
                raise RuntimeError(f"Missing required input: {path}")
            (root / path).write_bytes(originals[path])
        if licenses.main(["--root", directory, "--output", str(root / "report"), "--write-notices"]):
            raise RuntimeError("License collection failed; PR files were not changed")
        changes = {
            path: (root / path).read_bytes()
            for path in GENERATED_PATHS
            if (root / path).read_bytes() != originals.get(path)
        }
    if not changes:
        print(f"PR #{number}: notices are already current.")
        return
    fresh_pull = github.repo_request("GET", f"/pulls/{number}")
    if not eligible(fresh_pull, github.repository, run_sha) or fresh_pull["head"]["ref"] != pull["head"]["ref"]:
        print(f"Skipping PR #{number}: branch changed during generation.")
        return
    branch = pull["head"]["ref"]
    commit = github.commit(branch, run_sha, changes)
    print(f"PR #{number}: updated notices in verified commit {commit['url']}")
    # GITHUB_TOKEN pushes do not reliably start PR CI without approval.
    # Explicit dispatch checks the new head without a PAT or additional secret.
    # GPU jobs still follow the existing maintainer-vetting process.
    for workflow in CI_WORKFLOWS:
        github.repo_request("POST", f"/actions/workflows/{quote(workflow)}/dispatches", {"ref": branch})


def main():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    run = event["workflow_run"]
    if run["event"] != "pull_request" or run["conclusion"] != "failure":
        print("No PR update needed for this workflow event.")
        return 0
    github = GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"])
    pulls = run["pull_requests"]
    if not pulls:
        # Some workflow_run payloads omit the associated PR list.
        pulls = github.repo_request("GET", f"/commits/{run['head_sha']}/pulls?per_page=100")
    for pull in pulls:
        update_pull(github, pull["number"], run["head_sha"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
