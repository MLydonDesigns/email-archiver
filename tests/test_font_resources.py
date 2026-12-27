# SPDX-License-Identifier: AGPL-3.0-only
"""Tests of packaged defaults and the maintainer's pinned archive boundary."""
from dataclasses import replace
import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from archiver.typst_rendering import fonts
from tools import prepare_font_resources as prepare


def archive_bytes(format, members):
    stream = io.BytesIO()
    if format == 'zip':
        with zipfile.ZipFile(stream, 'w') as archive:
            for name, data in members:
                archive.writestr(name, data)
    else:
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            for name, data in members:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


@pytest.mark.parametrize('format', ['tar', 'zip'])
def test_pinned_release_selection(format):
    payload = archive_bytes(format, [('upstream/font.ttf', b'font'), ('upstream/LICENSE', b'license'), ('../../unwanted', b'ignored')])
    release = prepare.Release('test', 'https://example.invalid', hashlib.sha256(payload).hexdigest(), ('font.ttf',), format)
    assert prepare.selected_files(release, payload) == {'font.ttf': b'font', 'LICENSE': b'license'}
    with pytest.raises(ValueError, match='hash mismatch'):
        prepare.selected_files(release, payload + b'x')
    with pytest.raises(ValueError, match='Missing'):
        prepare.selected_files(replace(release, fonts=('absent.ttf',)), payload)


def test_prepare_and_default_lock(tmp_path, monkeypatch):
    payload = archive_bytes('zip', [('upstream/font.ttf', b'font'), ('upstream/LICENSE', b'license')])
    release = prepare.Release('test', 'https://example.invalid', hashlib.sha256(payload).hexdigest(), ('font.ttf',), 'zip')
    monkeypatch.setattr(prepare, 'RELEASES', (release,))
    destination = tmp_path / 'font_resources'
    prepare.prepare(destination, fetch=lambda _: payload)
    monkeypatch.setattr(fonts, '__file__', str(tmp_path / 'fonts.py'))
    assert fonts.load_font_lock().directory == destination
    assert (destination / 'test-LICENSE.txt').read_bytes() == b'license'
    assert json.loads((destination / 'upstream-sources.json').read_text())[0]['sha256'] == release.sha256
    with pytest.raises(FileExistsError):
        prepare.prepare(destination, fetch=lambda _: payload)
    (destination / 'font.ttf').write_bytes(b'changed')
    with pytest.raises(ValueError, match='does not match'):
        fonts.load_font_lock()


def test_missing_package_resources_fail_without_system_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(fonts, '__file__', str(tmp_path / 'fonts.py'))
    with pytest.raises(ValueError, match='Packaged font resources are missing'):
        fonts.load_font_lock()
