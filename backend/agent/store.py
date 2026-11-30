"""Agent-side storage: a small data dir for conversations, memory, backups,
and the model switch. JSON in / JSON out — no DB models, nothing to migrate.
The dir is runtime state (like the SQLite file): packaged zips exclude it."""
from __future__ import annotations

import json
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent          # backend/agent
DATA_DIR = BASE_DIR / "data"


def data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "backups").mkdir(exist_ok=True)
    (DATA_DIR / "conversations").mkdir(exist_ok=True)
    return DATA_DIR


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
