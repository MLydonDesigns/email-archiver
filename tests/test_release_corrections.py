# SPDX-License-Identifier: AGPL-3.0-only
"""Active regression cases for reproduced release-blocking defects."""
import csv
import json
import os
import shutil
from email import policy
from email.parser import BytesParser
from io import BytesIO
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

import email_archiver as archive
from archiver import audit, config, storage, workflow
from .helpers import build, chain, decision, manifest, message


def rewrite_message(path: Path, *, headers=None, html=None):
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    for key, value in (headers or {}).items():
        if key in msg:
            msg.replace_header(key, value)
        else:
            msg[key] = value
    if html is not None:
        msg.add_alternative(html, subtype='html')
    path.write_bytes(msg.as_bytes())
    return msg


def rewrite_manifest(root, data):
    storage.write_json(root / 'manifest.json', data)


def reseal(root, data):
    """Simulate a coherently rehashed inventory, but inconsistent domain records."""
    data['files'] = storage.file_manifest(root)
    rewrite_manifest(root, data)


@pytest.mark.parametrize('schema,layout', [('unknown', 1), ('7.1', 2), ('8.0', True), ('8.0', 99)])
def test_unsupported_schema_and_layout(tmp_path, schema, layout):
    rewrite_manifest(tmp_path, {'schema_version': schema, 'layout_version': layout,
                                'status': 'complete', 'files': [], 'messages': []})
    with pytest.raises(RuntimeError, match='Unsupported'):
        archive.verify_archive(tmp_path)


@pytest.mark.parametrize('defect,expected', [
    ('empty', 'non-empty message inventory'), ('decisions', 'Quotation decision records disagree'),
    ('omissions', 'Applied omission records disagree'), ('summary', 'Manifest omission summary'),
    ('audit', 'Inconsistent correspondence index or audit'), ('missing', 'Missing required artifact'),
    ('collision', 'Unsafe or duplicate path'), ('invalid_sequence', 'Invalid source sequence'),
    ('missing_log', 'Missing required artifact'), ('unsafe_source', 'Unsafe source-relative path'),
    ('invalid_master_setting', 'Invalid master rendering setting'),
])
def test_semantic_manifest_tampering(tmp_path, defect, expected):
    chain(tmp_path)
    root = build(tmp_path)
    data = manifest(root)
    support = root / config.SUPPORT_DIR
    verification = support / 'Verification'
    if defect == 'empty':
        data['messages'] = []
    elif defect == 'decisions':
        path = verification / 'Quotation_Decisions.json'
        value = json.loads(path.read_text())
        value['decisions'][0]['applied'] = False
        storage.write_json(path, value)
    elif defect == 'omissions':
        storage.write_json(verification / 'omitted_content.json', {'version': '8.0', 'omissions': []})
    elif defect == 'summary':
        data['messages'][1]['omitted_quote'] = False
    elif defect == 'audit':
        path = support / 'Correspondence_Audit.csv'
        with path.open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        rows[1]['Omitted Segments'] = '0'
        with path.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)
    elif defect == 'missing':
        (verification / 'Quotation_Decisions.json').unlink()
    elif defect == 'collision':
        # A portable inventory cannot contain distinct casefold-identical paths.
        data['files'].append(dict(data['files'][0], path=data['files'][0]['path'].upper()))
        rewrite_manifest(root, data)
        with pytest.raises(RuntimeError, match=expected):
            archive.verify_archive(root)
        return
    elif defect == 'invalid_sequence':
        data['messages'][0]['sequence'] = '1.0'
    elif defect == 'missing_log':
        (verification / 'Processing_Log.txt').unlink()
    elif defect == 'unsafe_source':
        data['messages'][0]['source_relative_path'] = '../one.eml'
    elif defect == 'invalid_master_setting':
        data['settings']['create_master_pdf'] = 'false'
    reseal(root, data)
    with pytest.raises(RuntimeError, match=expected):
        archive.verify_archive(root)


@pytest.mark.parametrize('attributes', [
    'hidden', 'style="font-size:0"', 'style="font-size:1pt"', 'style="display:none"',
    'style="visibility:hidden"', 'style="opacity:0"', 'style="clip-path:inset(100%)"',
    'style="position:absolute;left:-9000px"', 'dir="rtl"',
])
def test_visibility_changes_cannot_authorize_omission(tmp_path, attributes):
    chain(tmp_path)
    rewrite_message(tmp_path / 'one.eml', html='<p>Original statement.</p>')
    rewrite_message(tmp_path / 'two.eml', html=(
        '<p>Reply.</p><p>On Wed, Jan 1, 2025 at 12:00 PM Alice Example &lt;alice@example.test&gt; wrote:</p>'
        f'<blockquote><p {attributes}>Original statement.</p></blockquote>'))
    root = build(tmp_path)
    result = decision(root)
    assert not result['verified'] and not result['applied']
    row = manifest(root)['messages'][1]
    assert 'Original statement.' in (root / row['retained_html_path']).read_text()
    assert 'Original statement.' in (root / row['individual_tex_path']).read_text()
    assert any('Unsupported' in w or 'Uncertain' in w for w in row['warnings'])
    # Manual policy cannot bypass attribution or mapping safeguards. Ordinary
    # unsupported presentation is reviewable, but still cannot auto-omit.
    assert archive.verify_archive(root)


def test_ordinary_html_equivalence_still_works(tmp_path):
    chain(tmp_path)
    rewrite_message(tmp_path / 'one.eml', html='<p>Original statement.</p>')
    rewrite_message(tmp_path / 'two.eml', html=(
        '<p>Reply.</p><p>On Wed, Jan 1, 2025 at 12:00 PM Alice Example &lt;alice@example.test&gt; wrote:</p>'
        '<blockquote><p style="font-size:12pt; margin:0; opacity:1">Original statement.</p></blockquote>'))
    assert decision(build(tmp_path))['applied']


@pytest.mark.parametrize('field,value,retained', [
    ('To', 'other@example.test', True), ('Cc', 'other@example.test', True),
    ('From', 'Someone Else <else@example.test>', True),
    ('Sent', '1 Jan 2025 13:00 UTC', True),
    ('Sent', '1 Jan 2025 13:00', True),
    ('Subject', 'Different topic', True),
    ('From', '"Example, Alice" <alice@example.test>', False),
    ('To', 'second@example.test; reader@example.test', False),
    ('Sent', '1 Jan 2025 07:00 -0500', False),
])
def test_historical_attribution_fields(tmp_path, field, value, retained):
    original = message(tmp_path / 'one.eml')
    rewrite_message(original, headers={'To': 'reader@example.test, second@example.test', 'Cc': 'copy@example.test'})
    values = {'From': 'Alice Example <alice@example.test>', 'Sent': '1 Jan 2025 12:00 UTC',
              'To': 'reader@example.test, second@example.test', 'Cc': 'copy@example.test',
              'Subject': 'Example topic'}
    values[field] = value
    quotation = '\n'.join(f'{k}: {v}' for k, v in values.items())
    message(tmp_path / 'two.eml', day=2, identifier='second', reply='first',
            body=f'Reply.\n\n{quotation}\n\nOriginal statement.')
    root = build(tmp_path)
    result = decision(root)
    assert result['matched_sequence'] == '00'
    assert result['applied'] is not retained
    assert ('Original statement.' in (root / manifest(root)['messages'][1]['retained_plain_path']).read_text()) is retained


def test_recipient_display_name_does_not_rescue_changed_address(tmp_path):
    original = message(tmp_path / 'one.eml')
    rewrite_message(original, headers={'To': 'Reader Example <reader@example.test>'})
    message(tmp_path / 'two.eml', day=2, identifier='second', reply='first', body=(
        'Reply.\n\nFrom: Alice Example <alice@example.test>\nSent: 1 Jan 2025 12:00 UTC\n'
        'To: Reader Example <other@example.test>\nSubject: Example topic\n\nOriginal statement.'))
    result = decision(build(tmp_path))
    assert result['matched_sequence'] == '00'
    assert not result['applied']


def test_manual_authorization_cannot_bypass_changed_recipient(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    message(tmp_path / 'two.eml', day=2, identifier='second', reply='first', body=(
        'Reply.\n\nFrom: Alice Example <alice@example.test>\nSent: 1 Jan 2025 12:00 UTC\n'
        'To: other@example.test\nSubject: Example topic\n\nOriginal statement.'))
    root = build(tmp_path)
    result = decision(root)
    monkeypatch.setattr(config, 'MANUAL_OMIT_SEGMENTS', {result['segment_id']})
    build(tmp_path, rebuild_unchanged=True)
    assert not decision(root)['applied']


def test_manual_authorization_metadata(tmp_path, monkeypatch):
    chain(tmp_path, 'Edited statement.')
    root = build(tmp_path)
    segment = decision(root)['segment_id']
    authorization = {'reviewer': 'Synthetic reviewer', 'review_date': '2025-01-10', 'reason': 'Fixture review'}
    monkeypatch.setattr(config, 'MANUAL_OMIT_SEGMENTS', {segment})
    monkeypatch.setattr(config, 'MANUAL_OMIT_AUTHORIZATIONS', {segment: authorization})
    build(tmp_path, rebuild_unchanged=True)
    result = decision(root)
    assert result['applied'] and not result['verified']
    assert result['manual_authorization'] == authorization
    assert result['outcome'] == 'MODIFIED' and result['removed_content']


@pytest.mark.parametrize('new_sources', [False, True])
@pytest.mark.parametrize('change', ['mode', 'signature', 'alias', 'compile'])
def test_effective_configuration_requires_authorization(tmp_path, monkeypatch, new_sources, change):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    if new_sources:
        message(tmp_path / 'two.eml', identifier='second', day=2)
    options = {}
    if change == 'mode':
        options['mode'] = 'full'
    elif change == 'signature':
        monkeypatch.setattr(config, 'SIGNATURE_IMAGE_MODE', 'hide')
    elif change == 'alias':
        monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'Alias'})
    else:
        options['compile_pdfs'] = True
    with pytest.raises(ValueError, match='REBUILD_UNCHANGED=True'):
        build(tmp_path, **options)
    assert (root / 'manifest.json').read_bytes() == before
    assert not list(tmp_path.glob('outputs-*'))
    if change != 'compile':
        assert build(tmp_path, rebuild_unchanged=True, **options) == root
        assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == before
        assert next(r for r in manifest(root)['messages'] if r['filename'] == 'one.eml')['sequence'] == '00'


def test_progress_change_is_not_semantic(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    monkeypatch.setattr(config, 'SHOW_PROGRESS', True)
    assert build(tmp_path) == root
    assert (root / 'manifest.json').read_bytes() == before


def test_sequence_capacity_requires_migration(tmp_path):
    message(tmp_path / 'last_99.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'new.eml', day=2, identifier='second')
    with pytest.raises(ValueError, match='Sequence capacity'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before


def test_new_source_during_generation_blocks_publication(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', day=2, identifier='second')
    real = workflow._assemble_and_audit
    def arrive(*args):
        real(*args)
        message(tmp_path / 'three.eml', day=3, identifier='third')
    monkeypatch.setattr(workflow, '_assemble_and_audit', arrive)
    with pytest.raises(RuntimeError, match='Source inventory changed'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before
    assert manifest(next(tmp_path.glob('.v8-*')))['status'] == 'incomplete'


def test_audit_blocks_corrupted_retained_body(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', day=2, identifier='second')
    real = workflow.write_individual
    def corrupt(root, row, *args):
        real(root, row, *args)
        (root / row['retained_plain_path']).write_text('Corrupted body')
    monkeypatch.setattr(workflow, 'write_individual', corrupt)
    with pytest.raises(RuntimeError, match='Publication blocked by documentary audit'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before
    assert manifest(next(tmp_path.glob('.v8-*')))['status'] == 'incomplete'


@pytest.mark.parametrize('left,right', [('$1.50', '$150'), ('a-b', 'ab'), ('A', 'a'), ('1+2', '12'), ('not able', 'notable')])
def test_audit_preserves_meaningful_symbols(left, right):
    assert audit.audit_text(left) != audit.audit_text(right)


def test_audit_normalizes_only_documented_layout_artifacts():
    assert audit.audit_text('ﬁrst\n line') == audit.audit_text('first line')


@pytest.mark.skipif(not shutil.which('xelatex'), reason='XeLaTeX unavailable')
@pytest.mark.parametrize('html', [False, True])
def test_compiled_numbered_labels(tmp_path, html):
    original = message(tmp_path / 'one.eml', body='3. Third item\n5. Fifth item')
    if html:
        rewrite_message(original, html='<ol start="3"><li>Third item</li><li value="5">Fifth item</li></ol>'
                        '<ol reversed type="I"><li>Second</li><li>First</li></ol>')
    root = build(tmp_path, mode='individual', compile_pdfs=True)
    row = manifest(root)['messages'][0]
    with pymupdf.open(root / row['individual_pdf_path']) as pdf:
        text = ' '.join(' '.join(p.get_text().split()) for p in pdf)
    assert '3. Third item' in text and '5. Fifth item' in text
    if html:
        assert 'II. Second' in text and 'I. First' in text


@pytest.mark.skipif(not shutil.which('xelatex'), reason='XeLaTeX unavailable')
@pytest.mark.parametrize('mode', ['hide', 'list', 'render'])
def test_compiled_signature_modes(tmp_path, monkeypatch, mode):
    path = message(tmp_path / 'one.eml')
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    msg.add_alternative('<p>Original statement.</p><img src="cid:signature" alt="Synthetic logo">'
                        '<img src="cid:substantive" alt="Substantive chart">', subtype='html')
    def png(color):
        stream = BytesIO()
        Image.new('RGB', (16, 16), color).save(stream, format='PNG')
        return stream.getvalue()
    signature, substantive = png('blue'), png('red')
    html = msg.get_payload()[-1]
    html.add_related(signature, maintype='image', subtype='png', cid='<signature>')
    html.add_related(substantive, maintype='image', subtype='png', cid='<substantive>')
    msg.add_attachment(b'genuine attachment', maintype='application', subtype='octet-stream', filename='genuine.bin')
    path.write_bytes(msg.as_bytes())
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_MODE', mode)
    monkeypatch.setattr(config, 'SIGNATURE_IMAGE_SHA256', {archive.sha(signature)})
    root = build(tmp_path, mode='individual', compile_pdfs=True)
    row = manifest(root)['messages'][0]
    assert { (root / a['archive_path']).read_bytes() for a in row['attachments'] } == {signature, substantive, b'genuine attachment'}
    with pymupdf.open(root / row['individual_pdf_path']) as pdf:
        text = ' '.join(' '.join(p.get_text().split()) for p in pdf)
        images = sum(len(p.get_images()) for p in pdf)
    assert (images > 0) == (mode == 'render')
    assert ('[Image: Synthetic logo]' in text) == (mode == 'list')
    assert 'Substantive chart' in text and 'genuine.bin' in text
    assert archive.verify_archive(root)


@pytest.mark.skipif(not shutil.which('xelatex'), reason='XeLaTeX unavailable')
def test_falsified_actual_pdf_page_count(tmp_path):
    message(tmp_path / 'one.eml')
    root = build(tmp_path, mode='individual', compile_pdfs=True, create_master_pdf=False)
    data = manifest(root)
    row = data['messages'][0]
    row['individual_pages'] += 1
    path = root / config.SUPPORT_DIR / 'Correspondence_Index.csv'
    with path.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    rows[0]['individual_pages'] = str(row['individual_pages'])
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    reseal(root, data)
    with pytest.raises(RuntimeError, match='Actual PDF page count mismatch'):
        archive.verify_archive(root)


@pytest.mark.parametrize('secondary', ['rollback', 'lock'])
def test_secondary_publication_failure_preserves_primary(tmp_path, monkeypatch, capsys, secondary):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', day=2, identifier='second')
    rename, rmdir = Path.rename, Path.rmdir
    def broken_rename(self, target):
        if self.name.startswith('.v8-') and Path(target) == root:
            raise OSError('primary promotion failure')
        if secondary == 'rollback' and self.name.startswith('outputs-') and Path(target) == root:
            raise OSError('secondary restore failure')
        return rename(self, target)
    def broken_rmdir(self):
        if secondary == 'lock' and self.name == '.email-archive-v8-publish':
            raise OSError('secondary lock failure')
        return rmdir(self)
    monkeypatch.setattr(Path, 'rename', broken_rename)
    monkeypatch.setattr(Path, 'rmdir', broken_rmdir)
    with pytest.raises(OSError, match='primary promotion failure'):
        build(tmp_path)
    assert 'secondary' in capsys.readouterr().err
    predecessor = tmp_path / 'outputs-0001' if secondary == 'rollback' else root
    assert (predecessor / 'manifest.json').read_bytes() == before


def test_stale_lock_prevents_publication(tmp_path):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', day=2, identifier='second')
    (tmp_path / '.email-archive-v8-publish').mkdir()
    with pytest.raises(FileExistsError):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before


def test_special_member_rejected(tmp_path):
    if not hasattr(os, 'mkfifo'):
        pytest.skip('FIFO unavailable')
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    os.mkfifo(root / 'unexpected')
    with pytest.raises(RuntimeError, match='non-regular'):
        archive.verify_archive(root)


def test_private_configuration_validation(tmp_path):
    path = tmp_path / 'local_config.json'
    storage.write_json(path, {'SENDER_ALIASES': {'alice@example.test': 'Alias'},
                              'ADDITIONAL_ACRONYMS': ['ABC'], 'SIGNATURE_IMAGE_MODE': 'hide',
                              'SIGNATURE_IMAGE_SHA256': ['A' * 64], 'MANUAL_OMIT_SEGMENTS': []})
    values = config._load_private_settings(path)
    assert values['ADDITIONAL_ACRONYMS'] == {'ABC'}
    assert values['SIGNATURE_IMAGE_SHA256'] == {'a' * 64}
    assert values['SIGNATURE_IMAGE_MODE'] == 'hide'
    storage.write_json(path, {'IGNORED_SETTING': True})
    with pytest.raises(ValueError, match='Unknown or malformed'):
        config._load_private_settings(path)
    storage.write_json(path, {'SIGNATURE_IMAGE_SHA256': ['invalid']})
    with pytest.raises(ValueError, match='SHA-256'):
        config._load_private_settings(path)
    storage.write_json(path, {'SENDER_ALIASES': {'alice@example.test': 'invalid alias'}})
    with pytest.raises(ValueError, match='Unknown or malformed'):
        config._load_private_settings(path)


def test_changed_duplicate_export_blocks_update(tmp_path, monkeypatch):
    original = message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    duplicate = tmp_path / 'duplicate.eml'
    shutil.copyfile(original, duplicate)
    message(tmp_path / 'two.eml', day=2, identifier='second')
    assemble = workflow._assemble_and_audit
    def mutate(*args):
        assemble(*args)
        message(duplicate, day=3, identifier='third')
    monkeypatch.setattr(workflow, '_assemble_and_audit', mutate)
    with pytest.raises(RuntimeError, match='Source changed during generation'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before
