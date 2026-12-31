"""Self-contained Git snapshots. Only a published JSON file commits a generation."""
import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .git import git, refs, submodules

STAMP = r"\d{8}T\d{12}Z"
HEX = r"[0-9a-f]{64}"
NAMES = {"bundle": STAMP + r"\.bundle", "lfs": "lfs-" + HEX + r"\.tar",
         "zip": "source-" + HEX + r"\.zip"}


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def describe(path):
    return {"name": path.name, "size": path.stat().st_size, "sha256": digest(path)}


def read_manifest(path):
    info = json.loads(path.read_text())
    if info["format"] != 1 or not info["refs"]:
        raise ValueError("Unsupported or empty manifest")
    for kind, item in info["files"].items():
        if not re.fullmatch(NAMES[kind], item["name"]):
            raise ValueError("Unsafe archive name")
    if info["files"]["bundle"]["name"] != path.with_suffix(".bundle").name:
        raise ValueError("Bundle name mismatch")
    if bool(info["lfs_objects"]) != ("lfs" in info["files"]):
        raise ValueError("Incomplete LFS manifest")
    return info


def valid(directory, item):
    path = directory / item["name"]
    return (not path.is_symlink() and path.is_file() and
            path.stat().st_size == item["size"] and digest(path) == item["sha256"])


def verify(path, require_zip=False):
    info = read_manifest(path)
    for kind, item in info["files"].items():
        if kind == "zip" and not require_zip:
            continue  # Convenience copies rotate independently of history.
        if not valid(path.parent, item):
            raise ValueError(f"Missing or corrupt {kind}: {item['name']}")
    return info


def object_path(repo, oid):
    if not re.fullmatch(HEX, oid):
        raise ValueError("Invalid LFS object ID")
    return repo / "lfs" / "objects" / oid[:2] / oid[2:4] / oid


def fetch_lfs(repo, url, token_file):
    output = git(repo, "lfs", "ls-files", "--all", "--long")
    ids = sorted(set(re.findall(r"^([0-9a-f]{64}) [*-] ", output, re.M)))
    if output and not ids:
        raise ValueError("Unexpected git-lfs output")
    if ids:
        if token_file:
            git(repo, "config", "lfs.url", url + "/info/lfs")
        git(repo, "lfs", "fetch", "--all", "origin", token_file=token_file)
        for oid in ids:
            if digest(object_path(repo, oid)) != oid:
                raise ValueError("Bad LFS object " + oid)
    return ids


def restore_lfs(archive, ids, repo):
    remaining = set(ids)
    with tarfile.open(archive, "r:") as tar:
        for member in tar:
            if member.name not in remaining or not member.isreg():
                raise ValueError("Unexpected LFS tar member")
            dest = object_path(repo, member.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(member) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out)
            if digest(dest) != member.name:
                raise ValueError("Corrupt LFS object")
            remaining.remove(member.name)
    if remaining:
        raise ValueError("Missing LFS objects")


def check_mirror(repo, info):
    git(repo, "fsck", "--full")
    if refs(repo) != info["refs"]:
        raise ValueError("Restored refs differ from manifest")


def restore(path, dest, mirror=False):
    path, dest = path.resolve(), dest.absolute()
    info = verify(path)
    if dest.exists() or dest.is_symlink():
        raise FileExistsError(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        restored = Path(tmp) / "repo"
        bundle = path.parent / info["files"]["bundle"]["name"]
        git(None, "clone", "--mirror", "--", bundle, restored)
        branch = info["default_branch"]
        git(restored, "symbolic-ref", "HEAD", "refs/heads/" + branch)
        check_mirror(restored, info)
        if info["lfs_objects"]:
            restore_lfs(path.parent / info["files"]["lfs"]["name"], info["lfs_objects"], restored)
        if not mirror:
            work = Path(tmp) / "work"
            work.mkdir()
            restored.rename(work / ".git")
            restored = work
            git(work, "config", "core.bare", "false")
            git(work, "config", "--remove-section", "remote.origin")
            git(work, "reset", "--hard", "HEAD")
            if info["lfs_objects"]:
                git(work, "lfs", "install", "--local", "--skip-repo")
                git(work, "lfs", "checkout")
        restored.rename(dest)


def generations(directory):
    return sorted((p for p in directory.glob("*.json")
                   if re.fullmatch(STAMP, p.stem)), reverse=True)


def rotate(directory, keep):
    paths = generations(directory)
    records = []
    for path in paths:
        try:
            records.append((path, read_manifest(path)))
        except (ValueError, KeyError, TypeError):
            # Never infer dependencies or delete artifacts from broken metadata.
            return
    active = records[:keep] if keep else records
    protected = {f["name"] for _, m in active for k, f in m["files"].items() if k != "zip"}
    if "zip" in records[0][1]["files"]:
        protected.add(records[0][1]["files"]["zip"]["name"])
    for path, _ in records[len(active):]:
        path.unlink()
    for _, m in records:
        for item in m["files"].values():
            if item["name"] not in protected:
                (directory / item["name"]).unlink(missing_ok=True)


def ensure_space(directory, minimum):
    if shutil.disk_usage(directory).free < minimum:
        raise OSError("Insufficient free disk space")


def snapshot(repo, project, current, directory, staging, *, keep=3, include_zip=True,
             token_file=None, minimum=0, audit=False):
    directory.mkdir(parents=True, exist_ok=True)
    staging.mkdir(parents=True, exist_ok=True)
    if directory.stat().st_dev != staging.stat().st_dev:
        raise OSError("staging and backups must use the same filesystem")
    paths = generations(directory)
    previous = None
    if paths:
        try:
            previous = read_manifest(paths[0])
        except (ValueError, KeyError, TypeError):
            pass
    branch = project["default_branch"]
    identity = dict(project, refs=current)
    unchanged = previous and all(previous.get(k) == v for k, v in identity.items())
    if unchanged and include_zip == ("zip" in previous["files"]):
        if all(valid(directory, item) for item in previous["files"].values()):
            if audit:
                with tempfile.TemporaryDirectory(dir=staging) as tmp:
                    restore(paths[0], Path(tmp) / "check", mirror=True)
            rotate(directory, keep)
            return "unchanged", 0, previous

    ensure_space(staging, minimum)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if paths and stamp <= paths[0].stem:
        raise ValueError("System clock precedes latest snapshot")
    ids = fetch_lfs(repo, project["url"], token_file)
    info = dict(identity, format=1, created=stamp, files={}, lfs_objects=ids,
                submodules=submodules(repo), zip_may_contain_lfs_pointers=bool(ids))
    with tempfile.TemporaryDirectory(dir=staging) as tmp:
        stage = Path(tmp)
        bundle = stage / (stamp + ".bundle")
        git(repo, "bundle", "create", bundle, "--all")
        git(repo, "bundle", "verify", bundle)
        listed = dict(line.split(" ", 1)[::-1] for line in
                      git(repo, "bundle", "list-heads", bundle).splitlines())
        listed.pop("HEAD", None)
        if listed != current:
            raise ValueError("Bundle reference mismatch")
        info["files"]["bundle"] = describe(bundle)
        ensure_space(stage, minimum + bundle.stat().st_size)
        with tempfile.TemporaryDirectory(dir=stage) as trial:
            clone = Path(trial) / "verify.git"
            git(None, "clone", "--mirror", bundle, clone)
            check_mirror(clone, info)

        def reuse(kind, path):
            item = previous and previous["files"].get(kind)
            if item and item["name"] == path.name and valid(directory, item):
                info["files"][kind] = item
                return True
            return False

        if ids:
            pack = stage / ("lfs-" + fingerprint(ids) + ".tar")
            if not reuse("lfs", pack):
                ensure_space(stage, minimum + sum(object_path(repo, oid).stat().st_size for oid in ids))
                with tarfile.open(pack, "w") as tar:
                    for oid in ids:
                        tar.add(object_path(repo, oid), arcname=oid)
                info["files"]["lfs"] = describe(pack)
        if include_zip:
            key = fingerprint([branch, current["refs/heads/" + branch]])
            source = stage / ("source-" + key + ".zip")
            if not reuse("zip", source):
                git(repo, "archive", "--format=zip", f"--output={source}", "HEAD")
                with zipfile.ZipFile(source) as archive:
                    if archive.testzip() is not None:
                        raise ValueError("Corrupt ZIP")
                info["files"]["zip"] = describe(source)
        ensure_space(stage, minimum)
        manifest = stage / (stamp + ".json")
        manifest.write_text(json.dumps(info, indent=2, sort_keys=True) + "\n")
        published = 0
        for file in sorted(stage.iterdir(), key=lambda p: p == manifest):
            with file.open("rb") as handle:
                os.fsync(handle.fileno())
            published += file.stat().st_size
            file.replace(directory / file.name)
    rotate(directory, keep)
    return "updated", published, info
