"""Execute one serialized discovery and backup run, with bounded parallelism."""
import fcntl
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from threading import Lock

from .archive import ensure_space, snapshot
from .git import GitError, git, update
from .github import discover
from .schedule import atomic_json, bounds, get_schedule, moment


@contextmanager
def locked(cfg):
    cfg.data.mkdir(parents=True, exist_ok=True)
    with (cfg.data / "run.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def slot(cfg, now):
    return bounds(get_schedule(cfg), now)[0]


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


def backup(cfg, item, audit, log=lambda *args: None):
    started = time.monotonic()
    result = dict(id=item["id"], name=item["full_name"], published_bytes=0)
    name = item["full_name"]
    repo = mirror(cfg, item)
    minimum = cfg.min_free_mb * 1024**2
    try:
        cfg.storage.mkdir(parents=True, exist_ok=True)
        ensure_space(cfg.data, minimum)
        ensure_space(cfg.storage, minimum)
        for attempt in range(cfg.retries + 1):
            try:
                log("info", "fetch", name)
                current = update(repo, item["url"], item["default_branch"], cfg.token)
                if not current:
                    result.update(status="empty")
                    break
                directory = directory_for(cfg, item)
                log("info", "archive", name)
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
                log("warning", "retry", name, f"Git error, retry {attempt + 1}")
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


def process(cfg, db, now, log):
    log("info", "discover")
    projects = discover(cfg)  # Complete pagination before updating the inventory.
    known = {i: (n, a) for i, n, a in db.execute("SELECT id, name, audit FROM projects")}
    active = {p["id"] for p in projects}
    missing = [name for i, (name, _) in known.items() if i not in active]
    log("info", "discovered", detail=str(len(projects)))
    tasks = {}
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        for item in projects:
            last = known.get(item["id"], ("", 0))[1]
            audit = now - last >= cfg.audit_days * 86400
            tasks[pool.submit(backup, cfg, item, audit, log)] = audit, last
        results = []
        for future in as_completed(tasks):
            audit, last = tasks[future]
            result = future.result()
            results.append(result)
            if result["status"] == "updated" or (audit and result["status"] == "unchanged"):
                last = now
            db.execute("INSERT OR REPLACE INTO projects VALUES(?, ?, ?)",
                       (result["id"], result["name"], last))
            db.commit()
            log("error" if result["status"] == "failed" else "info", result["status"],
                result["name"], result.get("error", ""))
    check_dependencies(cfg, results)
    for name in missing:
        log("warning", "missing", name)
    for item in results:
        for warning in item.get("warnings", []):
            log("warning", "dependency", item["name"], warning)
    results.sort(key=lambda item: item["name"].casefold())
    return dict(discovered=len(projects), missing=missing, projects=results,
                published_bytes=sum(r["published_bytes"] for r in results),
                ok=not missing and not any(r["status"] == "failed" for r in results))


def last_start(cfg):
    path = cfg.data / "state.sqlite3"
    if path.exists():
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone():
                return db.execute("SELECT MAX(start) FROM runs").fetchone()[0]
    return None


def run(cfg, scheduled=False):
    with locked(cfg), closing(sqlite3.connect(cfg.data / "state.sqlite3")) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS projects(id INTEGER PRIMARY KEY, name TEXT, audit REAL);
            CREATE TABLE IF NOT EXISTS runs(start REAL PRIMARY KEY, ok INTEGER);
        """)
        start = datetime.now(timezone.utc)
        if scheduled:
            schedule = get_schedule(cfg)
            due = bounds(schedule, start)[0]
            last = db.execute("SELECT MAX(start) FROM runs").fetchone()[0]
            if due <= (schedule["effective_at"] or 0) or (last is not None and last >= due):
                return True
        trigger = "scheduled" if scheduled else "manual"
        run_id = start.strftime("%Y%m%dT%H%M%S%fZ")
        live = cfg.data / "active.json"
        events = []
        completed = 0
        guard = Lock()

        def log(level, action, repo=None, detail=""):
            nonlocal completed
            event = dict(at=datetime.now(timezone.utc).isoformat(), level=level, action=action,
                         repo=repo, detail=detail)
            with guard:
                events.append(event)
                if action in ("updated", "unchanged", "empty", "failed"):
                    completed += 1
                # Keep the live status bounded. The finished report keeps all events.
                atomic_json(live, dict(id=run_id, start=start.isoformat(), trigger=trigger,
                                       events=events[-100:],
                                       completed=completed))
                print(action, repo or "", detail, flush=True)

        try:
            log("info", "start")
            try:
                report = process(cfg, db, start.timestamp(), log)
            except Exception as exc:
                report = dict(ok=False, error=str(exc))
                log("error", "error", detail=report["error"])
            log("info" if report["ok"] else "error", "finish")
            report.update(start=start.isoformat(), end=datetime.now(timezone.utc).isoformat(),
                          trigger=trigger, events=events)
            file = cfg.data / "reports" / (run_id + ".json")
            atomic_json(file, report)
            db.execute("INSERT INTO runs VALUES(?, ?)", (start.timestamp(), report["ok"]))
            db.commit()
            print(json.dumps({k: v for k, v in report.items() if k not in ("projects", "events")}),
                  file, flush=True)
            return report["ok"]
        finally:
            live.unlink(missing_ok=True)


def active_run(cfg):
    try:
        with locked(cfg):
            return None
    except BlockingIOError:
        path = cfg.data / "active.json"
        try:
            return json.loads(path.read_text())
        except FileNotFoundError:
            return {"events": [], "completed": 0}


def schedule_status(cfg, now):
    schedule = get_schedule(cfg)
    due, upcoming = bounds(schedule, now)
    last = last_start(cfg)
    waiting = due > (schedule["effective_at"] or 0) and (last is None or last < due)
    return dict(**schedule, next_run=moment(upcoming), due=waiting)


def serve(cfg):
    print("Backup scheduler started", flush=True)
    while True:
        try:
            run(cfg, scheduled=True)
        except BlockingIOError:
            pass
        time.sleep(30)
