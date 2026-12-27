# SPDX-License-Identifier: AGPL-3.0-only
"""Command-line boundary for the isolated production-package candidate renderer."""
import argparse
from pathlib import Path

from . import TypstCompiler, render_verified_archive
from .fonts import load_font_lock


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='New private directory outside the source archive')
    parser.add_argument('--font-dir', type=Path, action='append', default=[])
    parser.add_argument('--timeout', type=float, default=300)
    args = parser.parse_args()
    result = render_verified_archive(args.archive, args.output,
                                     compiler=TypstCompiler(timeout=args.timeout, font_dirs=tuple(load_font_lock(directory).directory for directory in args.font_dir) if args.font_dir else (load_font_lock().directory,)))
    print(f'Qualified candidate: {result.documents} documents, {result.master_pages} master pages, '
          f'{result.verified_omission_applications} verified omission applications.')
    print('No archive publication performed.')


if __name__ == '__main__':
    main()
