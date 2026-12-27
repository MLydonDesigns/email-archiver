# SPDX-License-Identifier: AGPL-3.0-only
"""The provenance snapshot must contain executable implementation and effective settings."""
import json
import subprocess
import sys
from pathlib import Path

from archiver import config
from archiver import workflow

from .helpers import retained_view, build, manifest, message

from archiver.storage import verify_archive
import pytest
from importlib.util import find_spec
pytestmark = pytest.mark.usefixtures("mechanical_rendering")


def test_release_version_matches_package_metadata():
    metadata = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text(encoding='utf-8')
    assert 'version = "0.1.0rc1"' in metadata
    assert config.CONVERTER_VERSION == '0.1.0rc1'
    assert config.ARCHIVE_VERSION == '9.0'
    assert config.LAYOUT_VERSION == 3


def test_manifest_records_effective_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(config, 'SENDER_ALIASES', {'alice@example.test': 'ExampleAlias'})
    message(tmp_path / 'one.eml')
    root = build(tmp_path)
    data = manifest(root)
    effective = data['effective_config']
    assert effective['SENDER_ALIASES'] == {'alice@example.test': 'ExampleAlias'}
    assert effective['ARCHIVE_VERSION'] == '9.0'
    assert effective['CONVERTER_VERSION'] == '0.1.0rc1'
    assert data['messages'][0]['sender_slug'] == 'ExampleAlias'
    assert data['renderer_artifacts']['environment']['fonts']
    assert verify_archive(root)

def test_invalid_sequence_pattern_has_actionable_error(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(config, 'SEQUENCE_PATTERN', '[')
    message(tmp_path / 'one.eml')
    with pytest.raises(ValueError, match='Invalid SEQUENCE_PATTERN'):
        build(tmp_path)
    assert not list(tmp_path.glob('.archive-stage-*'))


def test_private_alias_file(tmp_path):
    from archiver.config import _load_private_settings
    import pytest

    path = tmp_path / 'local_config.json'
    assert _load_private_settings(path).get('SENDER_ALIASES', {}) == {}
    path.write_text('{"alice@example.test": "ExampleAlias"}')
    assert _load_private_settings(path).get('SENDER_ALIASES', {}) == {'alice@example.test': 'ExampleAlias'}
    path.write_text('[]')
    with pytest.raises(ValueError, match='mapping email addresses'):
        _load_private_settings(path).get('SENDER_ALIASES', {})
