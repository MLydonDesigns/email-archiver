# SPDX-License-Identifier: AGPL-3.0-only
"""Packaged or explicitly overridden font inventory. No downloads or system fallback."""
from dataclasses import dataclass
from pathlib import Path
import argparse
import json
import shutil

from .lineage import digest, json_digest

FONT_SUFFIXES = {'.ttf', '.otf', '.ttc', '.otc'}
LOCK_NAME = 'font-lock.json'

@dataclass(frozen=True)
class FontLock:
    """Reviewed directory and exact per-file hashes used to authorize compilation."""
    directory: Path
    files: dict[str, str]

    @property
    def fingerprint(self) -> str:
        """Identify the locked file inventory independently of the machine-specific location."""
        return json_digest(self.files)


def inventory(directory: Path) -> dict[str, str]:
    """Hash local font files and reject links before trusting the directory."""
    files = {}
    for path in sorted(directory.rglob('*')):
        if path.is_symlink() or path.resolve() != path:
            raise ValueError('Font directory contains a link')
        if path.is_file() and path.suffix.lower() in FONT_SUFFIXES:
            files[path.relative_to(directory).as_posix()] = digest(path.read_bytes())
    if not files:
        raise ValueError('No local font files found')
    return files


def bundled_font_directory() -> Path:
    """Locate resources in a normal, unpacked source tree or pip installation."""
    root = Path(__file__).resolve().with_name('font_resources')
    if not root.is_dir():
        raise ValueError('Packaged font resources are missing; use a prepared distribution or run tools/prepare_font_resources.py in a developer checkout')
    return root


def load_font_lock(directory: str | Path | None = None) -> FontLock:
    """Check every reviewed font against the recorded inventory; never download at runtime."""
    root = bundled_font_directory() if directory is None else Path(directory).absolute()
    if root.resolve() != root or not root.is_dir():
        raise ValueError('Font directory must be a regular local directory')
    lock_path = root / LOCK_NAME
    if not lock_path.is_file() or lock_path.is_symlink():
        raise ValueError('Font lock is missing or linked')
    lock = json.loads(lock_path.read_text(encoding='utf-8'))
    if lock != {'version': 1, 'files': inventory(root)}:
        raise ValueError('Font lock does not match the current font inventory')
    return FontLock(root, lock['files'])



def copy_locked_fonts(lock: FontLock, destination: Path) -> FontLock:
    """Snapshot the exact user-supplied font bytes for one isolated build."""
    destination.mkdir(parents=True, exist_ok=False)
    for name, expected in lock.files.items():
        source = lock.directory / name
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        if digest(target.read_bytes()) != expected:
            raise ValueError('Font changed while copying the reviewed inventory')
    (destination / LOCK_NAME).write_text(json.dumps({'version': 1, 'files': lock.files}), encoding='utf-8')
    return load_font_lock(destination)

def main() -> None:
    """Create a new lock for an explicitly reviewed local override directory."""
    parser = argparse.ArgumentParser(description='Record hashes of a locally obtained, reviewed font set')
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    root = args.directory.absolute()
    if not root.is_dir() or root.resolve() != root:
        raise ValueError('Font directory must be a regular local directory')
    files = inventory(root)
    with (root / LOCK_NAME).open('x', encoding='utf-8') as stream:
        json.dump({'version': 1, 'files': files}, stream, indent=2)
    print('Font inventory locked. Retain the font licenses and exact files separately.')


if __name__ == '__main__':
    main()
