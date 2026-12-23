# SPDX-License-Identifier: AGPL-3.0-only
"""Shared byte, text and progress primitives."""
from __future__ import annotations

from datetime import datetime
from datetime import timezone
from pathlib import Path
from collections.abc import Iterable
from typing import TypeVar

from tqdm.auto import tqdm
import hashlib
import re

from . import config

_Item = TypeVar("_Item")


def progress(items: Iterable[_Item], *, desc: str, unit: str, total: int | None = None) -> tqdm:
    """Display per-stage progress; advance after each item has finished."""
    return tqdm(items, desc=desc, unit=unit, total=total,
                disable=not config.SHOW_PROGRESS, dynamic_ncols=True, leave=True)


def safe_name(name: str, default: str = 'attachment') -> str:
    """Reduce an attachment name to a bounded, Windows-safe filename component."""
    # Never use an email-provided filename as a filesystem path.
    name = re.split(r'[/\\]', name)[-1]
    name = re.sub(r'[^\w. -]', '_', name).strip(' .')[:120]
    if not name or name.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)), *(f'LPT{i}' for i in range(1, 10))}:
        return default
    return name


def sha(data: bytes) -> str:
    """Hash the exact bytes supplied so each digest describes a specific representation."""
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    """Hash an existing file in bounded chunks (compatible with Python 3.10)."""
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def utc_now() -> str:
    """Use a single UTC build timestamp across records, logs and the master filename."""
    return datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def canonical(text: str) -> str:
    """Normalize line endings for the plain-text renderer without editing source files."""
    return text.replace('\r\n', '\n').replace('\r', '\n').rstrip('\n')


def message_ids(value: str | None) -> list[str]:
    """Extract angle-bracket message IDs in their original header order."""
    return re.findall(r'<[^<>\s]+>', str(value or ''))


def csv_safe_cell(value: object) -> object:
    """Neutralize formula-like cells and leading spreadsheet control characters."""
    if isinstance(value, str) and (value.lstrip().startswith(('=', '+', '-', '@'))
                                   or value.startswith(('\t', '\r', '\n'))):
        return "'" + value
    return value
