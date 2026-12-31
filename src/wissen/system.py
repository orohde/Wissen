"""System settings: text recognition, rescan interval, worker count, and whether the MCP endpoint is on.

They live in ``system.json`` and are changed under Settings → System. The environment gives the defaults
for a fresh installation.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from fundament.system import SystemStore

LANG_RE = re.compile(r"^[A-Za-z_]+(\+[A-Za-z_]+)*$")
LIMITS = {
    "ocr_max_pages": (1, 1000),
    "rescan_minutes": (1, 1440),
    "text_workers": (1, 16),
}


@dataclass
class SystemConfig:
    ocr: bool = True                 # text recognition for scans
    ocr_lang: str = "deu+eng"        # Tesseract languages
    ocr_max_pages: int = 30          # recognise at most this many pages per document
    rescan_minutes: int = 10         # full re-read of the archive folders
    text_workers: int = 1            # documents read at the same time
    mcp: bool = False                # the MCP endpoint for AI assistants; off until an administrator turns it on


def _languages(value: str) -> str:
    value = value.strip()
    if not LANG_RE.match(value):
        raise ValueError("languages like deu+eng")
    return value


def system_store(path: Path, defaults: SystemConfig) -> SystemStore:
    return SystemStore(path, defaults, limits=LIMITS, clean={"ocr_lang": _languages},
                       extra=lambda: {"languages": tesseract_languages(), "cpus": os.cpu_count() or 1})


@functools.lru_cache(maxsize=1)
def tesseract_languages() -> list[str]:
    """Installed Tesseract language packs (empty without Tesseract)."""
    exe = shutil.which("tesseract")
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "--list-langs"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted(x.strip() for x in out.splitlines()[1:] if x.strip() and x.strip() != "osd")
