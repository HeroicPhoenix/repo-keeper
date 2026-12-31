"""Execute one serialized discovery and backup run, with bounded parallelism."""
import fcntl
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .archive import ensure_space, snapshot
from .git import GitError, git, update
from .github import discover


@contextmanager
def locked(cfg):
    cfg.data.mkdir(parents=True, exist_ok=True)
    with (cfg.data / "run.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def slot(cfg, now):
    local = now.astimezone(ZoneInfo(cfg.timezone))
    hour, minute = map(int, cfg.schedule.split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return (due if local >= due else due - timedelta(days=1)).timestamp()


def directory_for(cfg, item):
    base = cfg.storage / "backups" / "github"
    suffix = "--" + str(item["id"])
    found = list(base.glob("*/*" + suffix))
    if len(found) > 1:
        raise ValueError("Duplicate project ID in backup directories")
    owner, name = item["full_name"].split("/")
    folder = found[0] if found else base / owner / (name + suffix)
    if folder.is_symlink() or folder.parent.is_symlink():
        raise ValueError("Unexpected symlink in backup path")
    return folder


def mirror(cfg, item):
    return cfg.data / "mirrors" / f"{item['id']}.git"


def backup(cfg, item, audit):
    started = time.monotonic()
    result = dict(id=item["id"], name=item["full_name"], published_bytes=0)
    repo = mirror(cfg, item)
    minimum = cfg.min_free_mb * 1024**2
    try:
        cfg.storage.mkdir(parents=True, exist_ok=True)
        ensure_space(cfg.data, minimum)
        ensure_space(cfg.storage, minimum)
        for attempt in range(cfg.retries + 1):
            try:
                current = update(repo, item["url"], item["default_branch"], cfg.token)
                if not current:
                    result.update(status="empty")
                    break
                directory = directory_for(cfg, item)
                status, size, info = snapshot(
                    repo, item, current, directory, cfg.storage / "staging",
                    include_zip=cfg.zip and item["full_name"] not in cfg.zip_exclude,
                    token_file=cfg.token, minimum=minimum, keep=cfg.keep, audit=audit)
                result.update(status=status, published_bytes=size, version=info["created"],
                              submodules=info["submodules"], lfs_objects=len(info["lfs_objects"]),
                              archive_bytes=sum(f["size"] for f in info["files"].values()),
                              mirror_bytes=sum(p.stat().st_size for p in repo.rglob("*") if p.is_file()))
                break
            except GitError:
                if attempt == cfg.retries:
                    raise
                time.sleep(2 ** attempt)
    except Exception as exc:
        result.update(status="failed", error=str(exc))
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def check_dependencies(cfg, results):
    available = {r["name"].lower(): r for r in results if r["status"] in ("updated", "unchanged")}
    for result in results:
        for module in result.get("submodules", []):
            target = available.get((module["repository"] or "").lower())
            covered = False
            if target:
                try:
                    repo = mirror(cfg, target)
                    covered = bool(git(repo, "for-each-ref", "--count=1", "--contains", module["commit"]))
                except GitError:
                    pass
            if not covered:
                result.setdefault("warnings", []).append("Unverified submodule: " + module["path"])


def process(cfg, db, now):
    projects = discover(cfg)  # Complete pagination before updating the inventory.
    known = {i: (n, a) for i, n, a in db.execute("SELECT id, name, audit FROM projects")}
    active = {p["id"] for p in projects}
    missing = [name for i, (name, _) in known.items() if i not in active]
    tasks = []
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        for item in projects:
            last = known.get(item["id"], ("", 0))[1]
            audit = now - last >= cfg.audit_days * 86400
            tasks.append((pool.submit(backup, cfg, item, audit), audit, last))
        results = []
        for future, audit, last in tasks:
            result = future.result()
            results.append(result)
            if result["status"] == "updated" or (audit and result["status"] == "unchanged"):
                last = now
            db.execute("INSERT OR REPLACE INTO projects VALUES(?, ?, ?)",
                       (result["id"], result["name"], last))
            db.commit()
            print(result["status"], result["name"], result.get("error", ""), flush=True)
    check_dependencies(cfg, results)
    return dict(discovered=len(projects), missing=missing, projects=results,
                published_bytes=sum(r["published_bytes"] for r in results),
                ok=not missing and not any(r["status"] == "failed" for r in results))


def run(cfg, scheduled=False):
    with locked(cfg), closing(sqlite3.connect(cfg.data / "state.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT, audit REAL);
            CREATE TABLE IF NOT EXISTS runs(start REAL PRIMARY KEY, ok INTEGER);
        """)
        start = datetime.now(timezone.utc)
        if scheduled:
            last = db.execute("SELECT MAX(start) FROM runs").fetchone()[0]
            if last and last >= slot(cfg, start):
                return True
        try:
            report = process(cfg, db, start.timestamp())
        except Exception as exc:
            report = dict(ok=False, error=str(exc))
        report["start"] = start.isoformat()
        report["end"] = datetime.now(timezone.utc).isoformat()
        reports = cfg.data / "reports"
        reports.mkdir(exist_ok=True)
        file = reports / start.strftime("%Y%m%dT%H%M%S%fZ.json")
        file.write_text(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
        db.execute("INSERT INTO runs VALUES(?, ?)", (start.timestamp(), report["ok"]))
        db.commit()
        print(json.dumps({k: v for k, v in report.items() if k != "projects"}), file, flush=True)
        for item in report.get("projects", []):
            for warning in item.get("warnings", []):
                print(item["name"], warning, flush=True)
        return report["ok"]


def serve(cfg):
    print(f"Scheduling daily at {cfg.schedule} {cfg.timezone}", flush=True)
    while True:
        try:
            run(cfg, scheduled=True)
        except BlockingIOError:
            pass
        time.sleep(30)
