# SPDX-License-Identifier: AGPL-3.0-only
"""Coordinate a single master-only build and its verified publication transaction."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
from uuid import uuid4

from tqdm.auto import tqdm

from . import config
from .common import progress, sha_file, utc_now
from .documentary import prepare_documents
from .metadata import check_order, filename_metadata
from .mime import load_message
from .models import MessageRow
from .storage import (ArchiveSource, ArchiveVersion, check_source_file, collect_sources,
                      create_archive_folders, file_manifest, previous_archive,
                      publish_archive, source_paths, verify_archive, write_json)
from .typst_rendering.compiler import TypstCompiler, template_fingerprint
from .typst_rendering.fonts import FontLock, load_font_lock
from .typst_rendering.lineage import MASTER_CONTRACT_VERSION
from .typst_rendering.pipeline import TEMPLATES
from .typst_rendering.publication import install_master


@dataclass(frozen=True)
class BuildOptions:
    """Invocation-level policy and the resource identities authorized for this build."""
    omit_verified_quotes: bool
    rebuild_unchanged: bool
    authorize_config_rebuild: bool
    font_fingerprint: str
    template_fingerprint: str


def build_archive(
    input_dir: Path | str | None = None,
    *,
    omit_verified_quotes: bool | None = None,
    rebuild_unchanged: bool | None = None,
    authorize_config_rebuild: bool | None = None,
) -> Path:
    """Create or update the verified native master archive directly inside INPUT_DIR.

    Omitted options use current configuration. Original bytes are preserved;
    extracted attachments, one tagged master and its manifest are published.
    A failed stage is retained privately, and no previous archive is overwritten.
    Do not change global collection settings during a build.
    """
    config.validate()
    input_path = Path(config.INPUT_DIR if input_dir is None else input_dir).resolve()
    if not input_path.is_dir():
        raise ValueError(f'INPUT_DIR must be an existing folder: {input_path}')
    final_root = input_path / 'outputs'
    font_lock = load_font_lock(config.TYPST_FONT_DIR)
    if font_lock.directory.is_relative_to(input_path):
        raise ValueError('Keep the reviewed font set outside INPUT_DIR')
    options = BuildOptions(
        omit_verified_quotes=config.OMIT_VERIFIED_QUOTES if omit_verified_quotes is None else omit_verified_quotes,
        rebuild_unchanged=config.REBUILD_UNCHANGED if rebuild_unchanged is None else rebuild_unchanged,
        authorize_config_rebuild=config.AUTHORIZE_CONFIG_REBUILD if authorize_config_rebuild is None else authorize_config_rebuild,
        font_fingerprint=font_lock.fingerprint,
        template_fingerprint=template_fingerprint(TEMPLATES),
    )
    for name in ('omit_verified_quotes', 'rebuild_unchanged', 'authorize_config_rebuild'):
        if type(getattr(options, name)) is not bool:
            raise ValueError(f'{name} must be a boolean')
    effective = _effective_options(options)
    previous = previous_archive(final_root)
    fingerprints: dict[Path, str] = {}
    sources = collect_sources(input_path, previous, fingerprints=fingerprints)
    if previous and not _update_required(previous, sources, fingerprints, effective, options):
        _recheck_sources(input_path, fingerprints)
        tqdm.write(f'No new emails. Verified {len(previous.messages)} messages and left {final_root} unchanged.')
        return final_root
    _check_filenames(sources)
    # Detect an installation in the wrong interpreter before copying private
    # mail or creating an incomplete staging directory.
    TypstCompiler(timeout=config.COMPILE_TIMEOUT_SECONDS, font_dirs=(font_lock.directory,)).environment()
    stamp = utc_now()
    manifest = _new_manifest(stamp, options, effective, sources, previous)
    root = _create_staging(input_path)
    rows: list[MessageRow] = []
    try:
        _preserve_sources(root, input_path, sources, stamp, rows)
        manifest['warnings'].extend(check_order(rows))
        prepare_documents(root, rows, omit_verified_quotes=options.omit_verified_quotes)
        _summarize_rows(manifest, rows)
        install_master(root, rows, manifest, font_lock,
                       expected_template_fingerprint=options.template_fingerprint)
        manifest['status'] = _completion_status(manifest, rows)
        _seal_manifest(root, manifest, rows)
        verify_archive(root)
        _recheck_sources(input_path, fingerprints)
        publish_archive(root, final_root, previous)
    except (Exception, KeyboardInterrupt) as exc:
        # This outer failure boundary preserves the primary exception. The
        # staging manifest is deliberately incomplete and cannot be published.
        manifest['status'] = 'incomplete'
        manifest['error'] = f'{type(exc).__name__}: {exc}'
        if root.exists():
            print(f'Archive generation failed; incomplete staging retained at {root}', file=sys.stderr)
            try:
                _seal_manifest(root, manifest, rows)
            except Exception as diagnostic_error:
                print(f'Could not save staging diagnostics at {root}: {diagnostic_error}', file=sys.stderr)
        else:
            print(f'Publication state requires inspection: check {final_root} and predecessor backup.', file=sys.stderr)
        raise
    tqdm.write(f'Archive created: {final_root}')
    return final_root


def _update_required(previous: ArchiveVersion, sources: list[ArchiveSource], fingerprints: dict[Path, str],
                     effective: dict, options: BuildOptions) -> bool:
    """Decide whether a verified predecessor needs rebuilding; enforce authorization."""
    changes = _configuration_changes(previous, effective, sources)
    old_count = len(previous.messages)
    if changes and not (options.rebuild_unchanged or options.authorize_config_rebuild):
        raise ConfigurationConflict(
            f'Update blocked: {old_count} previously archived source records; '
            f'{len(fingerprints)} discovered source emails; {len(sources) - old_count} new; '
            f'{old_count} unchanged; {len(fingerprints) - len(sources)} duplicate exports. '
            'Existing sources: none modified or missing.\n'
            'Output-affecting settings require authorization because rebuilding could change archived output: '
            + ', '.join(changes) + '.\n'
            'Review these settings, then set AUTHORIZE_CONFIG_REBUILD=True to authorize the rebuild '
            '(REBUILD_UNCHANGED=True also authorizes it).')
    if changes:
        tqdm.write('Authorized configuration changes: ' + ', '.join(changes))
    return bool(changes or options.rebuild_unchanged or len(sources) != old_count)


def _recheck_sources(input_dir: Path, fingerprints: dict[Path, str]) -> None:
    """Recheck every discovered input, including skipped duplicate exports."""
    if set(source_paths(input_dir)) != fingerprints.keys():
        raise RuntimeError('Source inventory changed during generation; retry the update.')
    for path, digest in fingerprints.items():
        check_source_file(path)
        if sha_file(path) != digest:
            raise RuntimeError(f'Source changed during generation: {path}')


def _check_filenames(sources: list[ArchiveSource]) -> None:
    """Reject case-insensitive collisions before creating a staging folder."""
    # Preflight case-insensitive stems before creating any output.
    planned = {}
    for source in progress(sources, desc='Checking filenames', unit='email'):
        stem = filename_metadata(source.header, source.sequence)['slug']
        if stem.casefold() in planned:
            raise ValueError(f'Filename collision: {source.path.name} and {planned[stem.casefold()]}')
        planned[stem.casefold()] = source.path.name


def _create_staging(input_dir: Path) -> Path:
    """Create a unique staging directory with the input directory's inherited permissions."""
    # mkdir inherits the input folder's ACL on Windows. tempfile.mkdtemp()
    # applies a restrictive owner-only ACL that survives the final rename.
    for _ in range(10):
        root = input_dir / ('.archive-stage-' + uuid4().hex[:8])
        try:
            root.mkdir(exist_ok=False)
            break
        except FileExistsError:
            continue
    else:
        raise RuntimeError('Could not allocate a unique staging directory.')
    create_archive_folders(root)
    return root


def _new_manifest(stamp: str, options: BuildOptions, effective: dict, sources: list[ArchiveSource],
                  previous: ArchiveVersion | None) -> dict:
    """Capture build policy and predecessor identity before any documentary output."""
    manifest = {
        'schema_version': config.ARCHIVE_VERSION,
        'layout_version': config.LAYOUT_VERSION,
        'created_utc': stamp,
        'status': 'incomplete',
        'settings': {
            'renderer': 'typst',
            'filename_pattern': config.FILENAME_TEMPLATE,
            'filename_date_basis': 'Date header normalized to UTC; unknown dates sort last',
            'master_filename_date_basis': 'Latest valid source Date header in UTC; UnknownDate if absent',
            'master_subject_override': config.MASTER_SUBJECT_OVERRIDE,
            'historical_equivalence_policy': config.HISTORICAL_EQUIVALENCE_POLICY,
            'historical_timezone': config.HISTORICAL_TIMEZONE,
            'omit_verified_quotes': options.omit_verified_quotes,
            'typst_font_fingerprint': options.font_fingerprint,
            'typst_template_fingerprint': options.template_fingerprint,
        },
        'effective_config': effective,
        'messages': [],
        'warnings': [],
    }
    if previous:
        old_ids = {r['sequence'] for r in previous.messages}
        manifest['update'] = {'previous_archive': previous.backup.name,
                              'previous_manifest_sha256': previous.digest,
                              'added_sequences': [s.sequence for s in sources if s.sequence not in old_ids]}
        tqdm.write(f'Rebuilding {len(old_ids)} archived messages with {len(sources)-len(old_ids)} new emails.')
    return manifest


# Filesystem locations, progress, authorization and timeouts do not change the
# intended documentary output. Parser limits and reviewed resources do.
_NONSEMANTIC_SETTINGS = {'RECURSIVE', 'AUTHORIZE_CONFIG_REBUILD', 'SHOW_PROGRESS',
                         'REBUILD_UNCHANGED', 'COMPILE_TIMEOUT_SECONDS', 'CONVERTER_VERSION'}


def _effective_options(options: BuildOptions) -> dict:
    """Record JSON-safe policy values without machine-specific directory paths."""
    effective = config.effective_settings()
    for name in ('BASE_DIR', 'INPUT_DIR', 'TYPST_FONT_DIR', 'VERIFY_EXISTING'):
        effective.pop(name, None)
    effective.update(OMIT_VERIFIED_QUOTES=options.omit_verified_quotes,
                     REBUILD_UNCHANGED=options.rebuild_unchanged,
                     AUTHORIZE_CONFIG_REBUILD=options.authorize_config_rebuild,
                     RENDERER='typst', TYPST_RENDER_CONTRACT=MASTER_CONTRACT_VERSION,
                     TYPST_FONT_FINGERPRINT=options.font_fingerprint,
                     TYPST_TEMPLATE_FINGERPRINT=options.template_fingerprint)
    return effective


class ConfigurationConflict(ValueError):
    """An update needs a deliberate configuration rebuild authorization."""


def _configuration_changes(previous: ArchiveVersion, current: dict, sources: list[ArchiveSource]) -> list[str]:
    """List semantic changes; missing historical provenance requires authorization."""
    prior = previous.effective
    changes = []
    for name, value in current.items():
        if name in _NONSEMANTIC_SETTINGS:
            continue
        old_value = prior.get(name)
        recorded = name in prior
        if name == 'SENDER_ALIASES' and recorded:
            if not isinstance(old_value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in old_value.items()):
                changes.append(name + ' (historical value unverifiable)')
                continue
            old_aliases = {k.casefold(): v for k, v in old_value.items()}
            new_aliases = {k.casefold(): v for k, v in value.items()}
            if len(old_aliases) != len(old_value) or len(new_aliases) != len(value):
                changes.append(name + ' (mapping unverifiable)')
                continue
            if old_aliases == new_aliases:
                continue
            if sources is not None and all('sender_address' in row for row in previous.messages):
                addresses = {row['sender_address'].casefold() for row in previous.messages if isinstance(row['sender_address'], str)}
                addresses.update(meta['sender_address'].casefold() for source in sources[:len(previous.messages)]
                                 if isinstance((meta := filename_metadata(source.header, source.sequence))['sender_address'], str))
                if all(old_aliases.get(address) == new_aliases.get(address) for address in addresses):
                    continue
            changes.append(name + ' (changed)')
        elif not recorded or old_value != value:
            changes.append(name + (' (changed)' if recorded else ' (unrecorded)'))
    return changes

def _preserve_sources(root: Path, input_dir: Path, sources: list[ArchiveSource], stamp: str,
                      rows: list[MessageRow]) -> None:
    """Preserve originals and extracted payloads, rejecting an inventory race."""
    with progress(sources, desc='Preserving sources and attachments', unit='email') as bar:
        for source in bar:
            bar.set_postfix_str(f'Seq-{source.sequence}', refresh=False)
            row = load_message(source.sequence, source.path, root, stamp)
            if row['sha256'] != source.digest:
                raise RuntimeError(f'Source changed during generation: {source.path}')
            row['auto_numbered'] = source.auto_numbered
            row['source_relative_path'] = source.path.relative_to(input_dir).as_posix()
            rows.append(row)


def _summarize_rows(manifest: dict, rows: list[MessageRow]) -> None:
    """Record historical decision counts separately from the rendered checks."""
    decisions = [d for row in rows for d in row['quotation_decisions']]
    manifest['omission_count'] = sum(d['applied'] for d in decisions)
    manifest['retained_modified_count'] = sum(d['category'] == 'RetainedModified' for d in decisions)
    manifest['uncertain_count'] = sum(d['outcome'] == 'UNCERTAIN' for d in decisions)
    manifest['review_count'] = sum(d['review_required'] for d in decisions)
    tqdm.write(f"Processed {len(rows)} emails: {manifest['omission_count']} applied omissions, "
               f"{manifest['retained_modified_count']} retained modified, {manifest['uncertain_count']} uncertain, "
               f"{manifest['review_count']} historical decisions requiring review.")


def _completion_status(manifest: dict, rows: list[MessageRow]) -> str:
    """Distinguish verified completion from verified completion requiring human review."""
    review = (manifest['warnings'] or manifest['review_count'] or
              any(row['warnings'] or any(record['warnings'] for record in row['records']) for row in rows))
    return 'completed_with_warnings' if review else 'complete'


def _seal_manifest(root: Path, manifest: dict, rows: list[MessageRow]) -> None:
    """Serialize durable identities and hash every retained file; omit scratch pointers."""
    transient = {'msg', 'body', 'matchable', 'html_body', 'reading_html', 'reading_body'}
    manifest['messages'] = [{k: v for k, v in row.items() if not k.startswith('_') and k not in transient}
                            for row in rows]
    manifest['files'] = file_manifest(root)
    write_json(root / 'manifest.json', manifest)
