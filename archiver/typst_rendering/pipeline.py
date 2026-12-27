# SPDX-License-Identifier: AGPL-3.0-only
"""Render a verified legacy archive into an independently audited candidate.

The archive remains the authority for original bytes, retained bodies, sequence
IDs and historical decisions. This boundary never publishes or modifies it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import shutil
from typing import Protocol

import pymupdf

from ..storage import verify_archive, write_json
from .compiler import TypstCompiler
from .cut_audit import verify_record_cuts
from .lineage import archive_path, digest, json_digest, read_json, retained_body_fingerprints
from .projection import complete_documents, reading_document
from .semantic import normalize_document
from .presentation import compact_html_spacing, compose_document
from .bidi_layout import refine_bidi
from .image_layout import isolate_images, group_short_image_links
from .pdf_audit import check_document, passed
from .tag_audit import audit_tags, semantic_roles, image_semantics
from .native_master import ranges_from_outline, check_native_master
from .omission_certificate import certify, certify_master

TEMPLATES = Path(__file__).with_name('templates')


class Compiler(Protocol):
    """The narrow compiler capability consumed by the candidate renderer."""
    def environment(self) -> dict: ...
    def smoke_test(self) -> None: ...
    def compile(self, folder: Path, source: str, output: str) -> list[str]: ...


class CandidateRejected(RuntimeError):
    """A candidate failed documentary, compiler or integrity qualification."""


@dataclass(frozen=True)
class CandidateResult:
    directory: Path
    documents: int
    master_pages: int
    verified_omission_applications: int


@dataclass(frozen=True)
class PreparedCollection:
    plan: dict
    documents: list[dict]
    lineage: dict
    cuts: dict


def _chronology(row: dict) -> tuple[bool, datetime, int]:
    value = row.get('date_utc')
    timestamp = datetime.fromisoformat(value.replace('Z', '+00:00')) if value else datetime.max.replace(tzinfo=timezone.utc)
    return not bool(value), timestamp, int(row['sequence'])


def _prepare(archive: Path, destination: Path, manifest: dict, manifest_sha: str, *, master_only: bool = False) -> PreparedCollection:
    """Project all individual and complete records from the archived decisions."""
    config_paths = [entry['path'] for entry in manifest['files']
                    if entry['path'].casefold().endswith('/verification/effective_config.json')]
    if len(config_paths) != 1:
        raise CandidateRejected('Archive has no unique recorded configuration')
    settings = read_json(archive_path(archive, config_paths[0]))
    assets = destination / 'assets'
    assets.mkdir()
    records, documents, lineage, cuts, decisions = [], [], [], [], []
    seen = set()
    for row in sorted(manifest['messages'], key=_chronology):
        sequence = row['sequence']
        if not isinstance(sequence, str) or not sequence.isascii() or not sequence.isdecimal() or sequence in seen:
            raise CandidateRejected('Invalid or duplicate sequence identity')
        seen.add(sequence)
        recorded = row.get('quotation_decisions')
        if not isinstance(recorded, list):
            raise CandidateRejected('Archive is missing recorded quotation decisions')
        cut_result = verify_record_cuts(archive, row)
        cuts.append({'sequence': sequence, **cut_result})
        if not cut_result['pass']:
            raise CandidateRejected(f'Source cut reconstruction failed for Email {sequence}')
        body_fingerprints = retained_body_fingerprints(archive, row)
        records.append({k: row.get(k) for k in ('sequence', 'subject', 'from', 'date_original', 'date_utc', 'sha256', 'filename')})
        decisions.append({'sequence': sequence, 'decisions': recorded})
        reading_name = 'reading-' + sequence
        reading = reading_document(archive, row, assets, settings)
        expected = [d['segment_id'] for d in recorded if d['applied']]
        if [d['segment_id'] for d in reading['omissions']] != expected:
            raise CandidateRejected(f'Projection decision lineage differs for Email {sequence}')
        lineage.append({'document': reading_name, 'sequence': sequence, 'source_sha256': row['sha256'],
                        'retained_body_fingerprints': body_fingerprints, 'applied_omission_ids': expected,
                        'projected_body_fingerprint': json_digest(reading['bodies']),
                        'projected_representations': [b['label'] for b in reading['bodies']],
                        'decision_fingerprint': json_digest(recorded)})
        entries = [(reading_name, reading)]
        if master_only:
            reading['provenance'] = [field for field in reading['provenance'] if field[0] != 'Complete Record']
        else:
            entries.extend((f'complete-{sequence}-{i:03d}', doc)
                           for i, doc in enumerate(complete_documents(archive, row, assets, settings), 1))
        for name, document in entries:
            document.update(show_review_notes=False, show_omission_notices=False,
                            compact_omission_notices=True, strict_body_audit=True)
            if document['type'] == 'reading':
                document['cut_integrity'] = cut_result
            # Retain original projection separately from the normalized layout model.
            documents.append({'name': name, 'document': document})
            write_json(destination / (name + '.json'), document)
    if not records:
        raise CandidateRejected('No correspondence records to render')
    applied = sum(d['applied'] for entry in decisions for d in entry['decisions'])
    if manifest['omission_count'] != applied:
        raise CandidateRejected('Manifest omission count disagrees with the decision inventory')
    plan = {'manifest_sha256': manifest_sha, 'records': records, 'applied_omissions': applied}
    lineage_report = {'documents': lineage, 'decisions': decisions}
    cut_report = {'records': cuts}
    write_json(destination / 'preparation.json', plan)
    write_json(destination / 'omission-lineage-private.json', lineage_report)
    write_json(destination / 'cut-integrity-private.json', cut_report)
    return PreparedCollection(plan, documents, lineage_report, cut_report)


def _render_model(document: dict) -> tuple[dict, dict]:
    model, changes = normalize_document(document)
    for transform in (compact_html_spacing, compose_document, refine_bidi):
        model, counts = transform(model)
        changes.update(counts)
    return group_short_image_links(isolate_images(model)), changes


def _tag_checks(path: Path, documents: list[dict], report: dict) -> None:
    tags = audit_tags(path)
    report['checks'].update(tags['checks'])
    report['tag_roles'] = tags['role_counts']
    report['checks'].update(semantic_roles(documents, tags['role_counts']))
    report['checks'].update(image_semantics(documents, tags))


def _require_pass(report: dict, label: str) -> None:
    if not report.get('checks') or not passed(report):
        raise CandidateRejected(f'Required checks failed: {label}')


def _compile_individual(folder: Path, name: str, original: dict, compiler: Compiler) -> tuple[dict, dict]:
    model, changes = _render_model(original)
    write_json(folder / (name + '.render.json'), model)
    write_json(folder / 'document.json', model)
    warnings = compiler.compile(folder, 'document.typ', name + '.pdf')
    report = check_document(folder / (name + '.pdf'), original, folder / 'assets')
    _tag_checks(folder / (name + '.pdf'), [original], report)
    report.update(normalization=changes, compiler_warnings=warnings)
    report['checks']['compiler_warnings_absent'] = not warnings
    return model, report


def _compile_master(folder: Path, collection: PreparedCollection, models: dict, reports: dict,
                    compiler: Compiler, *, master_only: bool = False, title: str | None = None) -> dict:
    """Find a native pagination fixed point, then audit the actual master and index."""
    offset = 1
    ranges = []
    for record in collection.plan['records']:
        count = 1 if master_only else reports['reading-' + record['sequence']]['pages']
        ranges.append({'sequence': record['sequence'], 'subject': record['subject'],
                       'sender': record['from'] or '(not supplied)', 'date': record['date_original'] or '(not supplied)',
                       'start': offset + 1, 'end': offset + count})
        offset += count
    originals_by_name = {item['name']: item['document'] for item in collection.documents}
    names = ['reading-' + record['sequence'] for record in ranges]
    originals = [originals_by_name[name] for name in names]
    rendered = [models[name] for name in names]
    for attempt in range(8):
        data = {'ranges': ranges, 'documents': rendered}
        if title is not None:
            data['title'] = title
        write_json(folder / 'master.json', data)
        output = f'master-pass-{attempt}.pdf'
        warnings = compiler.compile(folder, 'master.typ', output)
        try:
            actual = ranges_from_outline(folder / output, ranges, qualified=True)
        except ValueError as exc:
            raise CandidateRejected('Native master outline is invalid') from exc
        if warnings:
            raise CandidateRejected('Native master produced compiler warnings')
        if actual == ranges:
            (folder / output).rename(folder / 'master.pdf')
            break
        (folder / output).unlink()
        ranges = actual
    else:
        raise CandidateRejected('Native master pagination did not stabilize')
    report = check_native_master(folder / 'master.pdf', ranges, originals, folder / 'assets')
    _tag_checks(folder / 'master.pdf', originals, report)
    if master_only:
        report['compiler_warnings'] = warnings
        report['checks']['compiler_warnings_absent'] = not warnings
        return report
    write_json(folder / 'data.json', ranges)
    index_warnings = compiler.compile(folder, 'index.typ', 'index.pdf')
    with pymupdf.open(folder / 'index.pdf') as index:
        report['checks']['standalone_index_page_count'] = len(index) == ranges[0]['start'] - 1
    report['checks'].update({'index_' + key: value for key, value in audit_tags(folder / 'index.pdf')['checks'].items()})
    report['compiler_warnings'] = warnings + index_warnings
    report['checks']['compiler_warnings_absent'] = not report['compiler_warnings']
    return report


def render_master_candidate(archive: Path, destination: Path, *, compiler: Compiler, title: str) -> CandidateResult:
    """Generate and audit only a native master from verified temporary preservation data."""
    return _render_candidate(archive, destination, compiler=compiler, master_only=True, title=title)


def render_verified_archive(archive: Path, destination: Path, *, compiler: Compiler | None = None) -> CandidateResult:
    """Generate the legacy multi-document diagnostic candidate; no publication."""
    return _render_candidate(archive, destination, compiler=compiler)


def _render_candidate(archive: Path, destination: Path, *, compiler: Compiler | None = None,
                      master_only: bool = False, title: str | None = None) -> CandidateResult:
    """Render a new candidate directory from a verified schema 8/layout 2 or 3 archive.

    Requires retained reading bodies (both or individual mode). All complete
    records, reading copies, index and native master are generated for the
    verification contract. No archive publication, migration, or overwrite.
    A failed candidate remains explicitly rejected and is never a valid archive.
    """
    archive = Path(archive).absolute()
    destination = Path(destination).absolute()
    if destination.resolve() != destination:
        raise ValueError('Candidate destination must not traverse a symbolic link')
    if destination == archive or archive in destination.parents or destination in archive.parents:
        raise ValueError('Candidate destination must be separate from the archive')
    if destination.exists():
        raise FileExistsError('Candidate destination already exists')
    verify_archive(archive)
    manifest_path = archive / 'manifest.json'
    manifest_sha = digest(manifest_path.read_bytes())
    manifest = read_json(manifest_path)
    if manifest.get('schema_version') != '8.0' or manifest.get('layout_version') not in (2, 3):
        raise CandidateRejected('Only verified schema 8.0/layout 2 or 3 archives are supported by this adapter')
    if manifest.get('renderer_artifacts', {}).get('contract_version') == 3:
        raise CandidateRejected('Master-only archive is already published; verify it using verify_archive')
    compiler = compiler if compiler is not None else TypstCompiler()
    environment = compiler.environment()
    compiler.smoke_test()
    destination.mkdir(parents=True, exist_ok=False)
    report = {'status': 'incomplete', 'source_manifest_sha256': manifest_sha, 'environment': environment,
              'documents': {}, 'templates': {}}
    report_path = destination / 'report-private.json'
    stage = 'preparation'
    try:
        for source in sorted(TEMPLATES.glob('*.typ')):
            shutil.copyfile(source, destination / source.name)
            report['templates'][source.name] = digest(source.read_bytes())
        write_json(report_path, report)
        collection = _prepare(archive, destination, manifest, manifest_sha, master_only=master_only)
        models = {}
        for item in collection.documents:
            name = item['name']
            if master_only:
                models[name], _ = _render_model(item['document'])
                continue
            stage = 'individual:' + name
            model, checks = _compile_individual(destination, name, item['document'], compiler)
            models[name] = model
            report['documents'][name] = checks
            write_json(report_path, report)
            _require_pass(checks, name)
        stage = 'native_master'
        report['master'] = (_compile_master(destination, collection, models, report['documents'], compiler, master_only=True, title=title)
                            if master_only else _compile_master(destination, collection, models, report['documents'], compiler))
        write_json(report_path, report)
        _require_pass(report['master'], 'native master')
        stage = 'omission_application'
        certificates = (certify_master(collection.plan, collection.documents, report['master'], collection.lineage, collection.cuts, destination / 'master.pdf')
                        if master_only else certify(collection.plan, collection.documents, report, destination, collection.lineage, collection.cuts))
        write_json(destination / 'omission-certificate-private.json', certificates)
        write_json(destination / 'omission-application-summary.json', certificates['summary'])
        if not certificates['summary']['pass']:
            raise CandidateRejected('Historical omission application verification failed')
        stage = 'source_integrity'
        verify_archive(archive)
        if digest(manifest_path.read_bytes()) != manifest_sha:
            raise CandidateRejected('Source archive changed during rendering')
        if compiler.environment() != environment:
            raise CandidateRejected('Compiler or configured font inventory changed during rendering')
        report['omission_application'] = certificates['summary']
        report['status'] = 'qualified candidate; not published'
        write_json(report_path, report)
    except (Exception, KeyboardInterrupt) as exc:
        # This is the diagnostic boundary; preserve the original exception.
        report.update(status='rejected; not published', failed_stage=stage, error_type=type(exc).__name__)
        try:
            write_json(report_path, report)
        except OSError:
            pass  # The original exception is more informative than a failed diagnostic write.
        try:
            verify_archive(archive)
            if digest(manifest_path.read_bytes()) != manifest_sha:
                raise CandidateRejected('Source archive changed during failed rendering')
        except (OSError, RuntimeError, ValueError) as integrity_error:
            raise CandidateRejected('Source archive integrity requires review after a failed rendering') from integrity_error
        raise
    return CandidateResult(destination, len(collection.documents), report['master']['pages'],
                           certificates['summary']['application_verified'])
