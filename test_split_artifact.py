import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile
from split_artifact import split, site_path, partition


class PartitionTests(unittest.TestCase):
    def fixture(self, directory, extra=(), omit=()):
        files = {"index.html": b"root\r\n", "CNAME": b"sponsorsorter.com\n",
                 "game-reviews.html": b"existing shared review page",
                 "frontlines/index.html": b"redirect116", "frontlines/builds/116/index.wasm": bytes(range(256)) * 4096,
                 "frontlines/builds/115/wardrobe.pack.json": b"immutable115wardrobe",
                 "meadow-and-market/index.html": b"farm279", "meadow-and-market/sw.js": b"original-sw",
                 "meadow-market-littles/index.html": b"littles135", "meadow-market-littles/sw.js": b"private136-gate-unchanged"}
        tar_bytes = io.BytesIO()
        with tarfile.open(fileobj=tar_bytes, mode="w") as tar:
            for name, data in files.items():
                if name in omit:
                    continue
                info = tarfile.TarInfo("./" + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            for info, data in extra:
                tar.addfile(info, io.BytesIO(data))
        archive = Path(directory) / "source.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as z:
            z.writestr("artifact.tar", tar_bytes.getvalue())
        baseline = {"published_paths": list(files), "published_files": len(files),
                    "artifact_bytes": archive.stat().st_size, "artifact_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
                    "source_commit": "a" * 40, "source_tree": "b" * 40, "artifact_id": 1}
        return archive, baseline, files

    def test_four_partitions_preserve_every_original_byte_and_url(self):
        with tempfile.TemporaryDirectory() as d:
            archive, baseline, original = self.fixture(d)
            reconstructed = {}
            for site in ("root", "frontlines", "meadow-and-market", "meadow-market-littles"):
                output = Path(d) / site
                report = split(archive, baseline, site, output)
                for row in report["files"]:
                    data = (output / row["path"]).read_bytes()
                    self.assertEqual(data, original[row["source_path"]])
                    self.assertEqual(hashlib.sha256(data).hexdigest(), row["sha256"])
                    self.assertNotIn(row["source_path"], reconstructed)
                    reconstructed[row["source_path"]] = data
                self.assertTrue((output / report["added_metadata_path"]).is_file())
            self.assertEqual(reconstructed, original)

    def test_paths_reject_traversal_and_platform_ambiguity(self):
        for name in ("../x", "/x", "a/../x", "a//x", "a/./x", "a\\x", "\x00", "", "./../x"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                site_path(name)
        self.assertEqual(partition("frontlines-tools/index.html"), ("root", "frontlines-tools/index.html"))
        self.assertEqual(partition("frontlines/builds/116/a.js"), ("frontlines", "builds/116/a.js"))

    def test_integrity_and_complete_manifest_fail_closed(self):
        for change in ("digest", "length", "missing", "extra", "duplicate", "symlink", "traversal"):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as d:
                extra = []
                if change in ("extra", "duplicate", "traversal"):
                    name = {"extra": "extra.txt", "duplicate": "index.html", "traversal": "../escape"}[change]
                    info = tarfile.TarInfo(name)
                    info.size = 1
                    extra.append((info, b"x"))
                if change == "symlink":
                    info = tarfile.TarInfo("link")
                    info.type = tarfile.SYMTYPE
                    info.linkname = "/outside"
                    extra.append((info, b""))
                archive, baseline, _ = self.fixture(d, extra, ("CNAME",) if change == "missing" else ())
                if change == "digest":
                    baseline["artifact_sha256"] = "0" * 64
                if change == "length":
                    baseline["artifact_bytes"] += 1
                with self.assertRaises(ValueError):
                    split(archive, baseline, "root", Path(d) / "output")

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as d:
            archive, baseline, _ = self.fixture(d)
            out = Path(d) / "out"
            out.mkdir()
            (out / "existing").write_bytes(b"keep")
            with self.assertRaises(ValueError):
                split(archive, baseline, "root", out)
            self.assertEqual((out / "existing").read_bytes(), b"keep")


if __name__ == "__main__":
    unittest.main()
