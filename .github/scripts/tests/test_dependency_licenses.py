# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import unittest
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "dependency_licenses", Path(__file__).resolve().parents[1] / "dependency_licenses.py"
)
licenses = importlib.util.module_from_spec(spec)
spec.loader.exec_module(licenses)


def wheel_bytes(notice=True, vendored_metadata=False, name="demo"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{name}-1.0.dist-info/METADATA", f"Name: {name}\nVersion: 1.0\nLicense-Expression: MIT\n")
        if notice:
            archive.writestr(f"{name}-1.0.dist-info/licenses/LICENSE.txt", "Copyright Example\nMIT license text\n")
            archive.writestr(f"{name}-1.0.dist-info/licenses/NOTICE", "Bundled component notice\n")
        if vendored_metadata:
            archive.writestr("vendor/other-2.0.dist-info/METADATA", "Name: other\nVersion: 2.0\n")
    return buffer.getvalue()


def package_for(data, version="1.0"):
    return {
        "name": "demo",
        "version": version,
        "source": {"registry": "https://pypi.org/simple"},
        "wheels": [
            {
                "url": "https://files.pythonhosted.org/packages/demo.whl",
                "size": len(data),
                "hash": "sha256:" + hashlib.sha256(data).hexdigest(),
            }
        ],
    }


class DependencyLicenseTests(unittest.TestCase):
    def report(self):
        return {
            "lock_sha256": "example-lock-hash",
            "pyproject_sha256": "example-project-hash",
            "build_requires": ["uv_build>=0.11.0"],
            "packages": [],
            "errors": [],
        }

    def test_write_and_check_preserve_manual_notices_and_are_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "THIRD_PARTY_NOTICES.md"
            path.write_text(
                f"Copied code and asset notices\n{licenses.BEGIN_NOTICES}\nold\n{licenses.END_NOTICES}\nManual suffix\n",
                encoding="utf-8",
            )
            self.assertEqual(licenses.sync_notices(root, self.report()), 0)
            first = path.read_bytes()
            self.assertTrue(first.startswith(b"Copied code and asset notices\n"))
            self.assertTrue(first.endswith(b"Manual suffix\n"))
            self.assertTrue((root / licenses.LICENSE_PATH).is_file())
            self.assertEqual(licenses.sync_notices(root, self.report(), check=True), 0)
            self.assertEqual(licenses.sync_notices(root, self.report()), 0)
            self.assertEqual(path.read_bytes(), first)

    def test_changed_lock_fails_check_without_writing_then_updates_both_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "THIRD_PARTY_NOTICES.md"
            path.write_text(f"{licenses.BEGIN_NOTICES}\n{licenses.END_NOTICES}\n", encoding="utf-8")
            report = self.report()
            licenses.sync_notices(root, report)
            original = path.read_bytes()
            report["lock_sha256"] = "updated-lock-hash"
            self.assertEqual(licenses.sync_notices(root, report, check=True), 1)
            self.assertEqual(path.read_bytes(), original)
            licenses.sync_notices(root, report)
            self.assertIn(b"updated-lock-hash", path.read_bytes())
            self.assertIn(b"updated-lock-hash", (root / licenses.LICENSE_PATH).read_bytes())
            self.assertEqual(licenses.sync_notices(root, report, check=True), 0)

    def test_incomplete_report_cannot_overwrite_notices(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "THIRD_PARTY_NOTICES.md"
            original = f"{licenses.BEGIN_NOTICES}\nold\n{licenses.END_NOTICES}\n".encode()
            path.write_bytes(original)
            report = self.report()
            report["errors"] = ["missing license"]
            with self.assertRaisesRegex(ValueError, "incomplete inventory"):
                licenses.sync_notices(root, report)
            self.assertEqual(path.read_bytes(), original)

    def test_line_endings_do_not_change_input_hashes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "uv.lock"
            path.write_bytes(b"first\r\nsecond\r\n")
            self.assertEqual(licenses.normalized_bytes(path), b"first\nsecond\n")

    def test_ambiguous_generation_markers_are_rejected(self):
        for current in ("no markers", licenses.BEGIN_NOTICES * 2 + licenses.END_NOTICES):
            with self.assertRaisesRegex(ValueError, "exactly one"):
                licenses.updated_notices(current, self.report())

    def test_inventory_includes_all_locked_variants_and_dev_packages(self):
        packages = [
            {"name": "local-project", "source": {"editable": "."}},
            package_for(b"", "1.0"),
            package_for(b"", "2.0"),
            {**package_for(b""), "name": "dev-only"},
        ]
        self.assertEqual(len(licenses.locked_packages({"package": packages}, "local_project")), 3)

    def test_non_registry_sources_are_not_silently_omitted(self):
        package = {"name": "demo", "source": {"git": "https://example.com/demo"}}
        with self.assertRaisesRegex(ValueError, "Unsupported dependency source"):
            licenses.locked_packages({"package": [package]}, "local-project")

    def test_reads_notices_and_ignores_vendored_package_metadata(self):
        data = wheel_bytes(vendored_metadata=True)
        package = package_for(data)
        with patch.object(licenses.urllib.request, "urlopen", return_value=io.BytesIO(data)):
            record = licenses.license_record(package, *licenses.read_wheel(package))
        self.assertEqual(record["license_expression"], "MIT")
        self.assertEqual(len(record["notices"]), 2)
        self.assertTrue(any("Bundled component notice" in item["text"] for item in record["notices"]))

    def test_hash_mismatch_fails_before_reading_archive(self):
        package = package_for(b"expected archive")
        with patch.object(licenses.urllib.request, "urlopen", return_value=io.BytesIO(b"wrong archive")):
            record, error = licenses.collect(package)
        self.assertIsNone(record)
        self.assertIn("SHA-256 differs", error)

    def test_missing_license_files_fail(self):
        data = wheel_bytes(notice=False)
        with patch.object(licenses.urllib.request, "urlopen", return_value=io.BytesIO(data)):
            record, error = licenses.collect(package_for(data))
        self.assertIsNone(record)
        self.assertIn("No license/notice files", error)

    def test_source_archive_fallback_is_hash_verified_and_collected(self):
        wheel = wheel_bytes(notice=False)
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            data = b"Copyright Example\nSource license text\n"
            entry = tarfile.TarInfo("demo-1.0/license.txt")
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        sdist = buffer.getvalue()
        package = package_for(wheel)
        package["sdist"] = {
            "url": "https://files.pythonhosted.org/packages/demo.tar.gz",
            "hash": "sha256:" + hashlib.sha256(sdist).hexdigest(),
        }
        with patch.object(licenses.urllib.request, "urlopen", side_effect=[io.BytesIO(wheel), io.BytesIO(sdist)]):
            record, error = licenses.collect(package)
        self.assertIsNone(error)
        self.assertEqual(record["notices"][0]["text"], data.decode())
        self.assertEqual(record["notices"][0]["archive"], package["sdist"])

    def test_wrong_package_metadata_fails(self):
        data = wheel_bytes(name="other")
        with patch.object(licenses.urllib.request, "urlopen", return_value=io.BytesIO(data)):
            record, error = licenses.collect(package_for(data))
        self.assertIsNone(record)
        self.assertIn("different package or version", error)

    def test_explicit_license_file_with_unusual_name_is_collected(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("demo-1.0.dist-info/METADATA", "Name: demo\nVersion: 1.0\nLicense-File: AUTHORS\n")
            archive.writestr("demo-1.0.dist-info/AUTHORS", "Required attribution\n")
        data = buffer.getvalue()
        with patch.object(licenses.urllib.request, "urlopen", return_value=io.BytesIO(data)):
            record, error = licenses.collect(package_for(data))
        self.assertIsNone(error)
        self.assertEqual(record["notices"][0]["text"], "Required attribution\n")

    def test_missing_declared_file_fails_even_with_another_notice(self):
        metadata = BytesParser(policy=policy.default).parsebytes(b"Name: demo\nVersion: 1.0\nLicense-File: AUTHORS\n")
        with self.assertRaisesRegex(ValueError, "Declared License-File was not collected"):
            licenses.license_record(package_for(b""), {}, metadata, [{"path": "demo.dist-info/LICENSE"}])

    def test_partial_report_is_saved_but_exit_status_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lock = b'version = 1\n[[package]]\nname = "demo"\nversion = "1.0"\nsource = { registry = "https://pypi.org/simple" }\n'
            (root / "uv.lock").write_bytes(lock)
            (root / "pyproject.toml").write_text(
                '[project]\nname = "local"\n[build-system]\nrequires = ["uv_build>=0.11.0"]\n', encoding="utf-8"
            )
            with patch.object(licenses, "collect", return_value=(None, "demo: missing license")):
                status = licenses.main(["--root", directory, "--output", str(root / "output")])
            report = json.loads((root / "output/inventory.json").read_text(encoding="utf-8"))
            self.assertEqual(status, 1)
            self.assertEqual(report["lock_sha256"], hashlib.sha256(lock).hexdigest())
            self.assertIn("generation failed", (root / "output/inventory.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
