# SPDX-License-Identifier: AGPL-3.0-only
"""Publication mechanics, fail-closed migration, and native contract regression."""
from importlib.util import find_spec
from pathlib import Path
import json
import shutil

import pymupdf
import pytest

from archiver import config
from archiver.common import sha_file
from archiver.storage import file_manifest, verify_archive, write_json
from archiver.typst_rendering import RenderingRejected
from archiver.typst_rendering import pipeline, publication
from archiver.typst_rendering.compiler import QUALIFIED_BINDING
from archiver.typst_rendering.fonts import copy_locked_fonts, inventory, load_font_lock
from archiver.typst_rendering.lineage import json_digest
from archiver.workflow import build_archive
from .helpers import build, chain, manifest, message
from .mechanical import MechanicalCompiler, _simulated_master, _simulated_master_audit

pytestmark = pytest.mark.usefixtures("mechanical_rendering")
from .typst_fixtures import generate


@pytest.fixture
def fonts(tmp_path, monkeypatch):
    """Dummy bytes exercise inventory logic only; no claim of font validity."""
    directory = tmp_path / 'reviewed-fonts'
    directory.mkdir()
    (directory / 'font.ttf').write_bytes(b'synthetic font inventory control')
    write_json(directory / 'font-lock.json', {'version': 1, 'files': inventory(directory)})
    monkeypatch.setattr(config, 'TYPST_FONT_DIR', str(directory))
    return directory


def test_font_lock_detects_mutation_and_extra_font(fonts):
    first = load_font_lock(fonts)
    assert first.fingerprint == json_digest(first.files)
    (fonts / 'extra.otf').write_bytes(b'extra')
    with pytest.raises(ValueError, match='does not match'):
        load_font_lock(fonts)
    (fonts / 'extra.otf').unlink()
    (fonts / 'font.ttf').write_bytes(b'changed')
    with pytest.raises(ValueError, match='does not match'):
        load_font_lock(fonts)


def test_font_snapshot_has_same_bytes_and_rejects_changed_source(fonts, tmp_path):
    lock = load_font_lock(fonts)
    copy = copy_locked_fonts(lock, tmp_path / 'snapshot')
    assert copy.fingerprint == lock.fingerprint
    (fonts / 'font.ttf').write_bytes(b'new bytes')
    assert load_font_lock(copy.directory).fingerprint == lock.fingerprint
    with pytest.raises(ValueError, match='changed while copying'):
        copy_locked_fonts(lock, tmp_path / 'rejected')


def test_missing_font_lock_fails_before_staging(tmp_path, monkeypatch):
    chain(tmp_path)
    monkeypatch.setattr(config, 'TYPST_FONT_DIR', str(tmp_path / 'missing-fonts'))
    with pytest.raises(ValueError, match='regular local directory'):
        build_archive(tmp_path)
    assert not (tmp_path / 'outputs').exists()
    assert not list(tmp_path.glob('.archive-stage-*'))

def test_render_failure_preserves_predecessor(tmp_path, monkeypatch):
    chain(tmp_path)
    archive = build(tmp_path)
    original = (archive / 'manifest.json').read_bytes()
    monkeypatch.setattr(config, 'MASTER_SUBJECT_OVERRIDE', 'New title')
    with pytest.raises(ValueError, match='Output-affecting settings require authorization'):
        build_archive(tmp_path)
    def fail(*args, **kwargs):
        raise RenderingRejected('synthetic native failure')
    monkeypatch.setattr(pipeline, '_compile_master', fail)
    with pytest.raises(RenderingRejected):
        build_archive(tmp_path, authorize_config_rebuild=True)
    assert (archive / 'manifest.json').read_bytes() == original
    assert verify_archive(archive)
    assert not list(tmp_path.glob('outputs-*'))
    stage = next(tmp_path.glob('.archive-stage-*'))
    assert manifest(stage)['status'] == 'incomplete'
    assert (stage / '.work/render/failure.json').is_file()

def test_master_projection_reconstructs_without_intermediates(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SEQUENCE_WIDTH', 3)
    root = build(generate(tmp_path / 'emails'))
    assert not (root / '.work').exists()
    assert verify_archive(root)
    assert manifest(root)['renderer_artifacts']['omission_applications_verified'] == 2

def test_transaction_and_certificate_binding(tmp_path, monkeypatch):
    chain(tmp_path)
    root = build(tmp_path)
    data = manifest(root)
    assert data['renderer_artifacts']['contract_version'] == 4
    assert data['renderer_artifacts']['omission_applications_verified'] == 1
    assert verify_archive(root)
    assert data['master_pdf_path'] == '2025-01-02_ExampleTopic_FullCorrespondence.pdf'
    fingerprint = data['renderer_artifacts']['projection_sha256']
    data['renderer_artifacts']['projection_sha256'] = '0' * 64
    write_json(root / 'manifest.json', data)
    with pytest.raises(RuntimeError, match='Native source projection fingerprint disagrees'):
        verify_archive(root)
    data['renderer_artifacts']['projection_sha256'] = fingerprint
    write_json(root / 'manifest.json', data)
    before = (root / 'manifest.json').read_bytes()
    assert build(tmp_path) == root
    assert (root / 'manifest.json').read_bytes() == before
    message(tmp_path / 'three.eml', day=3, identifier='third')
    assert build(tmp_path) == root
    assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == before
    assert verify_archive(root) and verify_archive(tmp_path / 'outputs-0001')
    data = manifest(root)
    data['renderer_artifacts']['omission_certificate_sha256'] = '0' * 64
    write_json(root / 'manifest.json', data)
    with pytest.raises(RuntimeError, match='Master omission application verification disagrees'):
        verify_archive(root)

@pytest.mark.native
@pytest.mark.skipif(find_spec('typst') is None, reason='native Typst binding required')
def test_native_incremental_update(tmp_path):
    chain(tmp_path)
    root = build_archive(tmp_path)
    first = manifest(root)
    assert first['renderer_artifacts']['omission_applications_verified'] == 1
    assert verify_archive(root)
    before = sha_file(root / 'manifest.json')
    assert build_archive(tmp_path) == root
    assert sha_file(root / 'manifest.json') == before
    message(tmp_path / 'three.eml', day=3, identifier='third')
    root = build_archive(tmp_path)
    second = manifest(root)
    original = {r['sha256']: r['sequence'] for r in first['messages']}
    assert len(second['messages']) == 3
    assert all(original[r['sha256']] == r['sequence'] for r in second['messages'] if r['sha256'] in original)
    assert verify_archive(root) and verify_archive(tmp_path / 'outputs-0001')

@pytest.mark.native
@pytest.mark.skipif(find_spec('typst') is None,
                    reason='native Typst binding required')
def test_native_full_synthetic_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SEQUENCE_WIDTH', 3)
    source = generate(tmp_path / 'emails')
    archive = build_archive(source)
    data = manifest(archive)
    assert data['layout_version'] == 3
    assert len(list(archive.rglob('*.pdf'))) == 1
    assert len(data['messages']) == 18
    assert data['renderer_artifacts']['omission_applications_verified'] == 2
    assert verify_archive(archive)


def test_provenance_continuation_diagnostic_distinguishes_body_pages():
    from archiver.typst_rendering.pdf_audit import provenance_only_continuations
    document = {'type': 'reading', 'provenance': [['Sequence', '00'], ['Source SHA-256', 'abcdef'], ['Complete Record', 'ABC']]}
    with pymupdf.open() as pdf:
        for value in ('Current message body', 'Source SHA-256 abcdef Complete Record ABC', 'Additional correspondence Complete Record ABC'):
            page = pdf.new_page(width=612, height=792)
            page.insert_text((72, 48), 'Running header')
            page.insert_text((72, 100), value)
            page.insert_text((72, 760), 'Running footer')
        assert provenance_only_continuations(pdf, document) == [2]
        assert provenance_only_continuations(pdf, {**document, 'show_omission_notices': True}) == []


def test_master_name_uses_last_valid_utc_date_and_chain_root(monkeypatch):
    from archiver.typst_rendering.master_naming import master_name, master_subject
    rows = [
        {'sequence': '00', 'subject': 'Request for Information', 'subject_slug': 'RequestForInformation',
         'date_utc': '2026-10-09T20:30:00+00:00', 'parent_id': None},
        {'sequence': '01', 'subject': 'RE: Request for Information', 'subject_slug': 'RequestForInformation',
         'date_utc': '2026-12-22T23:59:00-05:00', 'parent_id': '<first@example.test>'},
        {'sequence': '02', 'subject': 'Automatic reply: Request for Information', 'subject_slug': 'AutomaticReplyRequestForInformation',
         'date_utc': '2026-12-22T17:42:25+00:00', 'parent_id': None, 'graph_uncertain': True},
        {'sequence': '03', 'subject': 'Request for Information', 'subject_slug': 'RequestForInformation',
         'date_utc': None, 'parent_id': None},
    ]
    monkeypatch.setattr(config, 'MASTER_SUBJECT_OVERRIDE', None)
    assert master_name(rows, master_subject(rows)) == '2026-12-23_RequestForInformation_FullCorrespondence.pdf'
    rows[1]['date_utc'] = '2026-12-21T21:05:39+00:00'
    assert master_name(rows, master_subject(rows)) == '2026-12-22_RequestForInformation_FullCorrespondence.pdf'
    rows[-1].update(subject='Other topic', subject_slug='OtherTopic')
    assert master_subject(rows) == 'MultipleSubjects'
    monkeypatch.setattr(config, 'MASTER_SUBJECT_OVERRIDE', 'Custom Chain')
    assert master_name(rows, master_subject(rows)) == '2026-12-22_CustomChain_FullCorrespondence.pdf'
    assert master_name([{'date_utc': None}], 'NoSubject') == 'UnknownDate_NoSubject_FullCorrespondence.pdf'
    with pytest.raises(ValueError, match='Unsafe'):
        master_name(rows, '../other')


def test_master_reconstruction_and_attachment_tampering(tmp_path, fonts, monkeypatch):
    source = tmp_path / 'emails'; source.mkdir()
    chain(source)
    message(source / 'attachment.eml', day=3, identifier='attachment', attachment=True)
    from archiver.typst_rendering import native_master
    monkeypatch.setattr(publication, 'TypstCompiler', lambda **kw: MechanicalCompiler(kw['font_dirs'][0]))
    monkeypatch.setattr(pipeline, '_compile_master', _simulated_master)
    monkeypatch.setattr(native_master, 'check_native_master', _simulated_master_audit)
    monkeypatch.setattr(pipeline, '_tag_checks', lambda *a: None)
    root = build_archive(source)
    data = manifest(root)
    assert verify_archive(root)
    applied = next(d for r in data['messages'] for d in r['quotation_decisions'] if d['applied'])
    assert 'removed_content' not in applied and 'removed_html_reserialized' not in applied
    old = applied['removed_content_sha256_utf8']
    applied['removed_content_sha256_utf8'] = '0' * 64
    write_json(root / 'manifest.json', data)
    with pytest.raises(RuntimeError, match='Reconstructed omitted fragment fingerprint differs'):
        verify_archive(root)
    applied['removed_content_sha256_utf8'] = old
    write_json(root / 'manifest.json', data)
    assert verify_archive(root)
    item = next(a for r in data['messages'] for a in r['attachments'])
    path = root / item['archive_path']
    assert path.is_relative_to(root / '01 - Attachments')
    path.write_bytes(b'altered')
    data['files'] = file_manifest(root)
    write_json(root / 'manifest.json', data)
    with pytest.raises(RuntimeError, match='Attachment copy mismatch'):
        verify_archive(root)


def test_master_verification_uses_archived_html_settings(tmp_path, fonts, monkeypatch):
    """Verification must reconstruct the original projection under a different local policy."""
    from .typst_fixtures import make_message
    from archiver.typst_rendering import native_master
    source = tmp_path / 'emails'
    source.mkdir()
    parent = make_message(0, 'Historical rates', 'Original statement.', '<p>Original statement.</p>')
    quote = 'On Wed, Jan 1, 2025 at 12:00 PM Alice Example <alice@example.test> wrote:'
    reply = make_message(1, 'Re: Historical rates', f'Reply.\n\n{quote}\n> Original statement.',
                         '<p>Reply.</p><p>' + quote.replace('<', '&lt;').replace('>', '&gt;') +
                         '</p><blockquote><p>Original statement.</p></blockquote>', reply=0)
    office = make_message(2, 'Office markup', html='<html><head><!--[if gte mso 9]><xml>'
                          '<o:shapedefaults v:ext="edit" spidmax="1026"/></xml><![endif]--></head>'
                          '<body><p dir="auto">Office correspondence.</p></body></html>')
    for i, msg in enumerate((parent, reply, office)):
        (source / f'{i}.eml').write_bytes(msg.as_bytes())
    monkeypatch.setattr(publication, 'TypstCompiler', lambda **kw: MechanicalCompiler(kw['font_dirs'][0]))
    monkeypatch.setattr(pipeline, '_compile_master', _simulated_master)
    monkeypatch.setattr(native_master, 'check_native_master', _simulated_master_audit)
    monkeypatch.setattr(pipeline, '_tag_checks', lambda *a: None)
    with monkeypatch.context() as build_settings:
        build_settings.setattr(config, 'HISTORICAL_EQUIVALENCE_POLICY', 'outlook-v1')
        build_settings.setattr(config, 'HISTORICAL_TIMEZONE', 'America/New_York')
        root = build_archive(source)
        assert manifest(root)['omission_count'] == 1
        assert verify_archive(root)
    before = sha_file(root / 'manifest.json')
    assert config.HISTORICAL_EQUIVALENCE_POLICY == 'legacy'
    assert verify_archive(root)
    # Both the HTML projection and the reconstruction of a recorded HTML cut
    # must use the archived parser bounds, rather than the verifier's bounds.
    monkeypatch.setattr(config, 'MAX_DOM_NODES', 1)
    monkeypatch.setattr(config, 'MAX_DOM_DEPTH', 1)
    assert verify_archive(root)
    assert config.HISTORICAL_EQUIVALENCE_POLICY == 'legacy'
    assert config.MAX_DOM_NODES == config.MAX_DOM_DEPTH == 1
    assert sha_file(root / 'manifest.json') == before
    original = (root / 'manifest.json').read_bytes()
    data = manifest(root)
    data['effective_config'].pop('MAX_DOM_NODES')
    write_json(root / 'manifest.json', data)
    with pytest.raises(RuntimeError, match='Invalid archived HTML interpretation settings'):
        verify_archive(root)
    (root / 'manifest.json').write_bytes(original)
    assert verify_archive(root)
