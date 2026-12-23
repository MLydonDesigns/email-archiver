# SPDX-License-Identifier: AGPL-3.0-only
"""The provenance snapshot must contain executable implementation and effective settings."""
import json
import subprocess
import sys
from pathlib import Path

import email_archiver as archive
from archiver import workflow
from archiver import config

from .helpers import build, manifest, message


def test_release_version_matches_package_metadata():
    metadata = (Path(__file__).resolve().parents[1] / 'pyproject.toml').read_text(encoding='utf-8')
    assert 'version = "0.0.0"' in metadata
    assert config.CONVERTER_VERSION == '0.0.0'
    assert config.ARCHIVE_VERSION == '8.0'
    assert config.LAYOUT_VERSION == 2


def test_snapshot_contains_package_and_effective_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, 'SHOW_PROGRESS', False)
    monkeypatch.setattr(archive, 'SENDER_ALIASES', {'alice@example.test': 'ExampleAlias'})
    message(tmp_path / 'one.eml')
    root = build(tmp_path, mode='individual')
    verification = root / archive.SUPPORT_DIR / 'Verification'
    expected = {p.name for p in Path(workflow.__file__).parent.glob('*.py')}
    assert {p.name for p in (verification / 'archiver').glob('*.py')} == expected
    effective = json.loads((verification / 'effective_config.json').read_text())
    assert effective['MODE'] == 'individual'
    assert effective['COMPILE_PDFS'] is False
    assert effective['CREATE_MASTER_PDF'] is False
    assert effective['SENDER_ALIASES'] == {'alice@example.test': 'ExampleAlias'}
    assert effective['ARCHIVE_VERSION'] == '8.0'
    assert effective['CONVERTER_VERSION'] == '0.0.0'
    environment = json.loads((verification / 'runtime_environment.json').read_text())
    assert environment['converter_version'] == '0.0.0'
    assert environment['archive_version'] == '8.0'
    assert environment['layout_version'] == 2
    complete_records = verification.parent / 'Complete Records'
    assert any('Utility Version' in tex.read_text(encoding='utf-8') and '0.0.0' in tex.read_text(encoding='utf-8')
               for tex in complete_records.rglob('*.tex'))
    assert environment['dependencies']['pypdf']
    assert environment['python']
    assert manifest(root)['messages'][0]['sender_slug'] == 'ExampleAlias'
    # Disable bytecode writes so checking the saved code does not alter the archive.
    subprocess.run([sys.executable, '-B', '-c', 'import converter; assert callable(converter.build_archive)'],
                   cwd=verification, check=True)
    assert archive.verify_archive(root)


def test_invalid_sequence_pattern_has_actionable_error(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(archive, 'SEQUENCE_PATTERN', '[')
    message(tmp_path / 'one.eml')
    with pytest.raises(ValueError, match='Invalid SEQUENCE_PATTERN'):
        build(tmp_path)
    assert not list(tmp_path.glob('.v8-*'))


def test_private_alias_file(tmp_path):
    from archiver.config import _load_private_aliases
    import pytest

    path = tmp_path / 'local_config.json'
    assert _load_private_aliases(path) == {}
    path.write_text('{"alice@example.test": "ExampleAlias"}')
    assert _load_private_aliases(path) == {'alice@example.test': 'ExampleAlias'}
    path.write_text('[]')
    with pytest.raises(ValueError, match='mapping email addresses'):
        _load_private_aliases(path)
