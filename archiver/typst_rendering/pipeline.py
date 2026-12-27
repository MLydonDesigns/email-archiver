# SPDX-License-Identifier: AGPL-3.0-only
"""Project preserved source views, compile the master, and enforce documentary gates.

This module owns rendering and its independent checks. It does not publish or
rotate archives. All compiler files live in a private work directory.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shutil
from typing import Protocol

from ..storage import write_json
from .cut_audit import verify_record_cuts
from .lineage import digest, json_digest, retained_body_fingerprints
from .projection import reading_document
from .semantic import normalize_document
from .presentation import compact_html_spacing, compose_document
from .bidi_layout import refine_bidi
from .image_layout import isolate_images, group_short_image_links
from .pdf_audit import passed
from .tag_audit import audit_tags, semantic_roles, image_semantics
from .native_master import ranges_from_outline, check_native_master
from .omission_certificate import certify_master

TEMPLATES = Path(__file__).with_name('templates')


class Compiler(Protocol):
    """The narrow native compiler capability consumed by the renderer."""
    def environment(self) -> dict:
        """Report the actual compiler and controlled resource identities."""
        ...
    def smoke_test(self) -> None:
        """Qualify the compiler boundary before processing private documents."""
        ...
    def compile(self, folder: Path, source: str, output: str) -> list[str]:
        """Compile one trusted local template and return its warning messages."""
        ...


class RenderingRejected(RuntimeError):
    """A projected or rendered master failed a mandatory check."""


@dataclass(frozen=True)
class PreparedCollection:
    """Projected documents and their source-cut evidence in chronology order."""
    plan: dict
    documents: list[dict]
    lineage: dict
    cuts: dict

    @property
    def projection_fingerprint(self) -> str:
        """Hash the source projection, not the normalized compiler input."""
        return json_digest({item['name']: json_digest(item['document']) for item in self.documents})


@dataclass(frozen=True)
class RenderedMaster:
    """Results returned only after compilation, documentary and omission checks pass."""
    path: Path
    environment: dict
    templates: dict
    report: dict
    certificate: dict
    projection_fingerprint: str


def prepare_collection(archive: Path, destination: Path, rows: list[dict], settings: dict,
                       omission_count: int) -> PreparedCollection:
    """Project scratch source views and independently check each recorded cut.

    Both generation and verification call this function. Verification supplies
    views reconstructed from original EML bytes and archived settings, never
    the compiler's saved JSON. It neither reruns historical eligibility nor
    mutates the published archive.
    """
    assets = destination / 'assets'
    assets.mkdir(parents=True, exist_ok=False)
    records, documents, lineage, cuts, decisions = [], [], [], [], []
    seen = set()
    for row in sorted(rows, key=lambda r: (r['date_utc'] is None, r['date_utc'] or '', int(r['sequence']))):
        sequence = row['sequence']
        if not isinstance(sequence, str) or not sequence.isascii() or not sequence.isdecimal() or sequence in seen:
            raise RenderingRejected('Invalid or duplicate sequence identity')
        seen.add(sequence)
        recorded = row['quotation_decisions']
        cut_result = verify_record_cuts(archive, row)
        cuts.append({'sequence': sequence, **cut_result})
        if not cut_result['pass']:
            raise RenderingRejected(f'Source cut reconstruction failed for Email {sequence}: {cut_result["failed_checks"]}')
        records.append({k: row.get(k) for k in ('sequence', 'subject', 'from', 'date_original', 'date_utc', 'sha256', 'filename')})
        decisions.append({'sequence': sequence, 'decisions': recorded})
        name = 'reading-' + sequence
        document = reading_document(archive, row, assets, settings)
        expected = [d['segment_id'] for d in recorded if d['applied']]
        if [d['segment_id'] for d in document['omissions']] != expected:
            raise RenderingRejected(f'Projection decision lineage differs for Email {sequence}')
        lineage.append({'document': name, 'sequence': sequence, 'source_sha256': row['sha256'],
                        'retained_body_fingerprints': retained_body_fingerprints(archive, row),
                        'applied_omission_ids': expected,
                        'projected_body_fingerprint': json_digest(document['bodies']),
                        'projected_representations': [b['label'] for b in document['bodies']],
                        'decision_fingerprint': json_digest(recorded)})
        document.update(show_review_notes=False, show_omission_notices=False,
                        compact_omission_notices=True, strict_body_audit=True, cut_integrity=cut_result)
        documents.append({'name': name, 'document': document})
    if not records:
        raise RenderingRejected('No correspondence records to render')
    applied = sum(d['applied'] for entry in decisions for d in entry['decisions'])
    if omission_count != applied:
        raise RenderingRejected('Manifest omission count disagrees with the decision inventory')
    return PreparedCollection({'records': records, 'applied_omissions': applied}, documents,
                              {'documents': lineage, 'decisions': decisions}, {'records': cuts})


def _render_model(document: dict) -> tuple[dict, dict]:
    """Normalize a copy for layout without changing the audited source projection."""
    model, changes = normalize_document(document)
    for transform in (compact_html_spacing, compose_document, refine_bidi):
        model, counts = transform(model)
        changes.update(counts)
    return group_short_image_links(isolate_images(model)), changes


def _tag_checks(path: Path, documents: list[dict], report: dict) -> None:
    """Add required native structure-tree and semantic-role checks."""
    tags = audit_tags(path)
    report['checks'].update(tags['checks'])
    report['tag_roles'] = tags['role_counts']
    report['checks'].update(semantic_roles(documents, tags['role_counts']))
    report['checks'].update(image_semantics(documents, tags))


def _require_pass(report: dict, label: str) -> None:
    """Stop publication if any required documentary finding fails or is absent."""
    if not report.get('checks') or not passed(report):
        raise RenderingRejected(f'Required checks failed: {label}')


def _compile_master(folder: Path, collection: PreparedCollection, models: dict,
                    compiler: Compiler, *, title: str) -> dict:
    """Compile until index ranges match the actual outline; audit the tagged master."""
    offset = 1
    ranges = []
    for record in collection.plan['records']:
        count = 1
        ranges.append({'sequence': record['sequence'], 'subject': record['subject'],
                       'sender': record['from'] or '(not supplied)', 'date': record['date_original'] or '(not supplied)',
                       'start': offset + 1, 'end': offset + count})
        offset += count
    originals_by_name = {item['name']: item['document'] for item in collection.documents}
    names = ['reading-' + record['sequence'] for record in ranges]
    originals = [originals_by_name[name] for name in names]
    rendered = [models[name] for name in names]
    for attempt in range(8):
        data = {'ranges': ranges, 'documents': rendered, 'title': title}
        write_json(folder / 'master.json', data)
        output = f'master-pass-{attempt}.pdf'
        warnings = compiler.compile(folder, 'master.typ', output)
        try:
            actual = ranges_from_outline(folder / output, ranges)
        except ValueError as exc:
            raise RenderingRejected('Native master outline is invalid') from exc
        if warnings:
            raise RenderingRejected('Native master produced compiler warnings')
        if actual == ranges:
            (folder / output).rename(folder / 'master.pdf')
            break
        (folder / output).unlink()
        ranges = actual
    else:
        raise RenderingRejected('Native master pagination did not stabilize')
    report = check_native_master(folder / 'master.pdf', ranges, originals, folder / 'assets')
    _tag_checks(folder / 'master.pdf', originals, report)
    report['compiler_warnings'] = warnings
    report['checks']['compiler_warnings_absent'] = not warnings
    return report


def render_master(archive: Path, destination: Path, rows: list[dict], settings: dict,
                  omission_count: int, *, compiler: Compiler, title: str) -> RenderedMaster:
    """Create a qualified master in a fresh work directory; retain failure diagnostics."""
    destination.mkdir(parents=True, exist_ok=False)
    environment = compiler.environment()
    compiler.smoke_test()
    templates = {}
    for source in sorted(TEMPLATES.glob('*.typ')):
        target = destination / source.name
        shutil.copyfile(source, target)
        templates[source.name] = digest(target.read_bytes())
    report_path = destination / 'render-report.json'
    stage = 'source projection'
    try:
        collection = prepare_collection(archive, destination, rows, settings, omission_count)
        models = {item['name']: _render_model(item['document'])[0] for item in collection.documents}
        stage = 'master compilation and documentary audit'
        report = _compile_master(destination, collection, models, compiler, title=title)
        write_json(report_path, report)
        _require_pass(report, 'native master')
        stage = 'omission application audit'
        path = destination / 'master.pdf'
        certificate = certify_master(collection.plan, collection.documents, report,
                                     collection.lineage, collection.cuts, path)
        if not certificate['summary']['pass']:
            raise RenderingRejected('Historical omission application verification failed')
        if compiler.environment() != environment:
            raise RenderingRejected('Compiler or configured font inventory changed during rendering')
    except (Exception, KeyboardInterrupt) as exc:
        # Diagnostics are useful, but failure to save them must not hide the cause.
        try:
            write_json(destination / 'failure.json', {'stage': stage, 'error_type': type(exc).__name__, 'error': str(exc)})
        except OSError:
            pass
        raise
    return RenderedMaster(path, environment, templates, report, certificate, collection.projection_fingerprint)
