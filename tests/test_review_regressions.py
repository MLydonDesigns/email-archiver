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

from archiver import config
from archiver import config, storage, workflow
from archiver.common import sha_file

from .helpers import retained_view, build, chain, decision, manifest, message

from archiver.storage import source_paths
from archiver.storage import verify_archive
from archiver.common import sha
from archiver.metadata import slugify
from archiver.mime import decoded_text, decoded_text_from_entry
from archiver.workflow import build_archive
from importlib.util import find_spec
pytestmark = pytest.mark.usefixtures("mechanical_rendering")


def write_manifest(root: Path, data: dict) -> None:
    (root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8')


def test_live_build_defaults_and_slug_limit(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    monkeypatch.setattr(config, 'INPUT_DIR', tmp_path)
    monkeypatch.setattr(config, 'OMIT_VERIFIED_QUOTES', False)
    monkeypatch.setattr(config, 'SENDER_SLUG_MAX', 4)
    root = build_archive()
    result = manifest(root)
    assert result['settings']['omit_verified_quotes'] is False
    assert result['messages'][0]['sender_slug'] == 'Exam'
    assert slugify('Example') == 'Exam'
    assert slugify('Example', 6) == 'Exampl'


def test_provenance_setting_inventory_is_complete():
    declared = {name for name in vars(config) if name.isupper() and not name.startswith('_')}
    assert set(config.effective_settings()) == declared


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
    assert not list(tmp_path.glob('.archive-stage-*'))
    assert not (tmp_path / 'outputs').exists()


def test_recursive_relative_path(tmp_path, monkeypatch):
    folder = tmp_path / 'collection'
    (folder / 'nested').mkdir(parents=True)
    message(folder / 'nested' / 'one.eml')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, 'RECURSIVE', True)
    assert source_paths(Path('collection')) == [Path('collection/nested/one.eml')]


def test_archive_folder_names_are_fixed(tmp_path):
    message(tmp_path / 'one.eml', attachment=True)
    root = build(tmp_path)
    assert (root / config.RAW_DIR).is_dir()
    assert (root / '01 - Attachments').is_dir()
    assert verify_archive(root)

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
    assert not list(collection.glob('.archive-stage-*'))


@pytest.fixture
def archived_attachment(tmp_path):
    message(tmp_path / 'one.eml', attachment=True)
    return build(tmp_path)


@pytest.mark.parametrize('defect,error', [
    ('empty_messages', 'non-empty message inventory'),
    ('duplicate_row', 'Duplicate source sequence'),
    ('wrong_source_size', 'Source hash mismatch'),
    ('missing_attachment', 'missing, duplicate or unexpected artifacts'),
    ('wrong_mime_hash', 'Reconstructed MIME inventory differs'),
    ('wrong_attachment_hash', 'Attachment copy mismatch'),
    ('self_listed_manifest', 'Unsafe or duplicate path'),
    ('noncanonical_path', 'Unsafe or duplicate path'),
    ('absolute_path', 'Unsafe or duplicate path'),
    ('wrong_reading_path', 'Native Typst verification failed'),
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
        row.pop('retained_body_fingerprints')
    elif defect == 'invalid_file_size':
        data['files'][0]['bytes'] = -1
    write_manifest(root, data)
    with pytest.raises(RuntimeError, match=error):
        verify_archive(root)


def test_source_bytes_cannot_disagree_with_record_identity(archived_attachment):
    root = archived_attachment
    data = manifest(root)
    row = data['messages'][0]
    source = root / row['original_path']
    source.write_bytes(b'changed original')
    data['files'] = storage.file_manifest(root)
    write_manifest(root, data)
    with pytest.raises(RuntimeError, match='Source hash mismatch'):
        verify_archive(root)

def test_linked_archive_member_rejected(archived_attachment):
    root = archived_attachment
    row = manifest(root)['messages'][0]
    copy = root / row['attachments'][0]['archive_path']
    copy.unlink()
    create_link(copy, root / row['original_path'])
    with pytest.raises(RuntimeError, match='linked archive member|Linked archive member'):
        verify_archive(root)


def test_linked_manifest_rejected(archived_attachment, tmp_path):
    root = archived_attachment
    outside = tmp_path / 'manifest-copy.json'
    (root / 'manifest.json').rename(outside)
    create_link(root / 'manifest.json', outside)
    with pytest.raises(RuntimeError, match='manifest must be a regular file'):
        verify_archive(root)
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
        verify_archive(root)


@pytest.mark.parametrize('schema', ['7.1', '8.0'])
def test_old_schema_rejected(tmp_path, schema):
    write_manifest(tmp_path, {'schema_version': schema, 'layout_version': 3})
    with pytest.raises(RuntimeError, match='Unsupported'):
        verify_archive(tmp_path)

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
    monkeypatch.setattr(workflow, '_seal_manifest', fail_diagnostics)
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
    assemble = workflow.prepare_documents

    def change_source(*args, **kwargs):
        assemble(*args, **kwargs)
        new_source.write_bytes(b'changed after rendering')

    monkeypatch.setattr(workflow, 'prepare_documents', change_source)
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
    assert 'Original statement.' in retained_view(root, row, 'html')


@pytest.mark.parametrize('charset,data,expected', [('utf-8', b'\xff', r'\xff'),
                                                    ('unknown-test-charset', b'\xff', r'\xff'),
                                                    ('ascii', b'hello', 'hello')])
def test_decoding_policies_agree(charset, data, expected):
    part = EmailMessage()
    part['Content-Type'] = 'text/plain; charset=' + charset
    complete, warning = decoded_text(part, data)
    reopened, reopened_warning = decoded_text_from_entry({'charset': charset}, data)
    assert complete == reopened == expected
    assert bool(warning) == bool(reopened_warning) == (data == b'\xff')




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
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_SHA256', {sha(payload)})
    root = build(tmp_path)
    row = manifest(root)['messages'][0]
    assert row['signature_images'][0]['reading_mode'] == signature_mode
    assert (root / row['attachments'][0]['archive_path']).read_bytes() == payload
    from .helpers import projected_document
    from archiver.typst_rendering.pdf_audit import walk
    document = projected_document(root, row)
    nodes = [node for body in document['bodies'] for node in walk(body['nodes'])]
    assert any(n['kind'] == 'image' for n in nodes) == (signature_mode == 'render')
    assert any(n.get('value') == '[Image: Synthetic signature logo]' for n in nodes) == (signature_mode == 'list')
    assert verify_archive(root)
