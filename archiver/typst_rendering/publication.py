# SPDX-License-Identifier: AGPL-3.0-only
"""Bind a qualified native master and its provenance to the staged archive."""
from __future__ import annotations

from pathlib import Path
import shutil

from .. import config
from ..layout import WORK_FOLDER
from ..models import MessageRow
from .compiler import QUALIFIED_BINDING, TypstCompiler, template_fingerprint
from .fonts import FontLock, copy_locked_fonts, load_font_lock
from .lineage import MASTER_CONTRACT_VERSION, digest, json_digest, retained_body_fingerprints
from .master_naming import master_name, master_subject
from .pipeline import render_master


def install_master(root: Path, rows: list[MessageRow], manifest: dict, font_lock: FontLock,
                   *, expected_template_fingerprint: str) -> None:
    """Render in scratch, check authorized resources, and install the sole PDF.

    The caller owns the final transaction. All source files and MIME payloads
    already exist; final verification reparses them independently after scratch
    removal. A failure leaves the staged tree available for diagnosis.
    """
    subject = master_subject(rows)
    name = master_name(rows, subject)
    work = root / WORK_FOLDER
    locked_copy = copy_locked_fonts(font_lock, work / 'fonts')
    compiler = TypstCompiler(timeout=config.COMPILE_TIMEOUT_SECONDS, font_dirs=(locked_copy.directory,))
    destination = work / 'render'
    result = render_master(root, destination, rows, manifest['effective_config'],
                           manifest['omission_count'], compiler=compiler, title=Path(name).stem)
    if load_font_lock(font_lock.directory).fingerprint != font_lock.fingerprint:
        raise RuntimeError('Font inventory changed during staged rendering')
    if result.environment['typst'] != QUALIFIED_BINDING or template_fingerprint(destination) != expected_template_fingerprint:
        raise RuntimeError('Compiler or template set differs from the authorized rendering fingerprint')
    if {entry['file']: entry['sha256'] for entry in result.environment['fonts']} != font_lock.files:
        raise RuntimeError('Compiler font inventory differs from authorized lock')
    ranges = {entry['sequence']: entry for entry in result.report['ranges']}
    result.path.rename(root / name)
    manifest['master_pdf_path'] = name
    manifest['renderer_artifacts'] = {
        'contract_version': MASTER_CONTRACT_VERSION, 'subject_slug': subject,
        'master_sha256': digest((root / name).read_bytes()),
        'font_fingerprint': font_lock.fingerprint, 'template_fingerprint': expected_template_fingerprint,
        'environment': result.environment, 'templates': result.templates,
        'omission_applications_verified': result.certificate['summary']['application_verified'],
        'omission_certificate_sha256': json_digest(result.certificate),
        'projection_sha256': result.projection_fingerprint,
        'master_pages': result.report['pages'],
        'provenance_only_continuation_pages': result.report.get('provenance_only_continuation_pages', []),
    }
    for row in rows:
        row['retained_body_fingerprints'] = retained_body_fingerprints(root, row)
        row['master_pdf_path'] = name
        row['volume_start_page'] = ranges[row['sequence']]['start']
        row['volume_end_page'] = ranges[row['sequence']]['end']
        row['typst_application_verified'] = sum(d['applied'] for d in row['quotation_decisions'])
        for decision in row['quotation_decisions']:
            # Omitted bytes are reconstructed from the original MIME and stored ranges.
            decision.pop('removed_content', None)
            decision.pop('removed_html_reserialized', None)
    shutil.rmtree(work)
