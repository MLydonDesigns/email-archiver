# SPDX-License-Identifier: AGPL-3.0-only
"""Verify the master-only publication contract against preserved sources."""
from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory

from .lineage import archive_path, digest, json_digest
from .master_naming import chain_subject, master_name
from .source_reconstruction import rehydrate


def verify_master_archive(root: Path, manifest: dict, inventory: dict) -> None:
    """Verify the sole delivered PDF, originals, attachments and recorded cuts."""
    from .compiler import QUALIFIED_BINDING
    from .native_master import check_native_master
    from .omission_certificate import certify_master
    from .pdf_audit import passed
    from .pipeline import _prepare, _tag_checks
    import pymupdf

    contract = manifest['renderer_artifacts']
    rows = manifest['messages']
    master = manifest['master_pdf_path']
    if manifest['settings'].get('master_subject_override') is None and contract['subject_slug'] != chain_subject(rows):
        raise ValueError('Master subject disagrees with chain roots')
    if master != master_name(rows, contract['subject_slug']):
        raise ValueError('Incorrect dated master filename')
    paths = [master] + [r['original_path'] for r in rows] + [a['archive_path'] for r in rows for a in r['attachments']]
    if len(set(p.casefold() for p in paths)) != len(paths) or set(paths) != set(inventory):
        raise ValueError('Master-only archive has missing, duplicate or unexpected artifacts')
    if inventory[master]['sha256'] != contract['master_sha256']:
        raise ValueError('Master fingerprint disagrees')
    env, templates = contract['environment'], contract['templates']
    font_files = {entry['file']: entry['sha256'] for entry in env['fonts']}
    if (env['typst'] != QUALIFIED_BINDING or env['pdf_tags'] != 'required' or env['font_policy'] != 'explicit directories'
        or not font_files or len(font_files) != len(env['fonts'])
        or json_digest(font_files) != contract['font_fingerprint'] or contract['font_fingerprint'] != manifest['settings']['typst_font_fingerprint']
        or set(templates) != {'style.typ', 'content.typ', 'record.typ', 'document.typ', 'index-body.typ', 'index.typ', 'master.typ'}
        or json_digest({'typst': env['typst'], 'templates': templates}) != contract['template_fingerprint']
        or contract['template_fingerprint'] != manifest['settings']['typst_template_fingerprint']):
        raise ValueError('Uncontrolled native rendering environment')
    effective = manifest['effective_config']
    if (effective['RENDERER'] != 'typst' or effective['LAYOUT_VERSION'] != manifest['layout_version']
        or effective['TYPST_RENDER_CONTRACT'] != contract['contract_version']
        or effective['TYPST_FONT_FINGERPRINT'] != contract['font_fingerprint']
        or effective['TYPST_TEMPLATE_FINGERPRINT'] != contract['template_fingerprint']):
        raise ValueError('Effective configuration disagrees with rendering contract')
    # Contract 3 records these values. Missing/invalid settings must not
    # silently fall back to the verifier's live configuration.
    if (effective.get('HISTORICAL_EQUIVALENCE_POLICY') not in ('legacy', 'outlook-v1')
            or effective['HISTORICAL_EQUIVALENCE_POLICY'] != manifest['settings']['historical_equivalence_policy']
            or effective['HISTORICAL_TIMEZONE'] != manifest['settings']['historical_timezone']
            or any(type(effective.get(key)) is not int or effective[key] <= 0
                   for key in ('MAX_DOM_NODES', 'MAX_DOM_DEPTH'))):
        raise ValueError('Invalid archived HTML interpretation settings')
    with TemporaryDirectory(prefix='email-archiver-master-verify-') as temp:
        scratch = Path(temp)
        reconstructed = scratch / 'source'; reconstructed.mkdir()
        work = scratch / 'projection'; work.mkdir()
        prepared = rehydrate(root, reconstructed, manifest)
        collection = _prepare(reconstructed, work, prepared, digest((root / 'manifest.json').read_bytes()), master_only=True)
        fingerprint = json_digest({item['name']: json_digest(item['document']) for item in collection.documents})
        if fingerprint != contract['projection_sha256']:
            raise ValueError('Native source projection fingerprint disagrees')
        ranges = [{'sequence': r['sequence'], 'subject': r['subject'], 'sender': r['from'] or '(not supplied)',
                   'date': r['date_original'] or '(not supplied)', 'start': r['volume_start_page'], 'end': r['volume_end_page']} for r in rows]
        documents = [item['document'] for item in collection.documents]
        path = archive_path(root, master)
        report = check_native_master(path, ranges, documents, work / 'assets')
        _tag_checks(path, documents, report)
        with pymupdf.open(path) as pdf:
            if pdf.metadata.get('title') != Path(master).stem:
                raise ValueError('Native master title disagrees with filename')
        if report['pages'] != contract['master_pages']:
            raise ValueError('Native master page count disagrees')
        if not passed(report):
            raise ValueError('Native master documentary checks failed')
        cert = certify_master(collection.plan, collection.documents, report, collection.lineage, collection.cuts, path)
        if (not cert['summary']['pass'] or cert['summary']['application_verified'] != contract['omission_applications_verified']
            or contract['omission_applications_verified'] != manifest['omission_count']
            or json_digest(cert) != contract['omission_certificate_sha256']):
            raise ValueError('Master omission application verification disagrees')
        if any(r['typst_application_verified'] != sum(d['applied'] for d in r['quotation_decisions']) for r in rows):
            raise ValueError('Per-record omission count disagrees')
