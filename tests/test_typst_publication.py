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
from archiver.typst_rendering import CandidateRejected
from archiver.typst_rendering import pipeline, publication, verification
from archiver.typst_rendering.compiler import QUALIFIED_BINDING
from archiver.typst_rendering.fonts import copy_locked_fonts, inventory, load_font_lock
from archiver.typst_rendering.lineage import json_digest
from archiver.workflow import build_archive
from .helpers import build, chain, manifest, message
from .test_typst_candidate import UntaggedCompiler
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


def test_missing_font_lock_and_unsupported_modes_fail_before_staging(tmp_path, monkeypatch):
    chain(tmp_path)
    monkeypatch.setattr(config, 'TYPST_FONT_DIR', str(tmp_path / 'missing-fonts'))
    with pytest.raises(ValueError, match='regular local directory'):
        build_archive(tmp_path, renderer='typst')
    with pytest.raises(ValueError, match='requires both'):
        build_archive(tmp_path, renderer='typst', mode='individual')
    assert not (tmp_path / 'outputs').exists()
    assert not list(tmp_path.glob('.v8-*'))


def test_migration_requires_authorization_and_failure_preserves_predecessor(tmp_path, fonts, monkeypatch):
    source = tmp_path / 'emails'
    source.mkdir()
    chain(source)
    archive = build(source)
    original_manifest = (archive / 'manifest.json').read_bytes()
    original_files = file_manifest(archive)
    with pytest.raises(ValueError, match='Output-affecting settings require authorization'):
        build_archive(source, renderer='typst')
    monkeypatch.setattr(publication, 'TypstCompiler', lambda **kwargs: UntaggedCompiler())
    # No TeX executable lookup is allowed in this branch.
    def unexpected_lookup(*args, **kwargs):
        raise AssertionError('XeLaTeX lookup on native path')
    monkeypatch.setattr(shutil, 'which', unexpected_lookup)
    with pytest.raises(CandidateRejected):
        build_archive(source, renderer='typst', authorize_config_rebuild=True)
    assert (archive / 'manifest.json').read_bytes() == original_manifest
    assert file_manifest(archive) == original_files
    assert not list(source.glob('outputs-*'))
    assert verify_archive(archive)
    stages = list(source.glob('.v8-*'))
    assert len(stages) == 1 and manifest(stages[0])['status'] == 'incomplete'
    assert (stages[0] / config.SUPPORT_DIR / 'Verification' / 'typst-failed-report-private.json').is_file()


def test_projection_survives_removal_of_intermediate_tex(tmp_path, monkeypatch):
    source = generate(tmp_path / 'emails')
    monkeypatch.setattr(config, 'SEQUENCE_WIDTH', 3)
    archive = build(source)
    data = manifest(archive)
    before = tmp_path / 'before'
    before.mkdir()
    expected = pipeline._prepare(archive, before, data, sha_file(archive / 'manifest.json'))
    for row in data['messages']:
        tex = archive / row['full_tex_path']
        row['full_record_path'] = tex.with_suffix('.pdf').relative_to(archive).as_posix()
        row['full_tex_path'] = None
        row['individual_tex_path'] = None
    for path in archive.rglob('*.tex'):
        path.unlink()
    after = tmp_path / 'after'
    after.mkdir()
    actual = pipeline._prepare(archive, after, data, sha_file(archive / 'manifest.json'))
    assert json_digest(expected.documents) == json_digest(actual.documents)
    assert expected.lineage == actual.lineage and expected.cuts == actual.cuts


class MechanicalCompiler:
    """Test double for transaction wiring only; does not perform typesetting."""
    def __init__(self, directory):
        self.directory = directory

    def environment(self):
        return {'typst': QUALIFIED_BINDING, 'pdf_tags': 'required', 'font_policy': 'explicit directories',
                'fonts': [{'file': k, 'sha256': v} for k, v in inventory(self.directory).items()]}

    def smoke_test(self):
        pass

    def compile(self, folder, source, output):
        raise AssertionError('Test uses simulated compilation results')


def _placeholder(path, pages=1, title=None):
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page(width=612, height=792).insert_text((72, 100), 'Transaction test only.')
        if title is not None:
            pdf.set_metadata({"title": title})
        pdf.save(path)


def _mechanical_checks():
    return {'pages': 1, 'checks': {'exact_rendered_body': True, 'tag_marked': True, 'tag_structure_tree': True}}


def _simulated_individual(folder, name, original, compiler):
    model, _ = pipeline._render_model(original)
    write_json(folder / (name + '.render.json'), model)
    write_json(folder / 'document.json', model)
    _placeholder(folder / (name + '.pdf'))
    return model, _mechanical_checks()


def _simulated_master(folder, collection, models, reports, compiler, *, master_only=False, title=None):
    ranges = []
    for i, record in enumerate(collection.plan['records'], 2):
        ranges.append({'sequence': record['sequence'], 'subject': record['subject'],
                       'sender': record['from'] or '(not supplied)', 'date': record['date_original'] or '(not supplied)',
                       'start': i, 'end': i})
    write_json(folder / 'master.json', {'ranges': ranges, 'documents': [models['reading-' + r['sequence']] for r in ranges]})
    write_json(folder / 'data.json', ranges)
    _placeholder(folder / 'master.pdf', len(ranges) + 1, title)
    if not master_only:
        _placeholder(folder / 'index.pdf')
    return {'pages': len(ranges) + 1, 'checks': _mechanical_checks()['checks'], 'ranges': ranges,
            'record_checks': {r['sequence']: _mechanical_checks()['checks'] for r in ranges}}


def _simulated_master_audit(path, ranges, documents, assets):
    return {'pages': len(ranges) + 1, 'checks': _mechanical_checks()['checks'], 'ranges': ranges,
            'record_checks': {r['sequence']: _mechanical_checks()['checks'] for r in ranges}}


def test_layout3_transaction_and_certificate_binding_with_test_double(tmp_path, fonts, monkeypatch):
    source = tmp_path / 'emails'
    source.mkdir()
    chain(source)
    predecessor = build(source)
    original = (predecessor / 'manifest.json').read_bytes()
    with monkeypatch.context() as m:
        m.setattr(publication, 'TypstCompiler', lambda **kw: MechanicalCompiler(kw['font_dirs'][0]))
        def unexpected_individual(*args, **kwargs):
            raise AssertionError('Master-only generation must not compile individual PDFs')
        m.setattr(pipeline, '_compile_individual', unexpected_individual)
        m.setattr(pipeline, '_compile_master', _simulated_master)
        # Substitute only the native PDF auditors. Actual archive inventory,
        # source projection, cut audit, certificates and transaction still run.
        m.setattr(verification, 'check_document', lambda *args: _mechanical_checks())
        m.setattr(verification, '_tag_checks', lambda *args: None)
        from archiver.typst_rendering import native_master
        m.setattr(native_master, 'check_native_master', _simulated_master_audit)
        m.setattr(pipeline, '_tag_checks', lambda *args: None)
        m.setattr(verification, '_verify_index', lambda *args: {'index': True})
        archive = build_archive(source, renderer='typst', authorize_config_rebuild=True)
        data = manifest(archive)
        assert data['layout_version'] == 3 and data['settings']['renderer'] == 'typst'
        assert data['renderer_artifacts']['omission_applications_verified'] == 1
        assert not list(archive.rglob('*.tex'))
        assert verify_archive(archive)
        assert (source / 'outputs-0001' / 'manifest.json').read_bytes() == original
        assert verify_archive(source / 'outputs-0001')
        assert data['renderer_artifacts']['contract_version'] == 3
        assert data['master_pdf_path'] == '2025-01-02_ExampleTopic_FullCorrespondence.pdf'
        assert {p.name for p in archive.iterdir()} == {config.RAW_DIR, '01 - Attachments', 'manifest.json', data['master_pdf_path']}
        assert 'source_directory' not in data['renderer_artifacts']
        support = archive / config.SUPPORT_DIR
        assert not (support / 'Typst Sources').exists()
        assert not (support / 'Verification' / 'converter.py').exists()
        assert not (support / 'Verification' / 'archiver').exists()
        assert all(row['individual_source_path'] is None and row['full_source_path'] is None
                   for row in data['messages'])
        assert not list(archive.rglob('*.render.json'))
        assert not list(archive.rglob('source.eml'))
        assert len(list((archive / config.RAW_DIR).glob('*.eml'))) == len(data['messages'])
        for name in ('Quotation_Decisions.json', 'omitted_content.json', 'Repetition_Audit.txt'):
            assert not (support / 'Verification' / name).exists()
        assert sum(d['applied'] for row in data['messages'] for d in row['quotation_decisions']) == 1
        fingerprint = data['renderer_artifacts']['projection_sha256']
        data['renderer_artifacts']['projection_sha256'] = '0' * 64
        write_json(archive / 'manifest.json', data)
        with pytest.raises(RuntimeError, match='Native source projection fingerprint disagrees'):
            verify_archive(archive)
        data['renderer_artifacts']['projection_sha256'] = fingerprint
        write_json(archive / 'manifest.json', data)
        before_files = file_manifest(archive)
        assert verify_archive(archive)
        assert file_manifest(archive) == before_files
        # A rehashed PDF still must match the independently reconstructed
        # certificate. The test double intentionally accepts its text and tags.
        pointer = archive / data['master_pdf_path']
        old = pointer.read_bytes()
        pointer.write_bytes(old + b'\n% altered PDF bytes\n')
        data['files'] = file_manifest(archive)
        write_json(archive / 'manifest.json', data)
        with pytest.raises(RuntimeError, match='Master fingerprint disagrees'):
            verify_archive(archive)
        pointer.write_bytes(old)
        data['files'] = file_manifest(archive)
        write_json(archive / 'manifest.json', data)
        assert verify_archive(archive)
        before = (archive / 'manifest.json').read_bytes()
        assert build_archive(source, renderer='typst', authorize_config_rebuild=True) == archive
        assert (archive / 'manifest.json').read_bytes() == before
        assert not (source / 'outputs-0002').exists()
        old_sequences = {r['sha256']: r['sequence'] for r in manifest(archive)['messages']}
        message(source / 'three.eml', day=3, identifier='third', body='Additional correspondence.')
        archive = build_archive(source, renderer='typst')
        assert len(manifest(archive)['messages']) == 3
        assert all(old_sequences[r['sha256']] == r['sequence'] for r in manifest(archive)['messages'] if r['sha256'] in old_sequences)
        assert (source / 'outputs-0002' / 'manifest.json').read_bytes() == before
        assert verify_archive(source / 'outputs-0002')
        assert verify_archive(archive)
        # A semantic change in the same native layout requires authorization,
        # even when there are no new emails. Authorization alone never rotates.
        before = (archive / 'manifest.json').read_bytes()
        m.setattr(config, 'MASTER_SUBJECT_OVERRIDE', 'Authorized Title')
        with pytest.raises(ValueError, match=r'MASTER_SUBJECT_OVERRIDE \(changed\)'):
            build_archive(source, renderer='typst')
        assert (archive / 'manifest.json').read_bytes() == before
        archive = build_archive(source, renderer='typst', authorize_config_rebuild=True)
        assert manifest(archive)['master_pdf_path'] == '2025-01-03_AuthorizedTitle_FullCorrespondence.pdf'
        assert (source / 'outputs-0003' / 'manifest.json').read_bytes() == before
        assert verify_archive(archive) and verify_archive(source / 'outputs-0003')
    # Actual PDF verification must reject the deliberately untagged placeholders.
    with pytest.raises(RuntimeError, match='Native Typst verification failed'):
        verify_archive(archive)


@pytest.mark.skipif(find_spec('typst') is None,
                    reason='native Typst binding required')
def test_native_migration_and_incremental_update(tmp_path, monkeypatch):
    source = tmp_path / 'emails'
    source.mkdir()
    chain(source)
    root = build(source)
    original = {row['sha256']: row['sequence'] for row in manifest(root)['messages']}
    root = build_archive(source, renderer='typst', authorize_config_rebuild=True)
    first = manifest(root)
    assert first['layout_version'] == 3
    assert first['renderer_artifacts']['contract_version'] == 3
    assert not (root / config.SUPPORT_DIR / 'Typst Sources').exists()
    assert not (root / config.SUPPORT_DIR / 'Verification' / 'archiver').exists()
    assert first['renderer_artifacts']['omission_applications_verified'] == 1
    assert {row['sha256']: row['sequence'] for row in first['messages']} == original
    assert verify_archive(root) and verify_archive(source / 'outputs-0001')
    assert not list(root.rglob('*.tex'))
    digest_before = sha_file(root / 'manifest.json')
    assert build_archive(source, renderer='typst') == root
    assert sha_file(root / 'manifest.json') == digest_before
    message(source / 'three.eml', day=3, identifier='third', body='Additional correspondence.')
    root = build_archive(source, renderer='typst')
    second = manifest(root)
    assert len(second['messages']) == 3
    assert all(original[row['sha256']] == row['sequence'] for row in second['messages'] if row['sha256'] in original)
    assert verify_archive(root) and verify_archive(source / 'outputs-0002')


@pytest.mark.skipif(find_spec('typst') is None,
                    reason='native Typst binding required')
def test_native_full_synthetic_publication(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SEQUENCE_WIDTH', 3)
    source = generate(tmp_path / 'emails')
    archive = build_archive(source, renderer='typst')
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
    root = build_archive(source, renderer='typst')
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
    with pytest.raises(RuntimeError, match='Published attachment differs from original MIME payload'):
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
        root = build_archive(source, renderer='typst')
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
