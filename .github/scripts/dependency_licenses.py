# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Generate a release-specific license inventory and notice texts without installing packages.

Reads every registry entry in uv.lock, including development and conditional
dependencies. Downloads one locked wheel per entry, verifies its SHA-256, and
reads metadata and license/notice files without installing or executing code.
"""

import argparse
import hashlib
import json
import re
import sys
import tarfile
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
BEGIN_NOTICES = "<!-- BEGIN GENERATED DEPENDENCY NOTICES -->"
END_NOTICES = "<!-- END GENERATED DEPENDENCY NOTICES -->"
LICENSE_PATH = "licenses/THIRD_PARTY_LICENSES.txt"


def normalized_bytes(path):
    """Use Git-style LF line endings on every host, including Windows."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def canonical_name(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def is_notice(name):
    path = Path(name)
    return bool(
        re.match(r"(?i)^(licen[cs]e|copying|notice|copyright)([._-]|$)", path.name)
        or any(part.lower() in {"licenses", "licences"} for part in path.parts[:-1])
    )


def notice_record(path, data, artifact):
    if not data.strip():
        return None
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return {
        "path": path,
        "sha256": hashlib.sha256(data).hexdigest(),
        "text": text.replace("\r\n", "\n").replace("\r", "\n"),
        "archive": artifact,
    }


def sdist_notices(package):
    """Some older wheels omit licenses that are included in the locked sdist."""
    artifact = package.get("sdist")
    if not artifact:
        return []
    url = urlsplit(artifact["url"])
    if url.scheme != "https" or url.hostname != "files.pythonhosted.org":
        raise ValueError(f"Unsupported sdist host: {artifact['url']}")
    with tempfile.TemporaryFile() as archive:
        digest = hashlib.sha256()
        with urllib.request.urlopen(artifact["url"], timeout=30) as response:
            while chunk := response.read(1024 * 1024):
                archive.write(chunk)
                digest.update(chunk)
        if f"sha256:{digest.hexdigest()}" != artifact["hash"]:
            raise ValueError("Downloaded sdist SHA-256 differs from uv.lock")
        archive.seek(0)
        notices = []
        with tarfile.open(fileobj=archive, mode="r:*") as contents:
            for entry in sorted(contents.getmembers(), key=lambda item: item.name):
                if not entry.isfile() or not is_notice(entry.name):
                    continue
                if entry.size > 10 * 1024 * 1024:
                    raise ValueError(f"License candidate too large: {entry.name}")
                with contents.extractfile(entry) as source:
                    record = notice_record(entry.name, source.read(), artifact)
                if record:
                    notices.append(record)
        return notices


def locked_packages(lock, project_name):
    packages = []
    for package in lock["package"]:
        source = package["source"]
        if source == {"editable": "."} and canonical_name(package["name"]) == canonical_name(project_name):
            continue
        if source.get("registry", "").rstrip("/") != "https://pypi.org/simple":
            raise ValueError(f"Unsupported dependency source for {package['name']}: {source}; review it explicitly")
        packages.append(package)
    return sorted(packages, key=lambda package: (package["name"], package["version"]))


def read_wheel(package):
    wheel = min(package["wheels"], key=lambda item: (item["size"], item["url"]))
    url = urlsplit(wheel["url"])
    if url.scheme != "https" or url.hostname != "files.pythonhosted.org":
        raise ValueError(f"Unsupported wheel host: {wheel['url']}")
    for attempt in range(3):
        try:
            request = urllib.request.Request(wheel["url"], headers={"User-Agent": "newton-samples-license-inventory/1"})
            with tempfile.TemporaryFile() as archive:
                digest = hashlib.sha256()
                with urllib.request.urlopen(request, timeout=30) as response:
                    while chunk := response.read(1024 * 1024):
                        archive.write(chunk)
                        digest.update(chunk)
                if f"sha256:{digest.hexdigest()}" != wheel["hash"]:
                    raise ValueError("Downloaded wheel SHA-256 differs from uv.lock")
                archive.seek(0)
                with zipfile.ZipFile(archive) as contents:
                    metadata_paths = [
                        name
                        for name in contents.namelist()
                        if name.endswith(".dist-info/METADATA") and name.count("/") == 1
                    ]
                    if len(metadata_paths) != 1:
                        raise ValueError("Expected exactly one wheel METADATA file")
                    metadata = BytesParser(policy=policy.default).parsebytes(contents.read(metadata_paths[0]))
                    dist_info = metadata_paths[0].rsplit("/", 1)[0]
                    declared_paths = {
                        f"{dist_info}/{prefix}{name}"
                        for name in metadata.get_all("License-File", [])
                        for prefix in ("", "licenses/")
                    }
                    notices = []
                    for entry in sorted(contents.infolist(), key=lambda item: item.filename):
                        if entry.is_dir() or not (is_notice(entry.filename) or entry.filename in declared_paths):
                            continue
                        if entry.file_size > 10 * 1024 * 1024:
                            raise ValueError(f"License candidate too large: {entry.filename}")
                        record = notice_record(entry.filename, contents.read(entry), wheel)
                        if record:
                            notices.append(record)
                if not notices:
                    notices = sdist_notices(package)
                return wheel, metadata, notices
        except urllib.error.HTTPError as error:
            if error.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise
        time.sleep(attempt + 1)
    raise RuntimeError(f"Could not fetch {wheel['url']}")


def license_record(package, wheel, metadata, notices):
    if canonical_name(metadata["Name"]) != canonical_name(package["name"]) or metadata["Version"] != package["version"]:
        raise ValueError("Wheel contains a different package or version")
    expression = (metadata.get("License-Expression") or "").strip()
    license_text = (metadata.get("License") or "").strip()
    if license_text.upper() in {"UNKNOWN", "N/A", "NONE"}:
        license_text = ""
    classifiers = [item for item in metadata.get_all("Classifier", []) if item.startswith("License ::")]
    if not notices:
        raise ValueError("No license/notice files found in locked wheel; upstream license review is needed")
    for name in metadata.get_all("License-File", []):
        if not any(notice["path"].endswith("/" + name) for notice in notices):
            raise ValueError(f"Declared License-File was not collected: {name}")
    return {
        "name": package["name"],
        "version": package["version"],
        "source": package["source"],
        "wheel": wheel,
        "license_expression": expression,
        "license": license_text,
        "license_classifiers": classifiers,
        "declared_license_files": metadata.get_all("License-File", []),
        "project_urls": metadata.get_all("Project-URL", []),
        "notices": notices,
    }


def collect(package):
    try:
        return license_record(package, *read_wheel(package)), None
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile, tarfile.TarError) as error:
        return None, f"{package['name']}=={package['version']}: {error}"


def cell(value):
    return (
        " ".join(value.split()).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("|", "&#124;")
    )


def render(report, license_link="licenses.txt"):
    lines = [
        "# Generated dependency license inventory",
        "",
        f"uv.lock SHA-256 (LF line endings): `{report['lock_sha256']}`",
        "",
        f"pyproject.toml SHA-256 (LF line endings): `{report['pyproject_sha256']}`",
        "",
        "Includes every locked third-party package/version across platforms, Python versions, extras, and dev groups.",
        "This is a superset of any individual installation. The local project is excluded.",
        "",
        "Generated from the smallest locked wheel per package/version, verified against its uv.lock SHA-256.",
        "If the wheel omits license files, the locked source archive is checked as a fallback.",
        "Archives are never installed or executed. Other platform wheels may bundle different code.",
        "The JSON companion records selected wheels, declarations, and collected license/notice files.",
        f"[Collected license and notice texts]({license_link}) include bundled component notices where present in those files.",
        "This is review evidence, not an OSRB approval, compatibility check, or exhaustive cross-platform license audit.",
        "",
        "Build backend requirements (not resolved in uv.lock): "
        + ", ".join(f"`{item}`" for item in report["build_requires"]),
        "",
        "| Component | Locked version | Declared license |",
        "|---|---|---|",
    ]
    for record in report["packages"]:
        label = record["license_expression"] or record["license"]
        if not label or len(label) > 160 or "\n" in label:
            label = "; ".join(record["license_classifiers"]) or "See collected license texts"
        url = f"https://pypi.org/project/{quote(record['name'])}/{quote(record['version'])}/"
        lines.append(f"| [{cell(record['name'])}]({url}) | {cell(record['version'])} | {cell(label)} |")
    if report["errors"]:
        lines.extend(["", "## Incomplete inventory — generation failed", ""])
        lines.extend(f"- {cell(error)}" for error in report["errors"])
    return "\n".join(lines) + "\n"


def updated_notices(current, report):
    """Replace only the generated section; preserve hand-written attribution."""
    if report["errors"]:
        raise ValueError("Refusing to update notices with an incomplete inventory")
    if current.count(BEGIN_NOTICES) != 1 or current.count(END_NOTICES) != 1:
        raise ValueError("Expected exactly one generated dependency notices block")
    prefix, rest = current.split(BEGIN_NOTICES)
    _, suffix = rest.split(END_NOTICES)
    generated = render(report, LICENSE_PATH).replace(
        "# Generated dependency license inventory", "### Generated dependency license inventory", 1
    )
    return prefix + BEGIN_NOTICES + "\n\n" + generated + "\n" + END_NOTICES + suffix


def render_texts(report):
    texts = [f"uv.lock SHA-256 (LF line endings): {report['lock_sha256']}\n"]
    for record in report["packages"]:
        texts.append(f"\n{'=' * 80}\n{record['name']}=={record['version']}\nWheel: {record['wheel']['url']}\n")
        for notice in record["notices"]:
            texts.append(f"\n--- {notice['path']} ---\nArchive: {notice['archive']['url']}\n{notice['text']}\n")
    return "".join(texts)


def sync_notices(root, report, check=False):
    notices_path = root / "THIRD_PARTY_NOTICES.md"
    current = normalized_bytes(notices_path).decode("utf-8")
    expected = {
        notices_path: updated_notices(current, report),
        root / LICENSE_PATH: render_texts(report),
    }
    changed = [path for path, text in expected.items() if not path.exists() or normalized_bytes(path) != text.encode()]
    if check:
        for path in changed:
            print(f"Stale generated file: {path.relative_to(root)}", file=sys.stderr)
        return 1 if changed else 0
    for path in changed:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(expected[path], encoding="utf-8", newline="\n")
    print(f"Updated {len(changed)} generated notices files.")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, default=ROOT / "test-results" / "dependency-licenses")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write-notices", action="store_true", help="Update the checked-in notices and license texts.")
    mode.add_argument("--check", action="store_true", help="Fail when checked-in notices differ from the lockfile.")
    args = parser.parse_args(argv)
    lock_bytes = normalized_bytes(args.root / "uv.lock")
    project_bytes = normalized_bytes(args.root / "pyproject.toml")
    project = tomllib.loads(project_bytes.decode("utf-8"))
    report = {
        "lock_sha256": hashlib.sha256(lock_bytes).hexdigest(),
        "pyproject_sha256": hashlib.sha256(project_bytes).hexdigest(),
        "build_requires": project["build-system"]["requires"],
        "packages": [],
        "errors": [],
    }
    try:
        packages = locked_packages(tomllib.loads(lock_bytes.decode("utf-8")), project["project"]["name"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            for record, error in pool.map(collect, packages):
                if error:
                    report["errors"].append(error)
                else:
                    report["packages"].append(record)
    except ValueError as error:
        report["errors"].append(str(error))
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "inventory.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    (args.output / "inventory.md").write_text(render(report), encoding="utf-8", newline="\n")
    (args.output / "licenses.txt").write_text(render_texts(report), encoding="utf-8", newline="\n")
    print(f"Inventoried {len(report['packages'])} locked package/version entries; {len(report['errors'])} errors.")
    for error in report["errors"]:
        print(error, file=sys.stderr)
    if report["errors"]:
        return 1
    if args.write_notices or args.check:
        return sync_notices(args.root, report, check=args.check)
    return 0


if __name__ == "__main__":
    sys.exit(main())
