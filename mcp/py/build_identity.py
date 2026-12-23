"""Identify the running core, independent of the archive name and user data."""
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PROTOCOL = 1
try:
    VERSION = json.loads((ROOT / "package.json").read_bytes())["version"]
except (OSError, ValueError, KeyError, TypeError):
    VERSION = "1.0"


def fingerprint(root=ROOT):
    """Hash the literal descriptor then the ordered raw SHA-256 digests.

    This is a compatibility hint, not a substitute for the archive checksum.
    An incomplete installation must never match another incomplete one.
    """
    try:
        raw = (root / "mcp/build-files.json").read_bytes()
        spec = json.loads(raw)
        files = spec["files"]
        if (type(spec["build_protocol"]) is not int or spec["build_protocol"] != PROTOCOL
                or not isinstance(files, list) or not files):
            return None
        digest = hashlib.sha256(raw)
        for name in files:
            if not isinstance(name, str) or "\\" in name or ":" in name or any(
                    part in ("", ".", "..") for part in name.split("/")):
                return None
            digest.update(hashlib.sha256((root / name).read_bytes()).digest())
        return digest.hexdigest()[:20]
    except (OSError, ValueError, TypeError, KeyError):
        return None


# Freeze once at process start, even when files are later upgraded in place.
BUILD = {"build_id": fingerprint(), "build_protocol": PROTOCOL}


def matches(peer):
    return bool(BUILD["build_id"] and isinstance(peer, dict)
                and type(peer.get("build_protocol")) is int
                and peer.get("build_protocol") == PROTOCOL
                and peer.get("build_id") == BUILD["build_id"])
