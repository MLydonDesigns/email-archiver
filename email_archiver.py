#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Command-line entry point for local correspondence archiving."""
import argparse
import sys
from pathlib import Path

from archiver import config
from archiver.storage import verify_archive
from archiver.workflow import build_archive


def main() -> int:
    """Translate expected build/verification errors into an actionable CLI exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', nargs='?', type=Path, help='Directory containing original EML files')
    parser.add_argument('--verify', type=Path, help='Verify an existing production archive')
    parser.add_argument('--authorize-config-rebuild', action='store_true', default=None)
    parser.add_argument('--rebuild-unchanged', action='store_true', default=None)
    args = parser.parse_args()
    if args.verify and args.input:
        parser.error('Choose input or --verify')
    try:
        if args.verify or (args.input is None and config.VERIFY_EXISTING is not None):
            verify_archive(args.verify or config.VERIFY_EXISTING)
        else:
            build_archive(args.input, authorize_config_rebuild=args.authorize_config_rebuild,
                          rebuild_unchanged=args.rebuild_unchanged)
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
