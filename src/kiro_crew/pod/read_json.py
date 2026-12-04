"""The JSON documents ``kirocrew pod``'s read verbs print with ``--json``.

One document per call, so a caller that drives the CLI, such as an app that manages
pods through it, parses a fixed shape instead of reading the pod runtime's internals.
Each builder only names or reads what its verb already shows; none starts, stops or
mints anything. ``ls``, ``status``, ``prune`` and ``scenarios`` already printed JSON,
and their shapes are unchanged but for the fields :func:`identity` adds to ``status``
and to each ``ls`` row, and the ones :func:`pin` and :func:`build` add to ``status``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

#: ``pin`` states. ``absent``: the pod has no env file, so nothing pins it. ``unset``:
#: an env file that pins no checkout. ``pinned``: ``checkout`` names the pinned one.
#: ``unreadable``: an env file is there but could not be read positively, so no
#: checkout is named and a caller must not act as if the pod were unpinned.
PIN_ABSENT = "absent"
PIN_UNSET = "unset"
PIN_PINNED = "pinned"
PIN_UNREADABLE = "unreadable"

#: A pod env file holds a handful of short lines; anything larger is not one.
_PIN_MAX_BYTES = 64 * 1024


def identity(cfg: PodConfig, name: str) -> dict[str, str]:
    """Where pod *name* lives: names only, no probe.

    ``unit`` is the service manager's name for the pod (the systemd unit on Linux, the
    launchd label on macOS, the scheduled task on Windows) and ``home`` its isolated
    home, so a caller reads the pod's resources and disk use without spelling either.
    """
    if rt.IS_MACOS:
        unit = rt.launchd.pod_label(cfg, name)
    elif rt.IS_WINDOWS:
        unit = rt.win_backend.task_name(cfg, name)
    else:
        unit = rt.pod_unit(cfg, name)
    return {"unit": unit, "home": str(rt.pod_home(cfg, name))}


def url(name: str, port: int) -> dict[str, Any]:
    """``pod url --json``: the base URL with the parts it is built from."""
    return {"name": name, "port": port, "base_url": f"http://127.0.0.1:{port}"}


def logs(cfg: PodConfig, name: str, lines: int) -> dict[str, Any]:
    """``pod logs --json``: the pod's last *lines* log lines as one string.

    Read whole on every backend, as ``pod up`` reads the tail of a failed boot, rather
    than streamed as the text form streams the journal.
    """
    return {"name": name, "lines": lines, "log": rt.recent_journal(cfg, name, lines)}


def pin(cfg: PodConfig, name: str) -> dict[str, str | None]:
    """The checkout pod *name*'s env file pins: ``{"pin": <state>, "checkout": ...}``.

    Fail-closed, unlike :func:`rt.read_env_file`, which answers ``{}`` for any file it
    cannot read: the pods directory is agent-writable, so a caller that acts on a pod
    only when it is pinned to the checkout it means must never read "cannot read" as
    "not pinned". Only a missing file is :data:`PIN_ABSENT`. A file is read through the
    gateway's no-follow read inside the pods directory, which refuses a link at the
    name, a hardlinked or non-regular file and a descriptor that resolves outside the
    directory or onto a sensitive path; that refusal, any other error and a file that
    does not decode are :data:`PIN_UNREADABLE`, and the checkout is then never named.
    """
    path = cfg.env_file(name)
    try:
        os.lstat(path)
    except FileNotFoundError:
        return {"pin": PIN_ABSENT, "checkout": None}
    except OSError:
        return {"pin": PIN_UNREADABLE, "checkout": None}
    # Imported here: the hooks read gate pulls in the security stack, which the other
    # pod verbs never load.
    from kiro_crew import hooks

    try:
        raw = hooks.safe_read_file_bytes_nolink(
            str(path), within_root=str(cfg.pods_dir), max_bytes=_PIN_MAX_BYTES
        )
        values = None if raw is None else rt._decode_env_file(path, raw)
    except (OSError, ValueError, rt.PodError, hooks.FileTooLargeError):
        values = None
    if values is None:
        return {"pin": PIN_UNREADABLE, "checkout": None}
    checkout = values.get("CHECKOUT", "").strip()
    if not checkout:
        return {"pin": PIN_UNSET, "checkout": None}
    # Expanded as boot expands it, the spelling ``pod restart --json`` prints.
    return {"pin": PIN_PINNED, "checkout": str(Path(checkout).expanduser())}


def build(cfg: PodConfig, name: str, pinned: dict[str, str | None]) -> dict[str, Any] | None:
    """Whether the checkout ``pod up`` would boot for *name* is built, or ``None``.

    The checkout is the one ``rt.resolve_checkout`` picks, from the *pinned* read of
    :func:`pin` rather than its fail-open re-read: the pinned checkout while it is a
    directory, else the worktree git names. ``venv`` is the venv built from the
    checkout's current input and ``dist`` the SPA dist built from its current
    ``website/`` tree, as ``pod up`` requires them; ``venv_present`` is the venv binary
    alone, which is the whole question for a checkout provisioning does not stamp.
    ``None`` when the pin is unreadable (no checkout is guessed past it), when no
    checkout resolves, or when the probe fails.
    """
    if pinned["pin"] == PIN_UNREADABLE:
        return None
    checkout: Path | None = None
    if pinned["checkout"]:
        candidate = Path(pinned["checkout"])
        if candidate.is_dir():
            checkout = candidate
    try:
        if checkout is None:
            checkout = rt.resolve_checkout(cfg, name, cwd=Path.cwd(), use_pin=False)
        return {
            "checkout": str(checkout),
            "venv": prov.has_venv(checkout),
            "venv_present": prov.has_venv(checkout, require_stamp=False),
            "dist": prov.has_dist(checkout),
        }
    except (OSError, rt.PodError):
        return None
