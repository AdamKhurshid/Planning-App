"""Agent-side storage: a small data dir for conversations, memory, backups,
and the model switch. JSON in / JSON out — no DB models, nothing to migrate.
The dir is runtime state (like the SQLite file): packaged zips exclude it."""
from __future__ import annotations

import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent          # backend/agent
DATA_DIR = BASE_DIR / "data"


def data_dir() -> Path:
    """Live agent data dir.

    `TEMPO_AGENT_DATA_DIR` (env var or .env) overrides the location and is
    consulted on every call — tests point it at a temp dir so a test run can
    never clobber real agent state (conversations, memory, backups)."""
    override = os.environ.get("TEMPO_AGENT_DATA_DIR", "").strip()
    path = Path(override).expanduser() if override else DATA_DIR
    path.mkdir(parents=True, exist_ok=True)
    (path / "backups").mkdir(exist_ok=True)
    (path / "conversations").mkdir(exist_ok=True)
    return path


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return default


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1))
    tmp.replace(path)
