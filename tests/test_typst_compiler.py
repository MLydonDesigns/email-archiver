# SPDX-License-Identifier: AGPL-3.0-only
"""Compiler process boundary rejects failed or malformed responses."""
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from types import SimpleNamespace
import pytest
from archiver.typst_rendering import TypstCompiler, TypstCompilationError
from archiver.typst_rendering import compiler
from archiver.workflow import build_archive
from .helpers import message


@pytest.mark.parametrize('installed', [None, '0.0.0'])
def test_unusable_typst_fails_before_archive_staging(tmp_path, monkeypatch, installed):
    message(tmp_path / 'one.eml')

    def binding_version(name):
        if installed is None:
            raise PackageNotFoundError(name)
        return installed

    monkeypatch.setattr(compiler, 'version', binding_version)
    with pytest.raises(TypstCompilationError) as exc:
        build_archive(tmp_path)
    assert sys.executable in str(exc.value)
    assert '-m pip install' in str(exc.value)
    assert not (tmp_path / 'outputs').exists()
    assert not list(tmp_path.glob('.archive-stage-*'))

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
