"""Partition a pinned, already-rendered Pages artifact without rebuilding it."""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import tarfile
import zipfile

PREFIXES = ("frontlines", "meadow-and-market", "meadow-market-littles")
LIMIT = 950_000_000  # Leave headroom below the documented 1 GB site limit.


def site_path(name):
    if not isinstance(name, str) or "\\" in name or "\x00" in name:
        raise ValueError("Invalid archive path")
    while name.startswith("./"):
        name = name[2:]
    if not name or name.startswith("/") or any(p in ("", ".", "..") for p in name.split("/")):
        raise ValueError("Non-canonical archive path: " + name)
    return name


def partition(name):
    first, slash, rest = name.partition("/")
    if first in PREFIXES:
        if not slash or not rest:
            raise ValueError("Game prefix must be a directory")
        return first, rest
    return "root", name


def digest_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def split(archive, baseline, site, output):
    if site not in ("root", *PREFIXES):
        raise ValueError("Unknown site")
    out = Path(output)
    if out.exists():
        raise ValueError("Output must not already exist")
    expected = set(baseline["published_paths"])
    if len(expected) != baseline["published_files"]:
        raise ValueError("Duplicate or missing expected paths")
    for name in expected:
        if site_path(name) != name:
            raise ValueError("Invalid baseline path")
    if Path(archive).stat().st_size != baseline["artifact_bytes"]:
        raise ValueError("Source artifact length mismatch")
    if digest_file(archive) != baseline["artifact_sha256"]:
        raise ValueError("Source artifact SHA256 mismatch")
    out.mkdir(parents=True)
    seen, selected, totals = set(), [], {k: {"files": 0, "bytes": 0} for k in ("root", *PREFIXES)}
    with zipfile.ZipFile(archive) as z:
        entries = z.infolist()
        if len(entries) != 1 or entries[0].filename not in ("artifact.tar", "archive.tar"):
            raise ValueError("Expected exactly one Pages tar")
        if entries[0].file_size > 3_000_000_000:
            raise ValueError("Unexpected source tar size")
        with z.open(entries[0]) as stream, tarfile.open(fileobj=stream, mode="r|*") as tar:
            for member in tar:
                if member.isdir():
                    if member.name not in (".", "./"):
                        site_path(member.name.rstrip("/"))
                    continue
                name = site_path(member.name)
                if not member.isfile() or member.issym() or member.islnk():
                    raise ValueError("Only regular published files are permitted")
                if name not in expected or name in seen:
                    raise ValueError("Unexpected or duplicate published file: " + name)
                if member.size < 0 or member.size >= 100_000_000:
                    raise ValueError("Unexpected individual file size: " + name)
                seen.add(name)
                owner, relative = partition(name)
                totals[owner]["files"] += 1
                totals[owner]["bytes"] += member.size
                if totals[owner]["bytes"] >= LIMIT:
                    raise ValueError("Site capacity/headroom exceeded: " + owner)
                if owner != site:
                    continue
                target = out.joinpath(*PurePosixPath(relative).parts)
                if not target.resolve().is_relative_to(out.resolve()):
                    raise ValueError("Output escapes target")
                target.parent.mkdir(parents=True, exist_ok=True)
                h, count = hashlib.sha256(), 0
                src = tar.extractfile(member)
                with target.open("xb") as dest:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        h.update(chunk)
                        count += len(chunk)
                        dest.write(chunk)
                if count != member.size:
                    raise ValueError("Truncated file: " + name)
                os.chmod(target, 0o644)
                selected.append({"source_path": name, "path": relative, "bytes": count, "sha256": h.hexdigest()})
    if seen != expected:
        raise ValueError("Source archive published-path set differs from accepted baseline")
    if not (out / "index.html").is_file():
        raise ValueError("Selected site has no existing index.html")
    integrity = out / ".well-known/fairplay-hosting-integrity.json"
    if integrity.exists():
        raise ValueError("Integrity metadata would overwrite an existing published file")
    report = {"format": "fairplay-pages-partition-v1", "source_commit": baseline["source_commit"],
              "source_tree": baseline["source_tree"], "artifact_id": baseline["artifact_id"],
              "artifact_sha256": baseline["artifact_sha256"], "site": site,
              "partitions": totals, "files": sorted(selected, key=lambda x: x["path"]),
              "baseline_bytes_changed": 0, "added_metadata_path": ".well-known/fairplay-hosting-integrity.json"}
    integrity.parent.mkdir(parents=True, exist_ok=True)
    integrity.write_text(json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf8")
    actual_files = [p for p in out.rglob("*") if p.is_file()]
    tar_upper = sum(512 + ((p.stat().st_size + 511) // 512) * 512 for p in actual_files) + 512 * (len(actual_files) + 100) + 10240
    if tar_upper >= LIMIT:
        raise ValueError("Conservative tar size exceeds capacity/headroom")
    summary = {k: v for k, v in report.items() if k != "files"}
    summary.update({"selected_files": len(selected), "conservative_tar_bytes": tar_upper,
                    "metadata_sha256": digest_file(integrity)})
    print(json.dumps(summary, sort_keys=True))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as f:
            f.write("Verified exact accepted website partition\n\n```json\n" + json.dumps(summary, indent=2) + "\n```\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("archive")
    parser.add_argument("baseline")
    parser.add_argument("site", choices=("root", *PREFIXES))
    parser.add_argument("output")
    args = parser.parse_args()
    split(args.archive, json.loads(Path(args.baseline).read_text(encoding="utf8")), args.site, args.output)
