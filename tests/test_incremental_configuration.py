"""Synthetic end-to-end coverage for incremental configuration decisions."""
import json
import shutil

import pytest

from archiver import config
from archiver.common import sha_file
from .helpers import retained_view, build, manifest, message

from archiver.storage import verify_archive
from importlib.util import find_spec
pytestmark = pytest.mark.usefixtures("mechanical_rendering")


def test_equivalent_alias_and_discovery_change_allow_increment(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'ALICE@example.test': 'Alice'})
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'Alice'})
    monkeypatch.setattr(config, 'RECURSIVE', True)
    message(tmp_path / 'two.eml', day=2, identifier='second')
    assert build(tmp_path) == root
    assert verify_archive(root)


@pytest.mark.parametrize('count', [1, 3])
def test_additions_and_repeat(tmp_path, count):
    message(tmp_path / 'first.eml', day=5)
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    for n in range(count):
        message(tmp_path / f'new{n}.eml', day=n + 1, identifier=f'new{n}')
    build(tmp_path)
    rows = manifest(root)['messages']
    assert next(row for row in rows if row['filename'] == 'first.eml')['sequence'] == '00'
    assert rows[0]['filename'] == 'new0.eml'
    assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == before
    updated = (root / 'manifest.json').read_bytes()
    build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == updated
    assert verify_archive(root)


def test_private_alias_migration_and_irrelevant_alias(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'Alice', 'unused@example.test': 'Old'})
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    private = tmp_path / 'local_config.json'
    private.write_text(json.dumps({'SENDER_ALIASES': {'unused@example.test': 'New', 'ALICE@example.test': 'Alice'}}))
    monkeypatch.setattr(config, 'SENDER_ALIASES', config._load_private_settings(private)['SENDER_ALIASES'])
    message(tmp_path / 'two.eml', day=2, identifier='second')
    build(tmp_path)
    assert verify_archive(root)


@pytest.mark.parametrize('new', [False, True])
def test_recursive_discovery(tmp_path, monkeypatch, new):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    if new:
        sub = tmp_path / 'sub'
        sub.mkdir()
        message(sub / 'two.eml', day=2, identifier='second')
    monkeypatch.setattr(config, 'RECURSIVE', True)
    build(tmp_path)
    assert len(manifest(root)['messages']) == 1 + new
    if not new:
        assert (root / 'manifest.json').read_bytes() == before
    assert verify_archive(root)


def test_conflict_diagnostics_and_authorization(tmp_path, monkeypatch):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    shutil.copyfile(tmp_path / 'one.eml', tmp_path / 'duplicate.eml')
    message(tmp_path / 'two.eml', day=2, identifier='second')
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'Changed'})
    with pytest.raises(ValueError, match=r'SENDER_ALIASES \(changed\)') as error:
        build(tmp_path)
    assert '1 previously archived' in str(error.value)
    assert '3 discovered' in str(error.value)
    assert '1 duplicate' in str(error.value)
    assert 'alice@example.test' not in str(error.value)
    assert (root / 'manifest.json').read_bytes() == before
    build(tmp_path, authorize_config_rebuild=True)
    assert (tmp_path / 'outputs-0001' / 'manifest.json').read_bytes() == before
    assert verify_archive(root)


def test_missing_historical_provenance(tmp_path):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    data = manifest(root)
    data['effective_config'].pop('SENDER_SLUG_MAX')
    (root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8')
    before = (root / 'manifest.json').read_bytes()
    with pytest.raises(ValueError, match=r'SENDER_SLUG_MAX \(unrecorded\)'):
        build(tmp_path)
    assert (root / 'manifest.json').read_bytes() == before
    build(tmp_path, authorize_config_rebuild=True)
    assert verify_archive(root)

def test_missing_alias_provenance_needs_authorization(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'Alice'})
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    data = manifest(root)
    data['effective_config'].pop('SENDER_ALIASES')
    (root / 'manifest.json').write_text(json.dumps(data), encoding='utf-8')
    message(tmp_path / 'two.eml', day=2, identifier='second')
    with pytest.raises(ValueError, match='SENDER_ALIASES'):
        build(tmp_path)
    build(tmp_path, authorize_config_rebuild=True)
    assert verify_archive(root)

@pytest.mark.parametrize('missing', [False, True])
def test_source_integrity_blocks_authorized_rebuild(tmp_path, missing):
    source = message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    if missing:
        source.unlink()
    else:
        source.write_bytes(b'modified')
    with pytest.raises(ValueError, match='source (missing|changed)'):
        build(tmp_path, authorize_config_rebuild=True)
    assert (root / 'manifest.json').read_bytes() == before
    assert not list(tmp_path.glob('outputs-*'))


def test_authorization_alone_does_not_force_rebuild(tmp_path):
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    before = (root / 'manifest.json').read_bytes()
    build(tmp_path, authorize_config_rebuild=True)
    assert (root / 'manifest.json').read_bytes() == before
    assert not list(tmp_path.glob('outputs-*'))
