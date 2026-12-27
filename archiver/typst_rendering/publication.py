# SPDX-License-Identifier: AGPL-3.0-only
"""Install only the verified master and source artifacts into unpublished staging."""
from __future__ import annotations

from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from .. import config
from ..models import MessageRow
from .compiler import QUALIFIED_BINDING, TypstCompiler, template_fingerprint
from .fonts import FontLock, copy_locked_fonts, load_font_lock
from .lineage import (MASTER_CONTRACT_VERSION, ATTACHMENTS_FOLDER, digest, json_digest,
                      read_json, retained_body_fingerprints)
from .master_naming import master_name, master_subject
from .source_reconstruction import attachment_path
from .pipeline import render_master_candidate


def install_candidate(root: Path, rows: list[MessageRow], manifest: dict, font_lock: FontLock,
                      stamp: str, *, expected_template_fingerprint: str) -> None:
    """Render outside staging, then install the sole qualified PDF.

    The workflow owns transaction and predecessor rotation. Any failure leaves
    an incomplete stage; the preceding published archive is never mutated here.
    """
    support = root / config.SUPPORT_DIR
    subject = master_subject(rows)
    name = master_name(rows, subject)
    with TemporaryDirectory(prefix='email-archiver-typst-') as temp:
        candidate = Path(temp) / 'candidate'
        locked_copy = copy_locked_fonts(font_lock, Path(temp) / 'fonts')
        compiler = TypstCompiler(timeout=config.COMPILE_TIMEOUT_SECONDS, font_dirs=(locked_copy.directory,))
        try:
            result = render_master_candidate(root, candidate, compiler=compiler, title=Path(name).stem)
        except (Exception, KeyboardInterrupt):
            failed_report = candidate / 'report-private.json'
            if failed_report.is_file():
                try:
                    shutil.copyfile(failed_report, support / 'Verification' / 'typst-failed-report-private.json')
                except OSError as diagnostic_error:
                    print(f'Could not preserve Typst failure report: {diagnostic_error}', file=sys.stderr)
            raise
        if load_font_lock(font_lock.directory).fingerprint != font_lock.fingerprint:
            raise RuntimeError('Font inventory changed during staged rendering')
        report = read_json(candidate / 'report-private.json')
        if report['environment']['typst'] != QUALIFIED_BINDING or template_fingerprint(candidate) != expected_template_fingerprint:
            raise RuntimeError('Compiler or template set differs from the authorized rendering fingerprint')
        if {entry['file']: entry['sha256'] for entry in report['environment']['fonts']} != font_lock.files:
            raise RuntimeError('Compiler font inventory differs from authorized lock')
        certificates = read_json(candidate / 'omission-certificate-private.json')
        if not certificates['summary']['pass'] or certificates['summary']['application_verified'] != result.verified_omission_applications:
            raise RuntimeError('Candidate omission summary disagrees with qualified result')
        ranges = {entry['sequence']: entry for entry in report['master']['ranges']}
        projection = {f"reading-{r['sequence']}": json_digest(read_json(candidate / f"reading-{r['sequence']}.json")) for r in rows}
        shutil.move(str(candidate / 'master.pdf'), str(root / name))
        manifest['master_pdf_path'] = name
        manifest['renderer_artifacts'] = {
            'contract_version': MASTER_CONTRACT_VERSION, 'subject_slug': subject,
            'master_sha256': digest((root / name).read_bytes()),
            'font_fingerprint': font_lock.fingerprint, 'template_fingerprint': expected_template_fingerprint,
            'environment': report['environment'], 'templates': report['templates'],
            'omission_applications_verified': result.verified_omission_applications,
            'omission_certificate_sha256': json_digest(certificates), 'projection_sha256': json_digest(projection),
            'master_pages': result.master_pages,
            'provenance_only_continuation_pages': report['master'].get('provenance_only_continuation_pages', []),
        }
        (root / ATTACHMENTS_FOLDER).mkdir()
        for row in rows:
            sequence = row['sequence']
            row['retained_body_fingerprints'] = retained_body_fingerprints(root, row)
            for item in row['attachments']:
                source = root / item['archive_path']
                target = root / attachment_path(row, item)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(source), str(target))
                item['archive_path'] = target.relative_to(root).as_posix()
            row['master_pdf_path'] = name
            row['volume_start_page'] = ranges[sequence]['start']
            row['volume_end_page'] = ranges[sequence]['end']
            # These fields remain explicit nulls for old API consumers; no
            # individual PDF page count is implied by the master range.
            for key in ('individual_pdf_path', 'paired_pdf_path', 'full_record_path', 'full_tex_path',
                        'individual_tex_path', 'individual_source_path', 'full_source_path',
                        'retained_plain_path', 'retained_html_path', 'individual_pages'):
                row[key] = None
            row['typst_application_verified'] = sum(d['applied'] for d in row['quotation_decisions'])
            for decision in row['quotation_decisions']:
                # These fragments are reproducible from the original MIME
                # bodies and exact stored ranges; retain only their hashes.
                decision.pop('removed_content', None)
                decision.pop('removed_html_reserialized', None)
    shutil.rmtree(support)
    shutil.rmtree(root / config.INDIVIDUAL_DIR)
