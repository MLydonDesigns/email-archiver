# SPDX-License-Identifier: AGPL-3.0-only
"""Test the verified-archive renderer boundary and its failure behavior."""
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
import subprocess
import json

import pymupdf
import pytest

from archiver import config
from archiver.storage import verify_archive
from archiver.typst_rendering import TypstCompiler, TypstCompilationError, CandidateRejected, render_verified_archive
from archiver.typst_rendering.pipeline import _prepare
from archiver.typst_rendering.lineage import digest
from .helpers import build, chain, manifest
from .typst_fixtures import generate


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    source = tmp_path / 'collection'
    source.mkdir()
    chain(source)
    return build(source, create_master_pdf=False)


def test_verified_source_projection_and_hidden_omission_notices(archive, tmp_path):
    output = tmp_path / 'projection'
    output.mkdir()
    original = (archive / 'manifest.json').read_bytes()
    collection = _prepare(archive, output, manifest(archive), digest(original))
    assert len(collection.documents) == 4
    assert collection.plan['applied_omissions'] == 1
    assert all(row['pass'] for row in collection.cuts['records'])
    for entry in collection.documents:
        assert entry['document']['show_omission_notices'] is False
        assert entry['document']['show_review_notes'] is False
    assert (archive / 'manifest.json').read_bytes() == original
    assert verify_archive(archive)


@dataclass
class UntaggedCompiler:
    """A negative control for the actual PDF gate, not a mock of the auditor."""
    def environment(self):
        return {'test': 'untagged negative control'}

    def smoke_test(self):
        pass

    def compile(self, folder, source, output):
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=612, height=792)
            page.insert_text((72, 100), 'Deliberately incomplete untagged document.')
            pdf.save(folder / output)
        return []


def test_failed_candidate_never_replaces_verified_archive(archive, tmp_path):
    original = (archive / 'manifest.json').read_bytes()
    output = tmp_path / 'rejected'
    with pytest.raises(CandidateRejected):
        render_verified_archive(archive, output, compiler=UntaggedCompiler())
    report = json.loads((output / 'report-private.json').read_text(encoding='utf-8'))
    assert report['status'] == 'rejected; not published'
    assert report['failed_stage'].startswith('individual:')
    assert (archive / 'manifest.json').read_bytes() == original
    assert verify_archive(archive)


def test_destination_must_be_new_and_outside_archive(archive, tmp_path):
    with pytest.raises(ValueError, match='separate'):
        render_verified_archive(archive, archive / 'new', compiler=UntaggedCompiler())
    existing = tmp_path / 'existing'
    existing.mkdir()
    with pytest.raises(FileExistsError):
        render_verified_archive(archive, existing, compiler=UntaggedCompiler())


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


@pytest.mark.skipif(find_spec('typst') is None, reason='native Typst unavailable')
def test_native_full_synthetic_candidate(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'legacy')
    monkeypatch.setattr(config, 'HISTORICAL_TIMEZONE', None)
    monkeypatch.setattr(config, 'SEQUENCE_WIDTH', 3)
    source = generate(tmp_path / 'collection')
    archive = build(source, create_master_pdf=False)
    original = (archive / 'manifest.json').read_bytes()
    result = render_verified_archive(archive, tmp_path / 'native')
    assert result.documents == 37  # 18 reading and 19 complete/embedded records; no signature variants
    assert result.verified_omission_applications == 2
    assert result.master_pages >= 19
    assert (archive / 'manifest.json').read_bytes() == original
    assert verify_archive(archive)
