# SPDX-License-Identifier: AGPL-3.0-only
"""Prepare and install a reviewed, hash-locked wheelhouse for one target.

Preparation is explicitly online. Installation uses local wheels only. Run
both operations with the same Python minor version, OS, and architecture.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import sys

REQUIREMENTS = ('requirements.txt',)
LOCK = 'wheelhouse-lock.json'


def target() -> dict[str, object]:
    """Describe the Python and OS target for which binary wheels were downloaded."""
    return {'implementation': platform.python_implementation(), 'python': list(sys.version_info[:2]),
            'system': platform.system(), 'machine': platform.machine()}


def hashes(directory: Path) -> dict[str, str]:
    """Inventory regular wheelhouse members without following external links."""
    files = {}
    for path in sorted(directory.iterdir()):
        if path.name == LOCK:
            continue
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            raise ValueError('Wheelhouse must contain only regular local files')
        if path.name not in REQUIREMENTS and path.suffix != '.whl':
            raise ValueError('Unexpected wheelhouse artifact: ' + path.name)
        with path.open('rb') as stream:
            files[path.name] = _hash(stream)
    if not set(REQUIREMENTS).issubset(files) or not any(n.endswith('.whl') for n in files):
        raise ValueError('Wheelhouse requires the runtime requirements file and at least one wheel')
    return files


def _hash(stream) -> str:
    """Fingerprint an open file in bounded chunks."""
    checksum = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        checksum.update(chunk)
    return checksum.hexdigest()


def prepare(directory: Path, repo: Path) -> None:
    """Download target-compatible dependencies and build the application wheel in a new directory."""
    directory = directory.absolute()
    if directory.resolve() != directory:
        raise ValueError('Wheelhouse path must not traverse links')
    # A prepared application wheel must be included alongside its dependencies.
    resources = repo / 'archiver' / 'typst_rendering' / 'font_resources'
    if not (resources / 'font-lock.json').is_file():
        raise ValueError('Prepare application font resources before building the wheelhouse')
    directory.mkdir(parents=True, exist_ok=False)
    for name in REQUIREMENTS:
        shutil.copyfile(repo / name, directory / name)
    subprocess.run([sys.executable, '-m', 'pip', 'download', '--only-binary=:all:', '--dest', str(directory),
                    '-r', str(directory / 'requirements.txt')], check=True)
    subprocess.run([sys.executable, '-m', 'pip', 'wheel', '--no-deps', '--wheel-dir', str(directory),
                    str(repo)], check=True)
    (directory / LOCK).write_text(json.dumps({'version': 1, 'target': target(), 'files': hashes(directory)}, indent=2), encoding='utf-8')


def verify(directory: Path) -> None:
    """Check target compatibility and exact artifact hashes before offline installation."""
    directory = directory.absolute()
    lock_path = directory / LOCK
    if directory.resolve() != directory or not lock_path.is_file() or lock_path.is_symlink():
        raise ValueError('Missing or unsafe wheelhouse lock')
    lock = json.loads(lock_path.read_text(encoding='utf-8'))
    if lock != {'version': 1, 'target': target(), 'files': hashes(directory)}:
        raise ValueError('Wheelhouse target or artifact hashes differ from the lock')


def install(directory: Path) -> None:
    """Install only locked local wheels into an activated virtual environment."""
    directory = directory.absolute()
    verify(directory)
    if sys.prefix == sys.base_prefix:
        raise ValueError('Activate a dedicated virtual environment before installing')
    # Install the exact recorded wheels. No dependency resolution or index
    # lookup occurs; pip check verifies the installed dependency graph.
    wheels = sorted(str(p) for p in directory.glob('*.whl'))
    subprocess.run([sys.executable, '-m', 'pip', '--isolated', 'install', '--no-index', '--no-cache-dir',
                    '--no-deps', '--force-reinstall', *wheels], check=True)
    subprocess.run([sys.executable, '-m', 'pip', '--isolated', 'check'], check=True)


def main() -> None:
    """Dispatch the explicit prepare, verify or offline install operations."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=('prepare', 'verify', 'install'))
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    if args.operation == 'prepare':
        prepare(args.directory, Path(__file__).resolve().parent.parent)
    elif args.operation == 'verify':
        verify(args.directory)
    else:
        install(args.directory)
    print('Wheelhouse operation completed:', args.operation)


if __name__ == '__main__':
    main()
