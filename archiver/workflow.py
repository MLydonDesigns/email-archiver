# SPDX-License-Identifier: AGPL-3.0-only
"""Coordinate staging, preservation, comparison, rendering, auditing and publication."""
from __future__ import annotations

from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
import platform
from pathlib import Path
from pypdf import PdfReader
from tqdm.auto import tqdm
import shutil
import sys
from dataclasses import dataclass, field, replace
from uuid import uuid4

from . import config
from .audit import write_audits
from .common import progress, sha_file, utc_now
from .decisions import evaluate_message_segments
from .evidence import prepare
from .metadata import check_order, filename_metadata
from .models import MessageRow, QuotationDecision
from .mime import load_message
from .relationships import build_relationship_graph
from .render import build_volume, master_filename, write_csv_index, write_individual
from .storage import (
    ArchiveSource, ArchiveVersion, check_source_file, collect_sources, create_archive_folders,
    file_manifest, previous_archive, publish_archive, publish_individual_pdf, source_paths,
    verify_archive, write_json,
)

def build_archive(
    input_dir: Path | str | None = None,
    output_dir: Path | str | None = None,
    *,
    mode: str | None = None,
    compile_pdfs: bool | None = None,
    create_master_pdf: bool | None = None,
    omit_verified_quotes: bool | None = None,
    rebuild_unchanged: bool | None = None,
    authorize_config_rebuild: bool | None = None,
    renderer: str | None = None,
) -> Path:
    """Build or update a collection, verifying staging before publication.

    Omitted options use the current configuration. Change settings before a build.
    Complete original bytes and MIME payloads are saved in all modes.
    Source artifacts depend on the selected renderer.
    On failure the staging directory may remain for diagnosis; a previously
    published archive remains available unless rollback itself fails.
    """
    # None means use the current setting, not the value at import time.
    options = BuildOptions(
        mode=config.MODE if mode is None else mode,
        compile_pdfs=config.COMPILE_PDFS if compile_pdfs is None else compile_pdfs,
        create_master_pdf=config.CREATE_MASTER_PDF if create_master_pdf is None else create_master_pdf,
        omit_verified_quotes=config.OMIT_VERIFIED_QUOTES if omit_verified_quotes is None else omit_verified_quotes,
        rebuild_unchanged=config.REBUILD_UNCHANGED if rebuild_unchanged is None else rebuild_unchanged,
        authorize_config_rebuild=config.AUTHORIZE_CONFIG_REBUILD if authorize_config_rebuild is None else authorize_config_rebuild,
        renderer=config.RENDERER if renderer is None else renderer,
    )
    input_dir, final_root = _validate_destination(
        config.INPUT_DIR if input_dir is None else input_dir, output_dir, options.mode,
    )
    for name in ('compile_pdfs', 'create_master_pdf', 'omit_verified_quotes', 'rebuild_unchanged', 'authorize_config_rebuild'):
        if type(getattr(options, name)) is not bool:
            raise ValueError(f'{name} must be a boolean')
    if options.renderer not in ('xelatex', 'typst'):
        raise ValueError('renderer must be xelatex or typst')
    if options.renderer == 'typst' and (options.mode != 'both' or not options.compile_pdfs or not options.make_master):
        raise ValueError('Typst integration requires both mode, compiled PDFs and a native master')
    font_lock = None
    if options.renderer == 'typst':
        from .typst_rendering.fonts import load_font_lock
        from .typst_rendering.compiler import template_fingerprint
        from .typst_rendering.pipeline import TEMPLATES
        font_lock = load_font_lock(config.TYPST_FONT_DIR)
        # Font provenance cannot point into source or output trees that are rotated.
        if font_lock.directory == input_dir or font_lock.directory.is_relative_to(input_dir):
            raise ValueError('Keep the reviewed font set outside INPUT_DIR')
        options = replace(options, font_fingerprint=font_lock.fingerprint,
                          template_fingerprint=template_fingerprint(TEMPLATES))
    previous = previous_archive(final_root)
    fingerprints: dict[Path, str] = {}
    sources = collect_sources(input_dir, previous, fingerprints=fingerprints)
    old_count = len(previous.messages) if previous else 0
    if previous:
        changes = _configuration_changes(previous, options, sources)
        if changes and not (options.rebuild_unchanged or options.authorize_config_rebuild):
            new_count = len(sources) - old_count
            duplicates = len(fingerprints) - len(sources)
            raise ConfigurationConflict(
                f'Update blocked: {old_count} previously archived source records; '
                f'{len(fingerprints)} discovered source emails; {new_count} new; '
                f'{old_count} unchanged; {duplicates} duplicate exports. '
                'Existing sources: none modified or missing.\n'
                'Output-affecting settings require authorization because rebuilding could change archived output: '
                + ', '.join(changes) + '.\n'
                'Review these settings, then set AUTHORIZE_CONFIG_REBUILD=True to authorize the rebuild '
                '(REBUILD_UNCHANGED=True also authorizes it).')
        if changes:
            tqdm.write('Authorized configuration changes: ' + ', '.join(changes))
    # A verified legacy layout needs one staged rebuild even if the message
    # set is unchanged. Subsequent unchanged runs return without rotating it.
    if previous and previous.layout == options.layout and len(sources) == old_count and not options.rebuild_unchanged and not (changes and options.authorize_config_rebuild):
        _recheck_sources(input_dir, fingerprints)
        tqdm.write(f'No new emails. Verified {old_count} messages and left {final_root} unchanged.')
        return final_root
    if options.renderer == 'xelatex' and options.compile_pdfs and not shutil.which('xelatex'):
        raise RuntimeError('Install XeLaTeX or set COMPILE_PDFS=False.')
    _check_filenames(sources)
    stamp = utc_now()
    root = _create_staging(input_dir)
    # Seal a verified, TeX-source-only preservation stage before native rendering.
    # No TeX executable is invoked on this pathway.
    preservation = replace(options, renderer='xelatex', compile_pdfs=False, create_master_pdf=False) if options.renderer == 'typst' else options
    manifest = _new_manifest(stamp, preservation, sources, previous)
    results = BuildResults()
    try:
        _snapshot_converter(root / config.SUPPORT_DIR / 'Verification', input_dir, preservation)
        _preserve_sources(root, input_dir, sources, stamp, preservation.compile_complete, results.rows)
        manifest['warnings'].extend(check_order(results.rows))
        _render_messages(root, results, preservation)
        _assemble_and_audit(root, results, manifest, stamp)
        _write_diagnostics(root, manifest, results, sources, previous, stamp)
        verify_archive(root)
        if options.renderer == 'typst':
            from .typst_rendering.publication import install_candidate
            assert font_lock is not None and options.template_fingerprint is not None
            install_candidate(root, results.rows, manifest, font_lock, stamp,
                              expected_template_fingerprint=options.template_fingerprint)
            manifest['settings'].update(renderer='typst', compile_pdfs=True, create_master_pdf=True,
                                        master_filename_template='{date}_{subject}_FullCorrespondence.pdf',
                                        master_filename_date_basis='Latest valid source Date header in UTC; UnknownDate if absent')
            manifest['layout_version'] = options.layout
            manifest['settings']['typst_font_fingerprint'] = options.font_fingerprint
            manifest['settings']['typst_template_fingerprint'] = options.template_fingerprint
            effective = _effective_options(options)
            # Store configuration in the manifest rather than a support tree.
            # Machine-specific paths are not required for future verification.
            for key in ('BASE_DIR', 'INPUT_DIR', 'OUTPUT_DIR', 'TYPST_FONT_DIR', 'VERIFY_EXISTING'):
                effective.pop(key, None)
            manifest['effective_config'] = effective
            _write_diagnostics(root, manifest, results, sources, previous, stamp)
            verify_archive(root)
        _recheck_sources(input_dir, fingerprints)
        publish_archive(root, final_root, previous)
    except (Exception, KeyboardInterrupt) as exc:
        manifest['status'] = 'incomplete'
        manifest['error'] = f'{type(exc).__name__}: {exc}'
        if root.exists():
            print(f'Archive generation failed; incomplete staging retained at {root}', file=sys.stderr)
        else:
            print(f'Publication state requires inspection: staging {root} no longer exists; check {final_root} and any predecessor backup.', file=sys.stderr)
        # A disk-full or permission failure can also prevent diagnostic writes.
        # Preserve the original exception; never publish either failure case.
        try:
            if root.exists():
                _write_diagnostics(root, manifest, results, sources, previous, stamp)
        except Exception as diagnostic_error:
            print(f'Could not save staging diagnostics at {root}: {diagnostic_error}', file=sys.stderr)
        raise
    tqdm.write(f'Archive created: {final_root}')
    return final_root


def _recheck_sources(input_dir: Path, fingerprints: dict[Path, str]) -> None:
    """Recheck every discovered input, including skipped duplicate exports."""
    if set(source_paths(input_dir)) != fingerprints.keys():
        raise RuntimeError('Source inventory changed during generation; retry the update.')
    for path, digest in fingerprints.items():
        check_source_file(path)
        if sha_file(path) != digest:
            raise RuntimeError(f'Source changed during generation: {path}')


@dataclass(frozen=True)
class BuildOptions:
    """The per-invocation rendering and update choices."""

    mode: str
    compile_pdfs: bool
    create_master_pdf: bool
    omit_verified_quotes: bool
    rebuild_unchanged: bool
    authorize_config_rebuild: bool = False
    renderer: str = 'xelatex'
    font_fingerprint: str | None = None
    template_fingerprint: str | None = None

    @property
    def layout(self) -> int:
        return config.TYPST_LAYOUT_VERSION if self.renderer == 'typst' else config.LAYOUT_VERSION

    @property
    def compile_complete(self) -> bool:
        return self.compile_pdfs and self.mode in {"full", "both"}

    @property
    def make_master(self) -> bool:
        return bool(self.create_master_pdf and self.compile_pdfs and self.mode != "full")


@dataclass
class BuildResults:
    """Accumulate records and decisions, including partial results after failure."""

    rows: list[MessageRow] = field(default_factory=list)
    decisions: list[QuotationDecision] = field(default_factory=list)

    def applied_omissions(self) -> list[QuotationDecision]:
        """Select applied decisions, including any later audit findings on them."""
        return [decision for decision in self.decisions if decision['applied']]


def _validate_destination(input_dir: Path | str, output_dir: Path | str | None, mode: str) -> tuple[Path, Path]:
    """Validate user settings and the required same-directory archive location."""
    config.validate(mode)
    input_dir = Path(input_dir).resolve()
    if not input_dir.is_dir():
        raise ValueError(f'INPUT_DIR must be an existing folder: {input_dir}')
    root = input_dir / 'outputs'
    if output_dir is not None and Path(output_dir).resolve() != root:
        raise ValueError('Output must be the outputs folder directly inside INPUT_DIR.')
    return input_dir, root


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
        root = input_dir / ('.v8-' + uuid4().hex[:8])
        try:
            root.mkdir(exist_ok=False)
            break
        except FileExistsError:
            continue
    else:
        raise RuntimeError('Could not allocate a unique staging directory.')
    create_archive_folders(root)
    return root


def _new_manifest(stamp: str, options: BuildOptions, sources: list[ArchiveSource], previous: ArchiveVersion | None) -> dict:
    """Record settings and predecessor identity using the existing manifest schema."""
    old_count = len(previous.messages) if previous else 0
    # Capture the effective options for this build so reviewers can reproduce
    # naming, rendering and omission choices even after defaults change.
    manifest = {
        'schema_version': config.ARCHIVE_VERSION,
        'layout_version': options.layout,
        'created_utc': stamp,
        'status': 'incomplete',
        'settings': {
            'mode': options.mode,
            'renderer': options.renderer,
            'compile_pdfs': options.compile_pdfs,
            'create_master_pdf': options.make_master,
            'filename_pattern': config.FILENAME_TEMPLATE,
            'filename_date_basis': 'Date header normalized to UTC; unknown dates sort last',
            'signature_image_mode': config.SIGNATURE_IMAGE_MODE,
            'signature_image_alt_texts': sorted(config.SIGNATURE_IMAGE_ALT_TEXTS),
            'signature_image_sha256': sorted(config.SIGNATURE_IMAGE_SHA256),
            'preserve_message_ids': sorted(config.PRESERVE_MESSAGE_IDS),
            'preserve_source_sha256': sorted(config.PRESERVE_SOURCE_SHA256),
            'preserve_segments': sorted(config.PRESERVE_SEGMENTS),
            'manual_omit_segments': sorted(config.MANUAL_OMIT_SEGMENTS),
            'master_filename_template': config.MASTER_FILENAME_TEMPLATE,
            'master_subject_override': config.MASTER_SUBJECT_OVERRIDE,
            'sequence_width': config.SEQUENCE_WIDTH,
            'sender_aliases': config.SENDER_ALIASES,
            'subject_slug_max': config.SUBJECT_SLUG_MAX,
            'sender_slug_max': config.SENDER_SLUG_MAX,
            'strip_reply_prefixes': config.STRIP_REPLY_PREFIXES,
            'strip_forward_prefixes': config.STRIP_FORWARD_PREFIXES,
            'sequence_pattern': config.SEQUENCE_PATTERN,
            'recursive': config.RECURSIVE,
            'omit_verified_quotes': options.omit_verified_quotes,
            'numeric_date_order': config.NUMERIC_DATE_ORDER,
            'historical_equivalence_policy': config.HISTORICAL_EQUIVALENCE_POLICY,
            'historical_timezone': config.HISTORICAL_TIMEZONE,
        },
        'messages': [],
        'warnings': [],
    }
    if previous:
        manifest['update'] = {'previous_archive': previous.backup.name,
                              'previous_manifest_sha256': previous.digest,
                              'added_sequences': [s.sequence for s in sources[old_count:]]}
        if previous.layout != options.layout:
            tqdm.write('Updating the archive folder layout. The previous version will be preserved.')
        tqdm.write(f'Rebuilding {old_count} archived messages with {len(sources)-old_count} new emails.')
    return manifest



# Compare only settings that affect generated content. Limits that influence
# interpretation are semantic; filesystem locations and progress are not.
_NONSEMANTIC_SETTINGS = {'BASE_DIR', 'INPUT_DIR', 'OUTPUT_DIR', 'VERIFY_EXISTING', 'RECURSIVE', 'AUTHORIZE_CONFIG_REBUILD',
                         'SHOW_PROGRESS', 'REBUILD_UNCHANGED', 'COMPILE_TIMEOUT_SECONDS',
                         'CONVERTER_VERSION', 'TYPST_FONT_DIR', 'TYPST_LAYOUT_VERSION'}


def _effective_options(options: BuildOptions) -> dict:
    effective = config.effective_settings()
    effective.update(MODE=options.mode, COMPILE_PDFS=options.compile_pdfs,
                     CREATE_MASTER_PDF=options.make_master,
                     OMIT_VERIFIED_QUOTES=options.omit_verified_quotes,
                     REBUILD_UNCHANGED=options.rebuild_unchanged,
                     AUTHORIZE_CONFIG_REBUILD=options.authorize_config_rebuild, VERIFY_EXISTING=None)
    from .typst_rendering.lineage import MASTER_CONTRACT_VERSION
    effective.update(RENDERER=options.renderer, LAYOUT_VERSION=options.layout,
                     TYPST_RENDER_CONTRACT=MASTER_CONTRACT_VERSION if options.renderer == 'typst' else None,
                     TYPST_FONT_FINGERPRINT=options.font_fingerprint if options.renderer == 'typst' else None,
                     TYPST_TEMPLATE_FINGERPRINT=options.template_fingerprint if options.renderer == 'typst' else None)
    if options.renderer == 'typst':
        effective['MASTER_FILENAME_TEMPLATE'] = '{date}_{subject}_FullCorrespondence.pdf'
    return effective


class ConfigurationConflict(ValueError):
    """An update needs a deliberate configuration rebuild authorization."""


def _configuration_changes(previous: ArchiveVersion, options: BuildOptions, sources: list[ArchiveSource] | None = None) -> list[str]:
    """List semantic changes; missing historical provenance requires authorization."""
    current = _effective_options(options)
    prior = previous.effective if isinstance(previous.effective, dict) else {}
    changes = []
    for name, value in current.items():
        if name in _NONSEMANTIC_SETTINGS:
            continue
        # Layout labels may differ only by case in historical archives.
        if name in {'RAW_DIR', 'INDIVIDUAL_DIR', 'SUPPORT_DIR'} and isinstance(prior.get(name), str) and prior[name].casefold() == value.casefold():
            continue
        # Older snapshots predate optional reviewer metadata. Empty metadata
        # has no semantic effect when no override is configured.
        if name == 'MANUAL_OMIT_AUTHORIZATIONS' and name not in prior and not value:
            continue
        if name not in prior and ((name == 'RENDERER' and value == 'xelatex') or (name in {'TYPST_FONT_FINGERPRINT', 'TYPST_TEMPLATE_FINGERPRINT', 'TYPST_RENDER_CONTRACT'} and value is None)):
            continue
        old_value = prior.get(name)
        recorded = name in prior
        # The verified manifest is also provenance when the snapshot predates
        # these fields. Never substitute current defaults for missing history.
        if not recorded and name == 'SENDER_ALIASES' and previous.settings and 'sender_aliases' in previous.settings:
            old_value = previous.settings['sender_aliases']
            recorded = True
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

def _snapshot_converter(verification: Path, input_dir: Path, options: BuildOptions) -> None:
    """Save the executable package and the actual settings, including private overrides."""
    package = Path(__file__).resolve().parent
    entry = package.parent / 'email_archiver.py'
    if not entry.is_file():
        # A snapshot can itself be used as the converter.
        entry = package.parent / 'converter.py'
    shutil.copyfile(entry, verification / 'converter.py')
    destination = verification / package.name
    destination.mkdir()
    for source in sorted(package.glob('*.py')):
        shutil.copyfile(source, destination / source.name)
    renderer = package / 'typst_rendering'
    if renderer.is_dir():
        renderer_snapshot = destination / renderer.name
        renderer_snapshot.mkdir()
        for source in sorted(renderer.glob('*.py')):
            shutil.copyfile(source, renderer_snapshot / source.name)
        templates = renderer_snapshot / 'templates'
        templates.mkdir()
        for source in sorted((renderer / 'templates').glob('*.typ')):
            shutil.copyfile(source, templates / source.name)
    effective = _effective_options(options)
    effective.update(INPUT_DIR=str(input_dir), OUTPUT_DIR=str(input_dir / 'outputs'))
    write_json(verification / 'effective_config.json', effective)
    for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'requirements.txt', 'requirements-typst.txt'):
        source = package.parent / name
        if source.is_file():
            shutil.copyfile(source, verification / name)
    # Record the direct runtime dependency versions, not an entire environment
    # freeze (which could expose unrelated private packages). System TeX, fonts
    # and timezone data still require separate reproduction checks.
    dependencies = {}
    for name in ('beautifulsoup4', 'soupsieve', 'tinycss2', 'pypdf', 'PyMuPDF',
                 'Pillow', 'python-dateutil', 'tqdm', 'tzdata', 'typst'):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    write_json(verification / 'runtime_environment.json', {
        'python': platform.python_version(), 'system': platform.system(),
        'converter_version': config.CONVERTER_VERSION,
        'archive_version': config.ARCHIVE_VERSION, 'layout_version': config.LAYOUT_VERSION,
        'dependencies': dependencies,
        'xelatex': _xelatex_version() if options.compile_pdfs else None,
        'configured_fonts': ['Liberation Serif', 'Liberation Sans', 'DejaVu Sans Mono'],
    })



def _xelatex_version() -> str | None:
    import subprocess
    engine = shutil.which('xelatex')
    if not engine:
        return None
    try:
        output = subprocess.run([engine, '--version'], capture_output=True, text=True,
                                timeout=10, check=True).stdout
        return output.splitlines()[0] if output else None
    except (OSError, subprocess.SubprocessError):
        return None

def _preserve_sources(root: Path, input_dir: Path, sources: list[ArchiveSource], stamp: str,
                      compile_complete: bool, rows: list[MessageRow]) -> None:
    """Append complete records only after checking the inventoried source digest."""
    with progress(sources, desc='Preserving sources and full records', unit='email') as bar:
        for source in bar:
            seq, path = source.sequence, source.path
            bar.set_postfix_str(f'Seq-{seq}', refresh=False)
            row = load_message(seq, path, root, stamp, compile_complete)
            if row['sha256'] != source.digest:
                raise RuntimeError(f'Source changed during generation: {path}')
            row['auto_numbered'] = source.auto_numbered
            row['source_relative_path'] = path.relative_to(input_dir).as_posix()
            rows.append(row)


def _render_messages(root: Path, results: BuildResults, options: BuildOptions) -> None:
    """Resolve history before rendering; preserve decisions even if rendering fails."""
    rows = results.rows
    mode = options.mode
    compile_pdfs = options.compile_pdfs
    omit_verified_quotes = options.omit_verified_quotes
    all_decisions = results.decisions
    build_relationship_graph(rows)
    if mode != 'full':
        for row in progress(rows, desc='Segmenting MIME alternatives', unit='email'):
            prepare(row, rows)
    by_id = {}
    for r in rows:
        if r['message_id']:
            by_id.setdefault(r['message_id'], []).append(r['sequence'])
    stage = 'Rendering reading copies' if mode in {'individual', 'both'} else 'Finalizing complete records'
    with progress(rows, desc=stage, unit='email') as bar:
        for r in bar:
            bar.set_postfix_str(f"Seq-{r['sequence']}", refresh=False)
            r['reply_sequences'] = sorted({by_id[x][0] for x in r['reply_ids'] if len(by_id.get(x, [])) == 1}, key=int)
            if mode in {'individual', 'both'}:
                applied, decisions = evaluate_message_segments(r, rows, enabled=omit_verified_quotes)
                all_decisions.extend(decisions)
                write_individual(root, r, applied, compile_pdfs)
                if compile_pdfs:
                    r['individual_pages'] = len(PdfReader(root / r['individual_pdf_path']).pages)
            elif compile_pdfs:
                publish_individual_pdf(root, r, root / r['full_record_path'])


def _assemble_and_audit(root: Path, results: BuildResults, manifest: dict, stamp: str) -> None:
    """Order the reading volume, assemble pages, and audit before sealing the manifest."""
    rows = results.rows
    all_decisions = results.decisions
    omissions = results.applied_omissions()
    # Keep assigned IDs stable while presenting the master and its index
    # in send order. Unknown dates follow the dated messages.
    rows.sort(key=lambda row: (row['date_utc'] is None, row['date_utc'] or '', int(row['sequence'])))
    master_name = None
    if manifest['settings']['create_master_pdf']:
        master_name = master_filename(rows, datetime.fromisoformat(stamp.replace('Z', '+00:00')))
        manifest['warnings'].extend(build_volume(root, rows, master_name))
    manifest['master_pdf_path'] = master_name
    for row in rows:
        row['master_pdf_path'] = manifest['master_pdf_path']
    # The audit needs the physical page ranges from the assembled volume.
    # Its findings must reach the CSV and manifest before files are hashed.
    write_audits(root, rows, all_decisions, omissions)
    write_csv_index(root, rows)
    manifest['status'] = 'completed_with_warnings' if (manifest['warnings'] or any(r['warnings'] or r.get('individual_typesetting_warnings') or any(a['warnings'] or a.get('typesetting_warnings') for a in r['records']) for r in rows)) else 'complete'


def _write_diagnostics(root: Path, manifest: dict, results: BuildResults,
                       sources: list[ArchiveSource], previous: ArchiveVersion | None, stamp: str) -> None:
    """Persist partial or final diagnostics and hash the entire staging inventory."""
    rows = results.rows
    omissions = results.applied_omissions()
    all_decisions = results.decisions
    verification = root / config.SUPPORT_DIR / 'Verification'
    # Even an interrupted build gets a diagnostic manifest in staging.
    # Omit transient parser objects and body strings stored separately.
    transient = {'msg', 'body', 'matchable', 'html_body', 'reading_html', 'reading_body'}
    manifest['messages'] = [
        {k: v for k, v in row.items() if not k.startswith('_') and k not in transient}
        for row in rows
    ]
    manifest['omission_count'] = len(omissions)
    manifest['pdf_validated_omissions'] = sum(d.get('rendered_omission_validated', False) for d in omissions)
    from .typst_rendering.lineage import MASTER_CONTRACT_VERSION
    if manifest.get('renderer_artifacts', {}).get('contract_version') == MASTER_CONTRACT_VERSION:
        manifest['files'] = file_manifest(root)
        write_json(root / 'manifest.json', manifest)
        return
    native = manifest['settings'].get('renderer') == 'typst'
    if not native:
        write_json(verification / 'omitted_content.json', {'version': config.ARCHIVE_VERSION, 'omissions': omissions})
    notes = [f'Run created (UTC): {stamp}',f'Status: {manifest["status"]}',f'Input files: {len(sources)}',f'Completed source records: {len(rows)}',f'Recorded quote omissions: {len(omissions)}']
    if previous:
        notes += ['Previous archive: ' + previous.backup.name, 'Previous manifest SHA-256: ' + previous.digest,
                  'Added sequences: ' + ', '.join(manifest['update']['added_sequences'])]
    if len({r['subject_slug'] for r in rows if not r.get('parent_id') or r.get('graph_uncertain')}) > 1 and config.MASTER_SUBJECT_OVERRIDE is None:
        notes.append('Master subject: MultipleSubjects (distinct normalized subject slugs).')
    if manifest.get('master_pdf_path'):
        notes.append('Master PDF: ' + manifest['master_pdf_path'])
    if manifest.get('renderer_artifacts'):
        notes.append('Typst verified omission applications: ' + str(manifest['renderer_artifacts']['omission_applications_verified']))
        notes.append('Legacy PDF audit outcomes are separate from native application verification.')
    if native:
        notes.append("Historical decision details are retained in manifest.json.")
    else:
        for d in all_decisions:
            notes.append(f"Email {d['source_sequence']} | {d['segment_id']} | {d.get('category',d['action'])} | {d['reason']}")
    notes += ['Collection warning: ' + w for w in manifest['warnings']]
    for r in rows:
        notes += [f'Email {r["sequence"]}: {w}' for w in r['warnings'] + r.get('individual_typesetting_warnings', [])]
        for a in r['records']:
            notes += [f'Email {r["sequence"]} / {a["record_id"]}: {w}' for w in a['warnings'] + a.get('typesetting_warnings', [])]
    if manifest.get('error'):
        notes.append('ERROR: ' + manifest['error'])
    notes += ['Hashes check consistency with this manifest; they do not establish authorship, authenticity, delivery, or chain of custody.',
              'Preserve an independent trusted copy of the original EML hashes and manifest. PDFs are not validated as PDF/A.',
              'Review omission decisions against complete records. Ambiguous content is retained.']
    (verification / 'Processing_Log.txt').write_text('\n'.join(notes) + '\n', encoding='utf-8')
    manifest['files'] = file_manifest(root)
    write_json(root / 'manifest.json', manifest)


