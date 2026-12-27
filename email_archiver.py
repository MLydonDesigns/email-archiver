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
    parser.add_argument('--historical-policy', choices=('legacy', 'outlook-v1'),
                        help='Historical interpretation policy for this build')
    timezone = parser.add_mutually_exclusive_group()
    timezone.add_argument('--historical-timezone', metavar='IANA_ZONE',
                          help='Reviewed timezone for naive historical dates under outlook-v1')
    timezone.add_argument('--no-historical-timezone', action='store_true',
                          help='Clear a timezone loaded from configuration')
    args = parser.parse_args()
    if args.verify and args.input:
        parser.error('Choose input or --verify')
    verifying = args.verify is not None or (args.input is None and config.VERIFY_EXISTING is not None)
    if verifying and (args.historical_policy is not None or args.historical_timezone is not None
                      or args.no_historical_timezone):
        parser.error('Historical settings apply to builds; verification uses archived settings')
    try:
        if verifying:
            verify_archive(args.verify or config.VERIFY_EXISTING)
        else:
            if args.historical_policy is not None:
                config.HISTORICAL_EQUIVALENCE_POLICY = args.historical_policy
            if args.historical_timezone is not None:
                config.HISTORICAL_TIMEZONE = args.historical_timezone
            elif args.no_historical_timezone:
                config.HISTORICAL_TIMEZONE = None
            build_archive(args.input, authorize_config_rebuild=args.authorize_config_rebuild,
                          rebuild_unchanged=args.rebuild_unchanged)
    except (OSError, ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
