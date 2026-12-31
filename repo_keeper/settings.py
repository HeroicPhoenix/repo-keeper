import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml


@dataclass(frozen=True)
class Settings:
    root: Path
    timezone: str = "Asia/Shanghai"
    schedule: str = "02:00"
    workers: int = 2
    retries: int = 3
    keep: int = 3
    zip: bool = True
    zip_exclude: tuple = ()
    min_free_mb: int = 512
    audit_days: int = 30
    extra_repos: tuple = ()

    @property
    def token(self):
        return self.root / "config" / "github_token"

    @property
    def data(self):
        return self.root / "data"

    @property
    def storage(self):
        return self.root / "storage"

    @property
    def backups(self):
        return self.storage / "backups"


def load(root):
    root = root.resolve()
    path = root / "config" / "config.yaml"
    values = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    if not isinstance(values, dict) or "root" in values:
        raise ValueError("Invalid configuration")
    for key in Settings.__annotations__:
        if key != "root" and "RK_" + key.upper() in os.environ:
            raw = os.environ["RK_" + key.upper()]
            values[key] = raw if key in ("schedule", "timezone") else yaml.safe_load(raw)
    cfg = Settings(root, **values)
    ZoneInfo(cfg.timezone)
    datetime.strptime(cfg.schedule, "%H:%M")
    for key, low, high in [("workers", 1, 16), ("retries", 0, 10), ("keep", 0, 100000),
                           ("min_free_mb", 0, 10**9), ("audit_days", 1, 3650)]:
        value = getattr(cfg, key)
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"Invalid {key}")
    for names in (cfg.zip_exclude, cfg.extra_repos):
        if not isinstance(names, (tuple, list)) or not all(isinstance(n, str) for n in names):
            raise ValueError("Expected a list of repository names")
    if type(cfg.zip) is not bool:
        raise ValueError("zip must be a boolean")
    return cfg
