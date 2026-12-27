# SPDX-License-Identifier: AGPL-3.0-only
"""Compiler process boundary rejects failed or malformed responses."""
import subprocess
from types import SimpleNamespace
import pytest
from archiver.typst_rendering import TypstCompiler, TypstCompilationError

def test_worker_protocol_error_and_timeout(tmp_path, monkeypatch):
    (tmp_path / 'document.typ').write_text('Hello', encoding='utf-8')
    def invalid(*args, **kwargs):
        return SimpleNamespace(returncode=0, stdout='', stderr='')
    monkeypatch.setattr(subprocess, 'run', invalid)
    with pytest.raises(TypstCompilationError, match='Invalid compiler warning response'):
        TypstCompiler().compile(tmp_path, 'document.typ', 'test.pdf')
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired('worker', 1)
    monkeypatch.setattr(subprocess, 'run', timeout)
    with pytest.raises(TypstCompilationError, match='could not finish'):
        TypstCompiler().compile(tmp_path, 'document.typ', 'test.pdf')
