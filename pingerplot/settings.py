"""Persisted UI / engine / alert settings (pure standard library).

Stored as JSON under ``%APPDATA%\\PingerPlot`` on Windows (XDG/home fallback
elsewhere), so the theme, engine options, alert thresholds, and the target list
survive a restart instead of resetting every launch.

Convenience, not critical state: a missing or unreadable file yields ``{}`` and
a save failure is swallowed — the app must never fail to start (or to close)
because of settings. Writes are atomic (temp file + ``os.replace``), and the
temp file is never a link someone planted (``open_temp``).
"""
from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

APP_NAME = "PingerPlot"
FILE_NAME = "settings.json"

log = logging.getLogger("pingerplot.settings")
_links_reported: set = set()


PORTABLE_MARKER = "portable.txt"


def portable_dir() -> "Path | None":
    """The program's own folder, when it's a portable copy: a frozen build
    with ``portable.txt`` beside it keeps its settings there, so a copy on a
    USB stick carries them along. Running from source never is."""
    if not getattr(sys, "frozen", False):
        return None
    here = Path(sys.executable).resolve().parent
    return here if (here / PORTABLE_MARKER).exists() else None


def config_dir() -> Path:
    """Where PingerPlot keeps its settings: PINGERPLOT_DATA_DIR if set (the
    self-test and the demo point it at a scratch folder), a portable copy's
    own folder, or the per-user config directory."""
    override = os.environ.get("PINGERPLOT_DATA_DIR")
    if override:
        return Path(override)
    portable = portable_dir()
    if portable is not None:
        return portable
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / APP_NAME
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / APP_NAME


def config_path() -> Path:
    return config_dir() / FILE_NAME


class LinkRefused(OSError):
    """The temp file's name is taken by a link or junction."""


def open_temp(tmp: Path) -> int:
    """Open ``tmp``, the file a save is written to before it is renamed into
    place, new and empty and yours alone (0o600), and return its descriptor.

    Never through a link. Run as administrator (which full TCP/UDP
    traceroute needs), PingerPlot would otherwise write wherever a link
    planted under this name points, and the rename would then leave the
    saved file itself a link: the reason the history and the error log
    refuse links too. Any program running as you can plant one in the
    settings folder. A link or junction found here is refused and left
    where it is (LinkRefused, reported once). A plain file left by an
    interrupted save is replaced, and the file is created exclusively, so a
    link planted between the check and the open isn't followed either."""
    from .history import _is_link
    if _is_link(tmp):
        message = f"{tmp} is a link or junction, and PingerPlot won't write through one"
        if message not in _links_reported:
            _links_reported.add(message)
            log.warning("%s", message)
        raise LinkRefused(message)
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)


def _xdg_documents_dir(config_home: Path, home: Path) -> "Path | None":
    """XDG_DOCUMENTS_DIR from xdg-user-dirs' ``user-dirs.dirs``: a line
    ``XDG_DOCUMENTS_DIR="$HOME/Documents"``, the value either under $HOME or
    absolute (the only two forms the file allows)."""
    try:
        lines = (config_home / "user-dirs.dirs").read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        return None
    for line in lines:
        key, _, value = line.strip().partition("=")
        value = value.strip().strip('"')
        if key == "XDG_DOCUMENTS_DIR" and value:
            if value.startswith("$HOME"):
                return home / value[len("$HOME"):].lstrip("/")
            if value.startswith("/"):
                return Path(value)
    return None


def _windows_documents_dir() -> "Path | None":
    """Windows' Documents folder, wherever it has been moved to (another
    drive, OneDrive): CSIDL_PERSONAL, not %USERPROFILE%\\Documents."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    except (OSError, AttributeError, ValueError):
        pass
    return None


def documents_dir() -> Path:
    """The user's Documents folder."""
    found = None
    if sys.platform == "win32":
        found = _windows_documents_dir()
    elif sys.platform != "darwin":
        base = os.environ.get("XDG_CONFIG_HOME")
        found = _xdg_documents_dir(Path(base) if base else Path.home() / ".config", Path.home())
    return found or Path.home() / "Documents"


def log_dir() -> Path:
    """Where the window writes a probe log that was named without a folder:
    ``PingerPlot`` in Documents, where its owner will find it. The name used
    to be opened as typed, so it landed wherever the program was started
    from: the install folder from the Start menu, somewhere else at sign-in.
    A portable copy keeps its logs with its settings, beside the program
    (and so does a PINGERPLOT_DATA_DIR run), rather than leave files on the
    PC it was plugged into."""
    if os.environ.get("PINGERPLOT_DATA_DIR") or portable_dir() is not None:
        return config_dir() / "logs"
    return documents_dir() / APP_NAME


def load() -> dict:
    """Return the saved settings, or ``{}`` if absent/unreadable/not a dict."""
    try:
        with open(config_dir() / FILE_NAME, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data: dict) -> bool:
    """Atomically write ``data``. Returns False on failure, and never raises.

    TypeError and ValueError are caught alongside OSError because json.dump
    raises them for a value it cannot encode and for a circular reference —
    not I/O errors, but just as fatal here. The GUI calls this from its
    window-close handler, so an escaping exception means the app throws on the
    way out, after the window has already been asked to close.

    A failed write is a no-op: the temp file is removed rather than left behind
    forever, and os.replace never runs, so the previous settings survive.
    Nothing is written through a link planted as the temp file (open_temp).
    """
    tmp = None
    try:
        d = config_dir()
        # Yours alone on Linux and macOS (Windows ignores these modes; the
        # profile folder is already private): a webhook URL in here can be a
        # Slack, Teams or ntfy secret, and the default mode let every local
        # user read it.
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        tmp = d / (FILE_NAME + ".tmp")
        with os.fdopen(open_temp(tmp), "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, d / FILE_NAME)
        return True
    except LinkRefused:
        return False
    except (OSError, TypeError, ValueError):
        if tmp is not None:
            try:
                tmp.unlink()
            except OSError:
                pass
        return False
