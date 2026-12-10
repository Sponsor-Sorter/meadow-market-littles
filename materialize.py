"""Verify a durable static deployment package and apply explicitly pinned public-source changes."""
import argparse
import hashlib
import json
from pathlib import Path
import tarfile
import urllib.parse
import urllib.request
import zipfile
from split_artifact import site_path, partition, digest_file, LIMIT

META = ".well-known/fairplay-hosting-integrity.json"


def apply_overlays(out, cfg, meta, reader=None):
    reader = reader or (lambda url: urllib.request.urlopen(url, timeout=60).read(100_000_001))
    history = []
    changed = set()
    for change in cfg.get("overlays", []):
        name = site_path(change["path"])
        if name == META or any(p in (".git", ".github") for p in name.split("/")):
            raise ValueError("Reserved overlay path")
        if name in changed or (cfg["site"] == "root" and partition(name)[0] != "root"):
            raise ValueError("Repeated or wrong-site overlay path")
        changed.add(name)
        target = out / name
        old = digest_file(target) if target.is_file() else None
        if old != change["old_sha256"]:
            raise ValueError("Overlay old-byte precondition failed: " + name)
        commit = change["commit"]
        if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
            raise ValueError("Overlay requires an exact canonical source commit")
        source = name if cfg["site"] == "root" else cfg["site"] + "/" + name
        url = "https://raw.githubusercontent.com/Sponsor-Sorter/Demo/" + commit + "/" + urllib.parse.quote(source, safe="/")
        data = reader(url)
        if len(data) != change["bytes"] or len(data) >= 100_000_000 or hashlib.sha256(data).hexdigest() != change["sha256"]:
            raise ValueError("Overlay new-byte hash/size mismatch: " + name)
        git_sha = hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest()
        if git_sha != change["git_blob_sha"]:
            raise ValueError("Overlay source Git blob mismatch: " + name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        history.append({"path": name, "source_commit": commit, "git_blob_sha": git_sha,
                        "old_sha256": old, "sha256": change["sha256"]})
    if history:
        rows = []
        total = 0
        for p in sorted(out.rglob("*")):
            if not p.is_file():
                continue
            name = p.relative_to(out).as_posix()
            if name == META:
                continue
            size = p.stat().st_size
            total += size
            rows.append({"path": name, "source_path": name if cfg["site"] == "root" else cfg["site"] + "/" + name,
                         "bytes": size, "sha256": digest_file(p)})
        meta["files"] = rows
        meta["overlays"] = meta.get("overlays", []) + history
        meta["partitions"][cfg["site"]] = {"files": len(rows), "bytes": total}
        meta["baseline_bytes_changed"] = len({x["path"] for x in meta["overlays"]})
        (out / META).write_text(json.dumps(meta, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf8")
    return meta


def materialize(source, cfg, output):
    spec = cfg["input"]
    if Path(source).stat().st_size != spec["bytes"] or digest_file(source) != spec["sha256"]:
        raise ValueError("Pinned deployment source length/SHA256 failed")
    out = Path(output)
    if out.exists():
        raise ValueError("Output must not exist")
    out.mkdir(parents=True)
    seen, rows, metadata = set(), {}, None
    archive = zipfile.ZipFile(source) if spec["kind"] == "actions" else None
    try:
        if archive:
            entries = archive.infolist()
            if len(entries) != 1 or entries[0].filename != "artifact.tar" or entries[0].file_size >= LIMIT:
                raise ValueError("Unexpected Pages source package")
            stream = archive.open(entries[0])
        elif spec["kind"] == "release":
            stream = open(source, "rb")
        else:
            raise ValueError("Unknown pinned package kind")
        with stream, tarfile.open(fileobj=stream, mode="r|*") as tar:
            for member in tar:
                if member.isdir():
                    if member.name not in (".", "./"):
                        site_path(member.name.rstrip("/"))
                    continue
                name = site_path(member.name)
                if not member.isfile() or member.issym() or member.islnk() or name in seen:
                    raise ValueError("Invalid or duplicate package member")
                if any(p in (".git", ".github") for p in name.split("/")) or member.size >= 100_000_000:
                    raise ValueError("Reserved or oversized member")
                seen.add(name)
                target = out / name
                target.parent.mkdir(parents=True, exist_ok=True)
                h, count = hashlib.sha256(), 0
                with tar.extractfile(member) as src, target.open("xb") as dest:
                    for chunk in iter(lambda: src.read(1024 * 1024), b""):
                        h.update(chunk)
                        count += len(chunk)
                        dest.write(chunk)
                if count != member.size:
                    raise ValueError("Truncated package member")
                if name == META:
                    if count > 2_000_000 or h.hexdigest() != cfg["input_integrity_sha256"]:
                        raise ValueError("Pinned package integrity manifest failed")
                    metadata = json.loads(target.read_text(encoding="utf8"))
                else:
                    rows[name] = {"bytes": count, "sha256": h.hexdigest()}
    finally:
        if archive:
            archive.close()
    if not metadata or metadata["site"] != cfg["site"]:
        raise ValueError("Wrong or missing site integrity manifest")
    expected = {}
    for row in metadata["files"]:
        name = site_path(row["path"])
        if name in expected:
            raise ValueError("Duplicate integrity row")
        expected[name] = {"bytes": row["bytes"], "sha256": row["sha256"]}
    if rows != expected:
        raise ValueError("Package file-set or per-file byte integrity failed")
    metadata = apply_overlays(out, cfg, metadata)
    if not (out / "index.html").is_file():
        raise ValueError("No site index")
    total = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    if total >= LIMIT:
        raise ValueError("Published site headroom exceeded")
    summary = {"site": cfg["site"], "source": spec, "files": len(metadata["files"]),
               "bytes": total, "integrity_sha256": digest_file(out / META),
               "overlays": metadata.get("overlays", []), "release_tag": cfg["release_tag"]}
    print(json.dumps(summary, sort_keys=True))
    return summary


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("source")
    p.add_argument("config")
    p.add_argument("output")
    a = p.parse_args()
    materialize(a.source, json.loads(Path(a.config).read_text(encoding="utf8")), a.output)
