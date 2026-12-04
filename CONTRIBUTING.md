# Contributing to Newton Samples

Contributions are currently limited to Nvidians only.

## Contributor Expectations

1. Examples must come with tests to verify their correctness automatically.
2. Examples must run against the **latest minor version** of Newton.
3. Examples must be continually updated to resolve any detected vulnerabilities.


## Sample Layout

Each sample lives in its own folder, which holds everything that belongs to it:

```
examples/<topic>/<example_folder>/
  __init__.py
  example_<sample>.py   # run with: uv run -m examples <sample>
  README.md             # usage, configuration, and validation
  images/               # screenshots referenced by README.md
  tests/
    __init__.py
    test_<sample>.py
```

Add a card for the sample to the table in the top-level [README](README.md#examples).


## Registering as a Contributor

To register as a contributor, please add your sample's folder to [`.github/CODEOWNERS`](.github/CODEOWNERS) with your GitHub handle, for example `/examples/<topic>/<example_folder>/ @your-handle`. This is how you identify yourself as a maintainer for your example. When the nightly run against Newton `main` fails, the issue is assigned to the owners of the failing sample.

For example, the existing sample and a newly contributed sample would look like:

```text
# Existing sample
/examples/multiphysics/franka_pulley_mechanical_advantage/ @felixmey
# New sample: replace the topic, example folder, and handle with your own
/examples/rigid_body/my_new_example/ @your-handle
```

PR CI checks every sample, including existing ones. Each sample must live at
`examples/<topic>/<example_folder>/` with its `example_*.py` entry point directly
inside that folder. Tests, images, and other supporting files belong inside the
same folder. Only `examples/__init__.py`, `examples/__main__.py`, and topic-level
`__init__.py` files are allowed outside sample folders.

Each sample must have an exact, root-anchored folder entry with a trailing `/`
and at least one GitHub owner in CODEOWNERS, as shown above. A wildcard or
topic-wide rule does not satisfy this check.


## Compliance Checks

Every PR runs `.github/scripts/check_examples.py` over the whole repository.
Run it locally before opening a PR:

```bash
uv run python .github/scripts/check_examples.py
```

It verifies that:

- Each sample follows the layout above, has a CODEOWNERS entry, and has
  `tests/test_*.py`.
- Each Python file starts with the NVIDIA SPDX header (any year or year range);
  adapted upstream files keep their upstream line in addition:
  ```python
  # SPDX-FileCopyrightText: Copyright (c) <year> NVIDIA CORPORATION & AFFILIATES. All rights reserved.
  # SPDX-License-Identifier: Apache-2.0
  ```
  Workflow and script files (`.yml`, `.yaml`, `.sh`, `.ps1`) need an SPDX
  copyright and `Apache-2.0` license line.
- Each sample has a `README.md` that shows an image from its `images/` folder.
- Images in `images/` are PNG, JPEG, GIF, or WebP with a **4:3** aspect ratio
  (for example 1280x960), and every image is referenced by a README.
- The top-level README has a card for each sample that links to its README and
  shows its preview image.
- Every relative link and `#heading` anchor in Markdown files resolves.


## Continuous Integration

PRs and pushes to `main` run the following on Linux and Windows:

- CPU tests on Python 3.11 and 3.12 against the locked Newton version, and on
  Python 3.12 against Newton `main`.
- The full GPU suite against both the locked Newton version and Newton `main`.
  GPU runs start once copy-pr-bot has copied the vetted PR commit.

Testing Newton `main` on PRs surfaces upcoming API and behavior changes before
merge. A Newton `main` failure fails the PR only for samples the PR changes, or
for every sample when shared files change (`conftest.py`, `pyproject.toml`,
`uv.lock`, or the `examples` package `__init__.py`/`__main__.py` files).
Failures in other samples appear as warnings; the nightly run tracks them.
Tests against the locked Newton version must always pass.

Dependabot opens weekly PRs (Mondays, 06:00 UTC) for Python dependencies in
`uv.lock` and for GitHub Actions. Minor and patch updates are grouped into one
PR. GPU CI on these PRs starts after a maintainer comments `/ok to test <sha>`.

### Dependency License Evidence

The Dependency notices workflow checks the generated section of
`THIRD_PARTY_NOTICES.md` and `licenses/THIRD_PARTY_LICENSES.txt` against `uv.lock`
on every PR and push to `main`. For same-repository PRs, including Dependabot,
the updater automatically regenerates stale notices, adds a GitHub-signed bot
commit to that PR branch, and dispatches notices and CPU/quality checks on the
updated branch. Both generated files appear in the PR diff; no manual version
edits or artifact copying are needed. GPU tests still require maintainer vetting
of the latest SHA under the existing copy-pr-bot process.

The updater runs trusted code from the default branch, reads PR files as data,
and only commits the two generated notice files. It does not execute PR code or
consume PR-provided artifacts. It skips closed PRs, forks, and outdated runs, and
uses the expected branch SHA to avoid overwriting newer commits. Fork authors
can generate the files locally. Both workflows must first be merged to the default
branch. The updater uses `GITHUB_TOKEN` with contents/actions write permissions;
repository or organization policy must allow these permissions and bot commits
to the PR branch. No personal token or signing secret is needed.

Run `python .github/scripts/dependency_licenses.py --write-notices` with Python
3.11 or later to update the files locally. Use `--check` to verify them. The
collector reads hash-verified locked archives without installing dependencies;
missing notices, missing declared license files, hash mismatches, and unsupported
sources fail generation. Incomplete results never replace the checked-in notices.
License changes remain subject to review. Supporting reports are also available
in the `dependency-licenses` CI artifact (retained for 90 days). The unpinned build
backend and separately downloaded assets require separate review, as described
in [third-party notices](THIRD_PARTY_NOTICES.md).

### Test Time Budget

Each sample's tests (setup, call, and teardown combined) must finish within
**3 minutes** on the Linux GPU runner (RTX PRO 6000) with the locked Newton
version. The run prints a per-sample timing table and fails when a sample
exceeds the budget. Check locally with:

```bash
uv run --locked pytest --sample-time-budget 180
```


## Remediation Process

The nightly run tests every sample against Newton `main` on Linux and Windows.
The following steps are automated:

1. When a sample fails, an issue labeled `nightly-failure` is opened and
   assigned to the sample's CODEOWNERS. Later failures add comments.
2. After 7, 14, and 21 days without remediation, the maintainers are pinged
   on the issue.
3. After 28 days without remediation, a PR that removes the sample is opened
   and linked from the issue.

The issue closes automatically once the nightly run passes on all platforms,
which stops the process. To request an extension, reply on the issue; a
repository maintainer adds the `remediation-extended` label to pause the
process and removes it to resume.
