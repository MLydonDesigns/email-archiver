# SPDX-License-Identifier: AGPL-3.0-only
"""Characterize archival contracts with synthetic messages only."""
import shutil

import pytest
from archiver import config
from .helpers import retained_view, build, manifest, message

from archiver.storage import collect_sources
from archiver.storage import verify_archive
from archiver.common import sha
from archiver.workflow import build_archive
from importlib.util import find_spec
pytestmark = pytest.mark.usefixtures("mechanical_rendering")


def test_inventory_and_sequence(tmp_path):
    message(tmp_path / 'mail_04.eml', day=3)
    message(tmp_path / 'later.eml', day=5, identifier='later')
    message(tmp_path / 'earlier.eml', day=2, identifier='earlier')
    sources = collect_sources(tmp_path, None)
    assert [(s.path.name, s.sequence) for s in sources] == [('mail_04.eml', '04'), ('earlier.eml', '05'), ('later.eml', '06')]
    message(tmp_path / '04.eml')
    with pytest.raises(ValueError, match='Duplicate sequence'):
        collect_sources(tmp_path, None)


def test_preservation_incremental_and_verification(tmp_path):
    first = message(tmp_path / 'first.eml', day=3, attachment=True)
    root = build(tmp_path)
    row = manifest(root)['messages'][0]
    assert (root / row['original_path']).read_bytes() == first.read_bytes()
    assert row['sha256'] == sha(first.read_bytes())
    assert (root / row['attachments'][0]['archive_path']).read_bytes() == b'\x00\xffpayload'
    old_manifest = (root / 'manifest.json').read_bytes()
    assert build(tmp_path) == root
    assert (root / 'manifest.json').read_bytes() == old_manifest
    shutil.copyfile(first, tmp_path / 'duplicate.eml')
    assert build(tmp_path) == root
    message(tmp_path / 'older.eml', day=1, identifier='older')
    build(tmp_path)
    assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == old_manifest
    assert [(r['sequence'], r['filename']) for r in manifest(root)['messages']] == [('01', 'older.eml'), ('00', 'first.eml')]
    assert any('stable sequence order differs' in w for w in manifest(root)['messages'][0]['warnings'])
    assert verify_archive(root)
    first.write_bytes(b'changed')
    with pytest.raises(ValueError, match='source changed'):
        build(tmp_path)
    first.unlink()
    with pytest.raises(ValueError, match='source missing'):
        build(tmp_path)
    (root / row['original_path']).write_bytes(b'corrupt')
    with pytest.raises(RuntimeError, match='Verification failed'):
        verify_archive(root)


def test_compact_archive(tmp_path):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    data = manifest(root)
    assert data['schema_version'] == '9.0' and data['layout_version'] == 3
    assert set(p.name for p in root.iterdir()) == {config.RAW_DIR, '01 - Attachments', 'manifest.json', data['master_pdf_path']}
    assert len(data['files']) == 2
    assert verify_archive(root)

def test_invalid_configuration_and_limits(tmp_path, monkeypatch):
    source = message(tmp_path / 'one.eml')
    with pytest.raises(ValueError, match='boolean'):
        build(tmp_path, omit_verified_quotes='invalid')
    monkeypatch.setattr(config, 'MAX_SOURCE_BYTES', source.stat().st_size - 1)
    with pytest.raises(ValueError, match='byte limit'):
        build(tmp_path)
    assert not (tmp_path / 'outputs').exists()


def test_conflicting_ids(tmp_path):
    message(tmp_path / 'one.eml')
    message(tmp_path / 'two.eml', body='Different bytes.')
    root = build(tmp_path)
    rows = manifest(root)['messages']
    assert len(rows) == 2
    assert all(r['graph_uncertain'] for r in rows)


@pytest.mark.parametrize('modified', [False, True])
def test_quote_policy(tmp_path, modified):
    message(tmp_path / 'one.eml')
    quote = 'Changed statement.' if modified else 'Original statement.'
    message(tmp_path / 'two.eml', day=2, identifier='second', reply='first', body=f'Reply.\n\nOn Wed, Jan 1, 2025 at 12:00 PM Alice Example <alice@example.test> wrote:\n> {quote}')
    root = build(tmp_path)
    row = manifest(root)['messages'][1]
    assert row['parent_sequence'] == '00'
    decisions = row['quotation_decisions']
    assert decisions
    assert decisions[0]['applied'] is (not modified)
    assert quote in retained_view(root, row, 'plain') if modified else quote not in retained_view(root, row, 'plain')


@pytest.mark.native
@pytest.mark.skipif(find_spec('typst') is None, reason='native Typst unavailable')
def test_compiled_master(tmp_path):
    message(tmp_path / 'one.eml')
    message(tmp_path / 'two.eml', day=2, identifier='second')
    root = build_archive(tmp_path)
    data = manifest(root)
    assert (root / data['master_pdf_path']).is_file()
    assert all(r['volume_start_page'] <= r['volume_end_page'] for r in data['messages'])
    assert verify_archive(root)
