"""The DSSA release version: the VERSION file at the repository root."""

from pathlib import Path

_FILE = Path(__file__).resolve().parents[2] / "VERSION"


def read_version(path=_FILE):
    try:
        text = path.read_text().strip()
    except OSError:
        return "unknown"
    return text or "unknown"


VERSION = read_version()
