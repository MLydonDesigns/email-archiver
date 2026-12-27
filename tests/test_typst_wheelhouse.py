# SPDX-License-Identifier: AGPL-3.0-only
"""Offline wheelhouse controls; no network or package installation in tests."""
import json
from pathlib import Path
import sys

import pytest

from tools import typst_wheelhouse as wheelhouse


def _locked(tmp_path):
    for name in wheelhouse.REQUIREMENTS:
        (tmp_path / name).write_text('# Test input', encoding='utf-8')
    (tmp_path / 'synthetic-1.0-py3-none-any.whl').write_bytes(b'dummy wheel bytes')
    lock = {'version': 1, 'target': wheelhouse.target(), 'files': wheelhouse.hashes(tmp_path)}
    (tmp_path / wheelhouse.LOCK).write_text(json.dumps(lock), encoding='utf-8')
    return tmp_path


def test_locked_wheelhouse_rejects_changes(tmp_path):
    root = _locked(tmp_path)
    wheelhouse.verify(root)
    (root / 'extra.whl').write_bytes(b'extra')
    with pytest.raises(ValueError, match='hashes differ'):
        wheelhouse.verify(root)
    (root / 'extra.whl').unlink()
    (root / 'synthetic-1.0-py3-none-any.whl').write_bytes(b'changed')
    with pytest.raises(ValueError, match='hashes differ'):
        wheelhouse.verify(root)


def test_offline_install_invokes_only_locked_wheels(tmp_path, monkeypatch):
    root = _locked(tmp_path)
    calls = []
    monkeypatch.setattr(sys, 'prefix', 'test-virtual-environment')
    monkeypatch.setattr(wheelhouse.subprocess, 'run', lambda args, **kw: calls.append((args, kw)))
    wheelhouse.install(root)
    command, options = calls[0]
    assert '--no-index' in command and '--no-deps' in command and '--no-cache-dir' in command
    assert '--force-reinstall' in command and str(root / 'synthetic-1.0-py3-none-any.whl') in command
    assert '-r' not in command and options['check'] is True
    assert calls[1][0][-1] == 'check'
