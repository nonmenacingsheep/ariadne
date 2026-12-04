"""Stepping aside for another program that needs the graphics card (a local
model, say). `bin/ariadne2 --aside PID` writes that program's pid here and
signals the core (SIGUSR1). She finishes what she's in the middle of, hands the
launcher the pid as the thing to wait on (the same flag a game in front uses),
and turns herself off; bin/ariadne2 starts her again when that process is gone.
"""
from __future__ import annotations

import os
from pathlib import Path


def _run() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or "/tmp")


def request_path() -> Path:
    """Where `bin/ariadne2 --aside` leaves the pid to step aside for."""
    return _run() / "ariadne2-aside"


def flag_path() -> Path:
    """The launcher's "wait on this pid, then start her again" flag (desk/game.py's)."""
    return _run() / "ariadne2-game"


def take(root: str = "/proc") -> int | None:
    """The pid asked for, if that process is running; the request is used up either way."""
    path = request_path()
    try:
        text = path.read_text().strip()
    except OSError:
        return None
    path.unlink(missing_ok=True)
    if not text.isdigit() or int(text) <= 1 or not os.path.isdir(os.path.join(root, text)):
        return None
    return int(text)


def hand_over(pid: int) -> None:
    """Tell the launcher which process to wait out."""
    flag_path().write_text(str(pid))
