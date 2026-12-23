# SPDX-License-Identifier: AGPL-3.0-only
"""Regression tests for conservative decisions and publication failure paths."""
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

import pytest
import email_archiver as archive

from .helpers import build, chain, decision, manifest, message


def test_recursive_discovery(tmp_path, monkeypatch):
    message(tmp_path / 'root.eml')
    for name in ('nested', 'outputs-0001', '.v8-abcd', '.email-archive-v8-publish', 'other_archive'):
        folder = tmp_path / name
        folder.mkdir()
        message(folder / 'nested.eml')
    (tmp_path / 'other_archive' / 'manifest.json').write_text('{}')
    assert archive.source_paths(tmp_path) == [tmp_path / 'root.eml']
    monkeypatch.setattr(archive, 'RECURSIVE', True)
    assert archive.source_paths(tmp_path) == [tmp_path / 'nested' / 'nested.eml', tmp_path / 'root.eml']


def test_filename_collision_preflight(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    message(tmp_path / 'two.eml', identifier='second')
    monkeypatch.setattr(archive, 'FILENAME_TEMPLATE', '{subject}')
    with pytest.raises(ValueError, match='Filename collision'):
        build(tmp_path)
    assert not list(tmp_path.glob('.v8-*'))


def test_alias_and_date(tmp_path, monkeypatch):
    path = message(tmp_path / 'one.eml')
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    msg.replace_header('Date', '1 Jan 2025 23:30:00 -0500')
    monkeypatch.setattr(archive, 'SENDER_ALIASES', {'ALICE@example.test': 'ExampleAlias'})
    naming = archive.filename_metadata(msg, '05')
    assert naming['sender_slug'] == 'ExampleAlias'
    assert naming['filename_date'] == '2025-01-02'
    assert naming['filename_time'] == '04-30-00Z'
    msg.replace_header('Date', '1 Jan 2025 23:30:00 -0000')
    assert archive.get_date(msg) is None
    monkeypatch.setattr(archive, 'NUMERIC_DATE_ORDER', None)
    assert archive.parse_stamp('01/02/2025 10:00') is None


def test_manual_omission_and_preservation_precedence(tmp_path, monkeypatch):
    chain(tmp_path, 'Edited statement.')
    root = build(tmp_path)
    original = decision(root)
    assert original['outcome'] == 'MODIFIED' and not original['applied']
    segment = original['segment_id']
    monkeypatch.setattr(archive, 'MANUAL_OMIT_SEGMENTS', {segment})
    build(tmp_path, rebuild_unchanged=True)
    reviewed = decision(root)
    assert reviewed['manual_override'] == 'omit' and reviewed['applied'] and not reviewed['verified']
    monkeypatch.setattr(archive, 'PRESERVE_SEGMENTS', {segment})
    build(tmp_path, rebuild_unchanged=True)
    retained = decision(root)
    assert retained['manual_override'] == 'preserve' and not retained['applied']
    monkeypatch.setattr(archive, 'PRESERVE_SEGMENTS', set())
    build(tmp_path, rebuild_unchanged=True, omit_verified_quotes=False)
    assert not decision(root)['applied']


def test_partial_quote_cannot_be_manually_omitted(tmp_path, monkeypatch):
    chain(tmp_path, 'Original')
    root = build(tmp_path)
    original = decision(root)
    assert original['outcome'] == 'UNCERTAIN'
    monkeypatch.setattr(archive, 'MANUAL_OMIT_SEGMENTS', {original['segment_id']})
    build(tmp_path, rebuild_unchanged=True)
    assert not decision(root)['applied']


@pytest.mark.parametrize('conflicting', [False, True])
def test_html_alternative_evidence(tmp_path, conflicting):
    chain(tmp_path)
    for filename, html in (
        ('one.eml', '<p>Original statement.</p>'),
        ('two.eml', '<p>Reply.</p><p>On Wed, Jan 1, 2025 at 12:00 PM Alice Example &lt;alice@example.test&gt; wrote:</p><blockquote><p>' + ('Different statement.' if conflicting else 'Original statement.') + '</p></blockquote>'),
    ):
        path = tmp_path / filename
        msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        msg.add_alternative(html, subtype='html')
        path.write_bytes(msg.as_bytes())
    root = build(tmp_path)
    row = manifest(root)['messages'][1]
    assert row['retained_html_path']
    result = decision(root)
    assert result['applied'] is (not conflicting)
    html = (root / row['retained_html_path']).read_text()
    if conflicting:
        assert 'Different statement.' in html
    else:
        assert 'Original statement.' not in html


def test_embedded_email_and_inline_payloads(tmp_path):
    path = message(tmp_path / 'one.eml')
    msg = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    msg.add_alternative('<p>Original statement.</p><img src="cid:local-image" alt="diagram">', subtype='html')
    msg.get_payload()[-1].add_related(b'inline payload', maintype='image', subtype='png', cid='<local-image>')
    embedded = EmailMessage()
    embedded['Subject'] = 'Embedded example'
    embedded.set_content('Attached correspondence.')
    msg.add_attachment(embedded)
    path.write_bytes(msg.as_bytes())
    root = build(tmp_path)
    row = manifest(root)['messages'][0]
    assert len(row['records']) == 2
    assert row['records'][0]['record_representation'] == 'original EML bytes'
    assert 'reserialized embedded message' in row['records'][1]['record_representation']
    assert any((root / item['archive_path']).read_bytes() == b'inline payload' for item in row['attachments'])
    assert (root / row['original_path']).read_bytes() == path.read_bytes()
    assert archive.verify_archive(root)


def test_security_guards(tmp_path, monkeypatch):
    assert archive.safe_name('../../CON') == 'attachment'
    assert archive.safe_name('../../photo.png') == 'photo.png'
    assert archive.safe_href('javascript:alert(1)') is None
    assert archive.safe_href('file:///etc/passwd') is None
    assert r'\textbackslash{}' in archive.archive_escape(r'\input{private}')
    monkeypatch.setattr(archive, 'MAX_DOM_DEPTH', 2)
    with pytest.raises(ValueError, match='HTML exceeds'):
        archive.html_document('<div><div><div>deep</div></div></div>')


def test_rollback_on_failed_promotion(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    current = build(tmp_path)
    saved = (current / 'manifest.json').read_bytes()
    message(tmp_path / 'two.eml', day=2, identifier='second')
    real_rename = Path.rename

    def fail_promotion(path, destination):
        if path.name.startswith('.v8-') and destination == current:
            raise OSError('synthetic promotion failure')
        return real_rename(path, destination)

    monkeypatch.setattr(Path, 'rename', fail_promotion)
    with pytest.raises(OSError, match='synthetic promotion failure'):
        build(tmp_path)
    assert (current / 'manifest.json').read_bytes() == saved
    assert archive.verify_archive(current)
    assert not (tmp_path / 'outputs-0001').exists()
    assert not (tmp_path / '.email-archive-v8-publish').exists()
    assert len(list(tmp_path.glob('.v8-*'))) == 1


def test_refuses_unrelated_output(tmp_path):
    message(tmp_path / 'one.eml')
    output = tmp_path / 'outputs'
    output.mkdir()
    unrelated = output / 'do-not-touch.txt'
    unrelated.write_text('unrelated')
    with pytest.raises(FileExistsError, match='Existing files left intact'):
        build(tmp_path)
    assert unrelated.read_text() == 'unrelated'
