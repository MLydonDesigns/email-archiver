# SPDX-License-Identifier: AGPL-3.0-only
"""Maintainer-only preparation of pinned, redistributable application fonts.

Run once before committing resources or building a distribution. Never called
by the renderer or by ordinary installation of a prepared package.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import tarfile
from tempfile import TemporaryDirectory
from urllib.request import urlopen
import zipfile


@dataclass(frozen=True)
class Release:
    """Pinned upstream archive identity, required font variants and archive format."""
    name: str
    url: str
    sha256: str
    fonts: tuple[str, ...]
    format: str


def variants(families: tuple[str, ...], styles: tuple[str, ...]) -> tuple[str, ...]:
    """Enumerate the exact required family and style filenames."""
    return tuple(family + style + '.ttf' for family in families for style in styles)


RELEASES = (
    Release('Liberation-2.1.5',
            'https://github.com/liberationfonts/liberation-fonts/files/7261482/liberation-fonts-ttf-2.1.5.tar.gz',
            '7191c669bf38899f73a2094ed00f7b800553364f90e2637010a69c0e268f25d0',
            variants(('LiberationSerif', 'LiberationSans'), ('-Regular', '-Bold', '-Italic', '-BoldItalic')), 'tar'),
    Release('DejaVu-2.37',
            'https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.zip',
            '7576310b219e04159d35ff61dd4a4ec4cdba4f35c00e002a136f00e96a908b0a',
            variants(('DejaVuSans', 'DejaVuSansMono'), ('', '-Bold', '-Oblique', '-BoldOblique')), 'zip'),
)
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


def download(release: Release) -> bytes:
    """Read a bounded upstream response; archive identity is checked before member extraction."""
    with urlopen(release.url, timeout=60) as response:
        return response.read(MAX_DOWNLOAD_BYTES + 1)


def selected_files(release: Release, payload: bytes) -> dict[str, bytes]:
    """Verify release bytes and extract only the named fonts and redistribution license."""
    if len(payload) > MAX_DOWNLOAD_BYTES or hashlib.sha256(payload).hexdigest() != release.sha256:
        raise ValueError(f'Upstream archive hash mismatch: {release.name}')
    required = set(release.fonts) | {'LICENSE'}
    files = {}

    def add(name: str, read) -> None:
        """Read one required regular member and reject duplicate names."""
        leaf = PurePosixPath(name).name
        if leaf not in required:
            return
        if leaf in files:
            raise ValueError(f'Duplicate release member: {leaf}')
        files[leaf] = read()

    # Read named regular files only; never extract paths or links supplied by an archive.
    if release.format == 'tar':
        with tarfile.open(fileobj=io.BytesIO(payload), mode='r:*') as archive:
            for member in archive:
                if member.isfile():
                    add(member.name, lambda: archive.extractfile(member).read())
    else:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            for member in archive.infolist():
                if not member.is_dir() and (member.external_attr >> 16) & 0o170000 != 0o120000:
                    add(member.filename, lambda: archive.read(member))
    if set(files) != required or any(not value for value in files.values()):
        raise ValueError(f'Missing or empty required release members: {release.name}')
    return files


def prepare(destination: Path, *, fetch=download) -> None:
    """Build a complete reviewed resource directory privately before promoting it into the checkout."""
    if destination.exists():
        raise FileExistsError(f'Resource directory already exists: {destination}. Review it before replacing.')
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as temporary:
        staging = Path(temporary) / 'resources'
        staging.mkdir()
        hashes = {}
        sources = []
        for release in RELEASES:
            files = selected_files(release, fetch(release))
            sources.append({'release': release.name, 'url': release.url, 'sha256': release.sha256})
            for name, payload in files.items():
                filename = f'{release.name}-LICENSE.txt' if name == 'LICENSE' else name
                (staging / filename).write_bytes(payload)
                if name != 'LICENSE':
                    hashes[name] = hashlib.sha256(payload).hexdigest()
        (staging / 'font-lock.json').write_text(json.dumps({'version': 1, 'files': hashes}, indent=2) + '\n', encoding='utf-8')
        (staging / 'upstream-sources.json').write_text(json.dumps(sources, indent=2) + '\n', encoding='utf-8')
        staging.rename(destination)


if __name__ == '__main__':
    root = Path(__file__).resolve().parent.parent
    destination = root / 'archiver' / 'typst_rendering' / 'font_resources'
    prepare(destination)
    print(f'Prepared locked application resources in {destination}. Review licenses and stage the resources before release.')
