# SPDX-License-Identifier: AGPL-3.0-only
"""Regression protection for defects identified during the independent review."""
import json
import shutil
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

import email_archiver as archive
from archiver import config, storage, workflow
from archiver.common import csv_safe_cell, sha_file

from .helpers import build, chain, decision, manifest, message


def write_manifest(root: Path, data: dict) -> None:
    (root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8')


def test_live_build_defaults_and_slug_limit(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    monkeypatch.setattr(archive, 'INPUT_DIR', tmp_path)
    monkeypatch.setattr(archive, 'MODE', 'full')
    monkeypatch.setattr(archive, 'COMPILE_PDFS', False)
    monkeypatch.setattr(archive, 'OMIT_VERIFIED_QUOTES', False)
    monkeypatch.setattr(archive, 'SENDER_SLUG_MAX', 4)
    root = archive.build_archive()
    result = manifest(root)
    assert result['settings']['mode'] == 'full'
    assert result['settings']['compile_pdfs'] is False
    assert result['settings']['omit_verified_quotes'] is False
    assert result['messages'][0]['sender_slug'] == 'Exam'
    assert archive.slugify('Example') == 'Exam'
    assert archive.slugify('Example', 6) == 'Exampl'
    assert not result['messages'][0].get('individual_tex_path')


def test_provenance_setting_inventory_is_complete():
    declared = {name for name in vars(config) if name.isupper() and not name.startswith('_')}
    assert set(config.effective_settings()) == declared
    assert declared <= set(dir(archive))


@pytest.mark.parametrize('setting,value,error', [
    ('SEQUENCE_PATTERN', r'\d+', 'capture group'),
    ('SEQUENCE_PATTERN', r'(one)$', 'non-numeric sequence'),
    ('SEQUENCE_WIDTH', 2.5, 'integer between'),
    ('MAX_HISTORY', -1, 'positive integer'),
    ('COMPILE_TIMEOUT_SECONDS', float('inf'), 'finite number'),
])
def test_invalid_configuration_fails_before_staging(tmp_path, monkeypatch, setting, value, error):
    message(tmp_path / 'one.eml')
    monkeypatch.setattr(config, setting, value)
    with pytest.raises(ValueError, match=error):
        build(tmp_path)
    assert not list(tmp_path.glob('.v8-*'))
    assert not (tmp_path / 'outputs').exists()


def test_recursive_relative_path(tmp_path, monkeypatch):
    folder = tmp_path / 'collection'
    (folder / 'nested').mkdir(parents=True)
    message(folder / 'nested' / 'one.eml')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, 'RECURSIVE', True)
    assert archive.source_paths(Path('collection')) == [Path('collection/nested/one.eml')]


def test_case_only_layout_label_changes_remain_verifiable(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml', attachment=True)
    with monkeypatch.context() as local:
        for name in ('RAW_DIR', 'INDIVIDUAL_DIR', 'SUPPORT_DIR'):
            local.setattr(archive, name, getattr(archive, name).upper())
        root = build(tmp_path)
        assert (root / archive.RAW_DIR).is_dir()
    assert archive.verify_archive(root)
    assert build(tmp_path) == root


def test_actual_source_read_is_bounded(tmp_path, monkeypatch):
    path = tmp_path / 'large.eml'
    path.write_bytes(b'12345')
    monkeypatch.setattr(config, 'MAX_SOURCE_BYTES', 4)
    # Model a file that grew between the stat and the actual read.
    monkeypatch.setattr(storage, 'check_source_file', lambda _: None)
    with pytest.raises(ValueError, match='byte limit'):
        storage.read_source_bytes(path)


def create_link(path: Path, target: Path) -> None:
    try:
        path.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip('Symbolic links unavailable in this environment')


def test_linked_source_rejected(tmp_path):
    outside = message(tmp_path / 'outside.eml')
    collection = tmp_path / 'collection'
    collection.mkdir()
    create_link(collection / 'linked.eml', outside)
    with pytest.raises(ValueError, match='regular, non-linked'):
        build(collection)
    assert not list(collection.glob('.v8-*'))


@pytest.fixture
def archived_attachment(tmp_path):
    message(tmp_path / 'one.eml', attachment=True)
    return build(tmp_path)


@pytest.mark.parametrize('defect,error', [
    ('empty_messages', 'non-empty message inventory'),
    ('duplicate_row', 'Duplicate source sequence'),
    ('wrong_source_size', 'Source hash mismatch'),
    ('missing_attachment', 'Missing attachment inventory'),
    ('wrong_mime_hash', 'MIME payload mismatch'),
    ('wrong_attachment_hash', 'Attachment copy mismatch'),
    ('self_listed_manifest', 'Unsafe or duplicate path'),
    ('noncanonical_path', 'Unsafe or duplicate path'),
    ('absolute_path', 'Unsafe or duplicate path'),
    ('wrong_reading_path', 'Missing individual_tex_path'),
    ('invalid_file_size', 'Invalid file size'),
])
def test_manifest_consistency(archived_attachment, defect, error):
    root = archived_attachment
    data = manifest(root)
    row = data['messages'][0]
    if defect == 'empty_messages':
        data['messages'] = []
    elif defect == 'duplicate_row':
        data['messages'].append(dict(row))
    elif defect == 'wrong_source_size':
        row['bytes'] += 1
    elif defect == 'missing_attachment':
        row['attachments'] = []
    elif defect == 'wrong_mime_hash':
        part = next(part for part in row['records'][0]['mime_parts'] if part.get('saved_as'))
        part['sha256'] = '0' * 64
    elif defect == 'wrong_attachment_hash':
        row['attachments'][0]['sha256'] = '0' * 64
    elif defect == 'self_listed_manifest':
        data['files'].append(dict(data['files'][0], path='manifest.json'))
    elif defect == 'noncanonical_path':
        data['files'].append(dict(data['files'][0], path='a/../b'))
    elif defect == 'absolute_path':
        data['files'].append(dict(data['files'][0], path=str((root / 'manifest.json').resolve())))
    elif defect == 'wrong_reading_path':
        row.pop('individual_tex_path')
    elif defect == 'invalid_file_size':
        data['files'][0]['bytes'] = -1
    write_manifest(root, data)
    with pytest.raises(RuntimeError, match=error):
        archive.verify_archive(root)


def test_complete_source_copy_cannot_disagree_with_original(archived_attachment):
    root = archived_attachment
    data = manifest(root)
    row = data['messages'][0]
    source = root / Path(row['full_tex_path']).parent.parent / 'source.eml'
    source.write_bytes(b'changed complete source copy')
    # Even if the file inventory is changed to reflect the new bytes, the
    # duplicate original and the recorded representation must still agree.
    entry = next(x for x in data['files'] if x['path'] == source.relative_to(root).as_posix())
    entry.update(bytes=source.stat().st_size, sha256=sha_file(source))
    write_manifest(root, data)
    with pytest.raises(RuntimeError, match='Complete source copy mismatch'):
        archive.verify_archive(root)


def test_linked_archive_member_rejected(archived_attachment):
    root = archived_attachment
    row = manifest(root)['messages'][0]
    copy = root / Path(row['full_tex_path']).parent.parent / 'source.eml'
    copy.unlink()
    create_link(copy, root / row['original_path'])
    with pytest.raises(RuntimeError, match='linked archive member|Linked archive member'):
        archive.verify_archive(root)


def test_linked_manifest_rejected(archived_attachment, tmp_path):
    root = archived_attachment
    outside = tmp_path / 'manifest-copy.json'
    (root / 'manifest.json').rename(outside)
    create_link(root / 'manifest.json', outside)
    with pytest.raises(RuntimeError, match='manifest must be a regular file'):
        archive.verify_archive(root)
    with pytest.raises(FileExistsError, match='Existing files left intact'):
        build(tmp_path)


def test_manifest_change_during_verification_is_rejected(archived_attachment, monkeypatch):
    root = archived_attachment
    original = storage._verified_inventory

    def mutate_after_check(*args):
        result = original(*args)
        data = manifest(root)
        data['test_mutation'] = True
        write_manifest(root, data)
        return result

    monkeypatch.setattr(storage, '_verified_inventory', mutate_after_check)
    with pytest.raises(RuntimeError, match='Manifest changed during verification'):
        archive.verify_archive(root)


@pytest.mark.parametrize('schema', ['7.1', '8.0'])
def test_legacy_layout_pairing_rules(tmp_path, schema):
    """A minimal synthetic layout-1 manifest, not a real historical collection."""
    raw = tmp_path / archive.RAW_DIR
    raw.mkdir()
    source = message(raw / 'Example.eml')
    pdf = tmp_path / 'Example.pdf'
    pdf.write_bytes(b'fixture: verifier checks bytes, not PDF conformance')
    data = {'schema_version': schema, 'status': 'complete',
            'settings': {'compile_pdfs': True, 'mode': 'full'},
            'messages': [{'sequence': '00', 'filename': 'one.eml', 'slug': 'Example',
                          'original_path': source.relative_to(tmp_path).as_posix(),
                          'sha256': sha_file(source), 'bytes': source.stat().st_size,
                          'paired_pdf_path': pdf.name}],
            'files': storage.file_manifest(tmp_path)}
    write_manifest(tmp_path, data)
    assert archive.verify_archive(tmp_path)


def test_diagnostic_failure_does_not_mask_original_error(tmp_path, monkeypatch, capsys):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    original_manifest = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', identifier='second', day=2)

    def fail_preservation(*args):
        raise OSError('primary source failure')

    def fail_diagnostics(*args):
        raise PermissionError('secondary diagnostic failure')

    monkeypatch.setattr(workflow, '_preserve_sources', fail_preservation)
    monkeypatch.setattr(workflow, '_write_diagnostics', fail_diagnostics)
    with pytest.raises(OSError, match='primary source failure'):
        build(tmp_path)
    assert 'secondary diagnostic failure' in capsys.readouterr().err
    assert (root / 'manifest.json').read_bytes() == original_manifest
    assert not (tmp_path / 'outputs-0001').exists()


def test_source_change_after_rendering_prevents_publication(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    original_manifest = (root / 'manifest.json').read_bytes()
    new_source = message(tmp_path / 'two.eml', identifier='second', day=2)
    assemble = workflow._assemble_and_audit

    def change_source(*args):
        assemble(*args)
        new_source.write_bytes(b'changed after rendering')

    monkeypatch.setattr(workflow, '_assemble_and_audit', change_source)
    with pytest.raises(RuntimeError, match='Source changed during generation'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == original_manifest
    assert not (tmp_path / 'outputs-0001').exists()


@pytest.mark.parametrize('reference_style,quoted_style,expected_reason', [
    ('<style>.body {color:red !important}</style><p class="body" style="color:blue">',
     '<style>.body {color:green !important}</style><p class="body" style="color:blue">',
     '!important'),
    ('<p style="color:hsla(0,100%,50%,1)">',
     '<p style="color:hsla(0,100%,50%,0.5)">', 'translucent color'),
    ('<p>', '<p style="color:transparent">', 'Transparent foreground'),
])
def test_unsupported_css_prevents_automatic_omission(tmp_path, reference_style, quoted_style, expected_reason):
    chain(tmp_path)
    for filename, html in (
        ('one.eml', reference_style + 'Original statement.</p>'),
        ('two.eml', '<p>Reply.</p><p>On Wed, Jan 1, 2025 at 12:00 PM Alice Example &lt;alice@example.test&gt; wrote:</p>'
                    '<blockquote>' + quoted_style + 'Original statement.</p></blockquote>'),
    ):
        path = tmp_path / filename
        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        msg.add_alternative(html, subtype='html')
        path.write_bytes(msg.as_bytes())
    root = build(tmp_path)
    result = decision(root)
    assert not result['applied']
    assert not result['verified']
    assert expected_reason in result['reason']
    row = manifest(root)['messages'][1]
    assert 'Original statement.' in (root / row['retained_html_path']).read_text()


@pytest.mark.parametrize('charset,data,expected', [('utf-8', b'\xff', r'\xff'),
                                                    ('unknown-test-charset', b'\xff', r'\xff'),
                                                    ('ascii', b'hello', 'hello')])
def test_decoding_policies_agree(charset, data, expected):
    part = EmailMessage()
    part['Content-Type'] = 'text/plain; charset=' + charset
    complete, warning = archive.decoded_text(part, data)
    reopened, reopened_warning = archive.decoded_text_from_entry({'charset': charset}, data)
    assert complete == reopened == expected
    assert bool(warning) == bool(reopened_warning) == (data == b'\xff')


@pytest.mark.parametrize('value', ['=1+1', ' +1', '\tleading', '\rleading', '\nleading', '@formula'])
def test_csv_cells_with_formula_or_control_prefix(value):
    assert csv_safe_cell(value) == "'" + value
    assert csv_safe_cell('ordinary') == 'ordinary'
    assert csv_safe_cell(42) == 42


@pytest.mark.parametrize('signature_mode', ['hide', 'list', 'render'])
def test_signature_modes_preserve_payload(tmp_path, monkeypatch, signature_mode):
    path = message(tmp_path / 'one.eml')
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    msg.add_alternative('<p>Original statement.</p><img src="cid:signature" alt="Synthetic signature logo">', subtype='html')
    data = BytesIO()
    Image.new('RGB', (16, 16), 'blue').save(data, format='PNG')
    payload = data.getvalue()
    msg.get_payload()[-1].add_related(payload, maintype='image', subtype='png', cid='<signature>')
    path.write_bytes(msg.as_bytes())
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_MODE', signature_mode)
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_SHA256', {archive.sha(payload)})
    root = build(tmp_path)
    row = manifest(root)['messages'][0]
    assert row['signature_images'][0]['reading_mode'] == signature_mode
    assert (root / row['attachments'][0]['archive_path']).read_bytes() == payload
    tex = (root / row['individual_tex_path']).read_text()
    assert (r'\includegraphics[' in tex) == (signature_mode == 'render')
    assert ('[Image: Synthetic signature logo]' in tex) == (signature_mode == 'list')
    assert archive.verify_archive(root)


@pytest.mark.skipif(not shutil.which('xelatex'), reason='XeLaTeX unavailable')
@pytest.mark.parametrize('mode', ['full', 'individual'])
def test_compiled_individual_and_full_modes(tmp_path, mode):
    message(tmp_path / 'one.eml')
    root = archive.build_archive(tmp_path, mode=mode, compile_pdfs=True, create_master_pdf=True)
    data = manifest(root)
    row = data['messages'][0]
    assert (root / row['paired_pdf_path']).is_file()
    if mode == 'full':
        assert not data['master_pdf_path']
        assert (root / row['full_record_path']).read_bytes() == (root / row['paired_pdf_path']).read_bytes()
        assert not row.get('individual_tex_path')
    else:
        assert not row['full_record_path']
        assert (root / data['master_pdf_path']).is_file()
        assert row['individual_pdf_path'] == row['paired_pdf_path']
    assert archive.verify_archive(root)
