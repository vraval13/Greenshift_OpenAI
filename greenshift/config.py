"""Configuration: `.env` + `.greenshift.yml` into typed objects.

Secrets are only ever read from the environment, never from the YAML, so the
job config is safe to commit.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

import yaml

from .models import Job, Urgency

DEFAULT_CONFIG_PATH = Path(".greenshift.yml")


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader (avoids a dependency).  Existing env vars win."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        os.environ.setdefault(key, value)


def parse_deadline(raw: Optional[object], now: Optional[datetime] = None) -> Optional[datetime]:
    """Accept ISO8601 or friendly relative forms like "tomorrow 08:00"."""
    if raw in (None, ""):
        return None
    now = now or datetime.now(timezone.utc)
    if isinstance(raw, datetime):
        return raw if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    text = str(raw).strip()

    m = re.match(r"^(today|tomorrow)\s+(\d{1,2}):(\d{2})$", text, re.IGNORECASE)
    if m:
        word, hh, mm = m.group(1).lower(), int(m.group(2)), int(m.group(3))
        base = now + timedelta(days=1 if word == "tomorrow" else 0)
        return base.replace(hour=hh, minute=mm, second=0, microsecond=0)

    m = re.match(r"^\+?(\d+)\s*h(?:ours?)?$", text, re.IGNORECASE)
    if m:
        return now + timedelta(hours=int(m.group(1)))

    m = re.match(r"^\+?(\d+)\s*m(?:in(?:utes?)?)?$", text, re.IGNORECASE)
    if m:
        return now + timedelta(minutes=int(m.group(1)))

    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


@dataclass
class Config:
    source: str = "uk"
    region: Optional[str] = None
    min_saving_pct: float = 15.0
    pue: float = 1.2
    jobs: List[Job] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    path: Optional[Path] = None

    def job(self, name: str) -> Job:
        for j in self.jobs:
            if j.name == name:
                return j
        raise KeyError(f"No job named {name!r} in {self.path or 'config'}. "
                       f"Known jobs: {', '.join(j.name for j in self.jobs) or '(none)'}")

    @property
    def job_names(self) -> List[str]:
        return [j.name for j in self.jobs]

    @property
    def demo_mode(self) -> bool:
        return os.environ.get("GREENSHIFT_DEMO_MODE", "") not in ("", "0", "false", "False")


def job_from_dict(data: Dict, defaults: Optional[Dict] = None,
                  now: Optional[datetime] = None) -> Job:
    defaults = defaults or {}
    urgency = Urgency(str(data.get("urgency", "flexible")).lower())
    return Job(
        name=str(data["name"]),
        urgency=urgency,
        duration_minutes=int(data.get("duration_minutes", 30)),
        avg_power_watts=float(data.get("avg_power_watts", defaults.get("avg_power_watts", 25.0))),
        deadline=parse_deadline(data.get("deadline"), now=now),
        max_delay_hours=int(data.get("max_delay_hours", 24)),
        pausable=bool(data.get("pausable", False)),
        target=dict(data.get("target") or {}),
        region=(str(data["region"]) if data.get("region") not in (None, "") else None),
    )


def load_config(path: Optional[Path] = None, now: Optional[datetime] = None) -> Config:
    load_dotenv()
    path = Path(path or os.environ.get("GREENSHIFT_CONFIG", DEFAULT_CONFIG_PATH))
    data: dict = {}
    if path.exists():
        data = yaml.safe_load(path.read_text()) or {}

    region = data.get("region")
    cfg = Config(
        # CARBON_SOURCE in the environment overrides the file, so a demo can be
        # forced offline with one env var.
        source=os.environ.get("CARBON_SOURCE") or str(data.get("source", "uk")),
        region=str(region) if region not in (None, "") else None,
        min_saving_pct=float(data.get("min_saving_pct", 15.0)),
        pue=float(data.get("pue", 1.2)),
        raw=data,
        path=path,
    )
    cfg.jobs = [job_from_dict(j, now=now) for j in (data.get("jobs") or [])]
    return cfg
