"""Configuration belongs to the host running the tools, never to model inputs."""
import os
from pathlib import Path


def directory(key, default):
    path = Path(os.environ.get(key, default)).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{key} requires an absolute path")
    return path.resolve()


ROOT = directory("BILI_DOWNLOAD_DIR", "~/Downloads/bilibili-mcp-pro")
STATE = directory("BILI_STATE_DIR", "~/.local/state/bilibili-mcp-pro")
if ROOT == STATE or ROOT in STATE.parents or STATE in ROOT.parents:
    raise ValueError("Use separate, non-overlapping state and download directories")
SESSION_FILE = STATE / "session"
FFMPEG = os.getenv("BILI_FFMPEG", "ffmpeg")
FFPROBE = os.getenv("BILI_FFPROBE", "ffprobe")
