"""Best-effort local JSONL event logging."""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if __package__:
    from . import figpaths
else:
    import figpaths

_SECRET_FIELD = re.compile(
    r"(?:authorization|api.?key|secret|credential|key.?file|(?:^|[_-])key(?:$|[_-]))",
    re.I,
)
_SECRET_TEXT = re.compile(
    r"(?i)\bBearer\s+[^\s,;]+|\bsk-[A-Za-z0-9_-]{16,}\b|"
    r"\b(?:api[_-]?key|authorization)\s*[:=]\s*[^\s,;]+"
)


def _safe(value, name=""):
    if _SECRET_FIELD.search(name):
        return "[REDACTED]"
    if isinstance(value, str):
        return _SECRET_TEXT.sub("[REDACTED]", value)
    if isinstance(value, dict):
        return {str(key): _safe(item, str(key)) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def cleanup():
    try:
        directory = figpaths.logs_dir()
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=14)
        for path in directory.glob("events-????????.jsonl"):
            try:
                # Log names use fixed ASCII dates. Avoid loading the locale
                # parser at every startup while still rejecting invalid dates.
                stamp = path.stem.removeprefix("events-")
                if not re.fullmatch(r"[0-9]{8}", stamp):
                    continue
                old_day = datetime(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:])).date()
                if old_day < cutoff:
                    path.unlink()
            except (OSError, ValueError):
                continue
    except Exception as exc:  # logging cleanup must never affect startup
        try:
            sys.stderr.write("[applog] cleanup failed: %s\n" % type(exc).__name__)
        except Exception:
            pass


def log(event, **fields):
    try:
        proc = fields.pop("proc", os.environ.get("FIGURE_LOG_PROC", "server"))
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "pid": os.getpid(),
            "proc": proc if proc in {"host", "server", "viewer", "native", "client"} else "server",
            "event": str(event)[:64],
        }
        entry.update({str(key): _safe(value, str(key)) for key, value in fields.items()})
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        directory = figpaths.logs_dir()
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / ("events-%s.jsonl" %
                            datetime.now(timezone.utc).strftime("%Y%m%d"))
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(line + "\n")
    except Exception as exc:  # event logging must never affect callers
        try:
            sys.stderr.write("[applog] write failed: %s\n" % type(exc).__name__)
        except Exception:
            pass
