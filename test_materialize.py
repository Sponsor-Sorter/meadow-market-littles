import copy
import hashlib
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from split_artifact import split, digest_file
import test_split_artifact as fixtures
from materialize import META, materialize, apply_overlays


class PackageTests(unittest.TestCase):
    def fixture(self, d, bad_rows=False):
        archive, baseline, _ = fixtures.PartitionTests().fixture(d)
        site = Path(d) / "original"
        meta = split(archive, baseline, "frontlines", site)
        if bad_rows:
            meta["files"].pop()
            (site / META).write_text(json.dumps(meta), encoding="utf8")
        package = Path(d) / "source.tar"
        with tarfile.open(package, "w") as tar:
            tar.add(site, arcname=".")
        cfg = {"site": "frontlines", "release_tag": "baseline-test",
               "input": {"kind": "release", "bytes": package.stat().st_size, "sha256": digest_file(package)},
               "input_integrity_sha256": digest_file(site / META), "overlays": []}
        return package, cfg, site, meta

    def test_durable_package_preserves_every_existing_file(self):
        with tempfile.TemporaryDirectory() as d:
            package, cfg, original, _ = self.fixture(d)
            output = Path(d) / "out"
            result = materialize(package, cfg, output)
            for p in original.rglob("*"):
                if p.is_file():
                    self.assertEqual(p.read_bytes(), (output / p.relative_to(original)).read_bytes())
            self.assertEqual(result["integrity_sha256"], cfg["input_integrity_sha256"])

    def test_package_integrity_failures_block_delivery(self):
        for mutation in ("digest", "length", "metadata", "rows"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as d:
                package, cfg, _, _ = self.fixture(d, bad_rows=mutation == "rows")
                if mutation == "digest":
                    cfg["input"]["sha256"] = "0" * 64
                if mutation == "length":
                    cfg["input"]["bytes"] += 1
                if mutation == "metadata":
                    cfg["input_integrity_sha256"] = "0" * 64
                with self.assertRaises(ValueError):
                    materialize(package, cfg, Path(d) / "out")

    def test_exact_commit_overlay_and_old_byte_precondition(self):
        with tempfile.TemporaryDirectory() as d:
            _, cfg, site, meta = self.fixture(d)
            data = b"qualified-next-release\n"
            change = {"path": "index.html", "old_sha256": digest_file(site / "index.html"), "commit": "c" * 40,
                      "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                      "git_blob_sha": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()}
            cfg["overlays"] = [change]
            calls = []
            result = apply_overlays(site, cfg, meta, lambda url: calls.append(url) or data)
            self.assertEqual(calls, ["https://raw.githubusercontent.com/Sponsor-Sorter/Demo/" + "c" * 40 + "/frontlines/index.html"])
            self.assertEqual((site / "index.html").read_bytes(), data)
            self.assertEqual(result["baseline_bytes_changed"], 1)
            with self.assertRaises(ValueError):
                apply_overlays(site, cfg, meta, lambda url: data)

    def test_unpinned_or_escaping_overlays_fail(self):
        for mutation in ("path", "reserved", "commit", "old", "new", "blob", "length"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as d:
                _, cfg, site, meta = self.fixture(d)
                data = b"candidate"
                row = {"path": "index.html", "old_sha256": digest_file(site / "index.html"), "commit": "a" * 40,
                       "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                       "git_blob_sha": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()}
                if mutation == "path": row["path"] = "../escape"
                if mutation == "reserved": row["path"] = META
                if mutation == "commit": row["commit"] = "main"
                if mutation == "old": row["old_sha256"] = "0" * 64
                if mutation == "new": row["sha256"] = "0" * 64
                if mutation == "blob": row["git_blob_sha"] = "0" * 40
                if mutation == "length": row["bytes"] += 1
                cfg["overlays"] = [row]
                with self.assertRaises(ValueError):
                    apply_overlays(site, cfg, copy.deepcopy(meta), lambda url: data)


if __name__ == "__main__":
    unittest.main()
