# SPDX-License-Identifier: AGPL-3.0-only
"""Bind immutable archive data to the rendering projection and decision audit."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath

SOURCES_FOLDER = "Typst Sources"
EXPANDED_CONTRACT_VERSION = 1
CONTRACT_VERSION = 2  # Compact multi-document publication; compatibility only.
MASTER_CONTRACT_VERSION = 3
ATTACHMENTS_FOLDER = "01 - Attachments"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def json_digest(value: object) -> str:
    return digest(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(',', ':')).encode('utf-8'))


def read_json(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object')
    return value


def archive_path(root: Path, value: str) -> Path:
    """Resolve an archive-relative file without permitting external paths."""
    relative = PurePosixPath(value)
    if (not relative.parts or relative.is_absolute()
            or any(p in ('.', '..') or ':' in p or '\\' in p for p in relative.parts)):
        raise ValueError('Unsafe relative archive path')
    path = root.joinpath(*relative.parts)
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError('Archive path escapes its root')
    return path


def retained_body_fingerprints(root: Path, row: dict) -> dict:
    fingerprints = {}
    for kind in ('plain', 'html'):
        path = row.get('retained_' + kind + '_path')
        if kind == 'plain' and not path:
            raise ValueError('Reading body missing; build in both or individual mode')
        raw = archive_path(root, path).read_bytes() if path else None
        fingerprints[kind] = None if raw is None else {'sha256': digest(raw), 'bytes': len(raw)}
    return fingerprints
