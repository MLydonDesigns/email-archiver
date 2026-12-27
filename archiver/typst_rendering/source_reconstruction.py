# SPDX-License-Identifier: AGPL-3.0-only
"""Recreate transient MIME and retained body views from archived EML bytes."""
from __future__ import annotations

from copy import deepcopy
from email import policy
from email.parser import BytesParser
from pathlib import Path, PurePosixPath
import shutil

from .. import config
from ..html import html_visible
from ..metadata import get_date, header_value
from ..mime import archive_record, decoded_text_from_entry
from ..segments import html_document, plain_document
from ..storage import _relative_file_path, write_json
from .lineage import ATTACHMENTS_FOLDER, archive_path, digest, retained_body_fingerprints


def _component(value: str) -> str:
    if not _relative_file_path(value) or '/' in value:
        raise ValueError('Unsafe source record component')
    return value


def attachment_path(row: dict, item: dict) -> str:
    """Use stable message/record identity to prevent attachment name collisions."""
    saved = item['saved_as']
    if not _relative_file_path(saved) or not PurePosixPath(saved).is_relative_to('parts'):
        raise ValueError('Unsafe saved MIME path')
    return (PurePosixPath(ATTACHMENTS_FOLDER) / _component(row['slug']) /
            _component(item['record_id']) / PurePosixPath(saved).name).as_posix()


def _retained_views(row: dict, folder: Path, settings: dict) -> tuple[str, str | None]:
    """Reapply recorded half-open ranges to the exact decoded source views."""
    main = row['records'][0]
    parts = {p['mime_path']: p for p in main['mime_parts']}
    def view(path):
        part = parts.get(path)
        if part is None:
            return None
        data = archive_path(folder, part['saved_as']).read_bytes()
        if digest(data) != part['sha256']:
            raise ValueError('Reconstructed body digest differs')
        return decoded_text_from_entry(part, data)[0]
    primary = parts.get(main['primary_body_mime_path'])
    display = parts.get(main['display_body_mime_path'])
    plain = view(primary['mime_path']) if primary and primary['content_type'] == 'text/plain' else None
    rich = view(display['mime_path']) if display and display['content_type'] == 'text/html' else None
    applied = [d for d in row['quotation_decisions'] if d['applied']]
    results = {}
    for kind, value, factory in (('plain', plain, plain_document), ('html', rich, html_document)):
        locations = [d.get('locations', {}).get(kind) for d in applied]
        if value is None:
            if any(locations):
                raise ValueError('Recorded cut has no original view')
            results[kind] = None
            continue
        if any(loc is None for loc in locations):
            raise ValueError('Missing synchronized cut location')
        if not locations:
            results[kind] = value
            continue
        document = factory(value) if kind == 'plain' else factory(
            value, historical_policy=settings['HISTORICAL_EQUIVALENCE_POLICY'],
            max_dom_nodes=settings['MAX_DOM_NODES'], max_dom_depth=settings['MAX_DOM_DEPTH'])
        spans = []
        payload_key, hash_key = (('removed_content', 'removed_content_sha256_utf8') if kind == 'plain' else
                                 ('removed_html_reserialized', 'removed_html_sha256_utf8'))
        for decision, loc in zip(applied, locations, strict=True):
            if loc['decoded_sha256_utf8'] != digest(value.encode('utf8')):
                raise ValueError('Cut decoded source identity differs')
            span = (loc['start'], loc['end_exclusive'])
            fragment = document.project([span])
            if digest(fragment.encode('utf8')) != decision[hash_key]:
                raise ValueError('Reconstructed omitted fragment fingerprint differs')
            # Recreate the same decision shape consumed by the independent
            # cut auditor. Fragment bytes are never retained in the manifest.
            decision[payload_key] = fragment
            spans.append(span)
        results[kind] = document.project(spans, exclude=True)
    return (results['plain'] if results['plain'] is not None else html_visible(results['html'] or ''), results['html'])


def rehydrate(root: Path, scratch: Path, manifest: dict) -> dict:
    """Recreate only transient verification inputs; never write to the archive."""
    prepared = deepcopy(manifest)
    for row in prepared['messages']:
        original = archive_path(root, row['original_path'])
        raw = original.read_bytes()
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        date = get_date(msg)
        if (date.isoformat() if date else None) != row['date_utc']:
            raise ValueError('Source Date disagrees with manifest')
        copy = archive_path(scratch, row['original_path'])
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(raw)
        recorded = row['records']
        main = recorded[0]
        expected_id = 'EML-' + row['sha256'][:16].upper()
        expected_source = {'original_filename': row['filename'], 'slugified_filename': original.name,
                           'bytes': len(raw), 'sha256': digest(raw), 'id': expected_id, 'sequence': row['sequence']}
        if (main['source'] != expected_source or row['subject'] != (header_value(msg, 'Subject') or '(No subject)')
                or row['from'] != header_value(msg, 'From') or row['to'] != header_value(msg, 'To')
                or row['date_original'] != header_value(msg, 'Date')):
            raise ValueError('Source record identity or attribution disagrees with original EML')
        if any(r['record_id'] != f'{expected_id}-M{i:03d}' or r['source'] != expected_source
               for i, r in enumerate(recorded, 1)):
            raise ValueError('Invalid embedded record identity')
        full = scratch / config.SUPPORT_DIR / 'Complete Records' / _component(row['slug'])
        full.mkdir(parents=True)
        rebuilt = []
        # The MIME preservation parser is reused without producing TeX or PDFs.
        archive_record(msg, full, expected_source, _component(main['record_id']), raw,
                       'original EML bytes', main['generated_utc'], rebuilt, False, write_sources=False)
        keys = ('record_id', 'mime_path_in_source', 'record_representation', 'record_representation_sha256',
                'record_representation_bytes', 'source', 'mime_parts', 'primary_body_mime_path', 'display_body_mime_path')
        if len(rebuilt) != len(recorded) or any(any(a[k] != b[k] for k in keys) for a,b in zip(rebuilt, recorded)):
            raise ValueError('Reconstructed MIME inventory differs from recorded source')
        expected = {(r['record_id'], p['mime_path']): p for r in rebuilt for p in r['mime_parts']
                    if p.get('saved_as') and p['attachment_or_inline_resource']}
        for item in row['attachments']:
            key = (item['record_id'], item['mime_path'])
            part = expected.pop(key, None)
            if part is None or any(item.get(k) != v for k,v in part.items()):
                raise ValueError('Attachment identity disagrees with source MIME')
            if item['archive_path'] != attachment_path(row, item):
                raise ValueError('Incorrect master archive attachment path')
            source = archive_path(root, item['archive_path'])
            actual = archive_path(full / _component(item['record_id']), part['saved_as'])
            if source.read_bytes() != actual.read_bytes():
                raise ValueError('Published attachment differs from original MIME payload')
            target = archive_path(scratch, item['archive_path'])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        if expected:
            raise ValueError('Missing extracted attachments')
        folder = full / _component(main['record_id'])
        # The legacy projection adapter uses this pointer only to find the
        # temporary MIME folder; it never reads a TeX file.
        row['full_tex_path'] = (folder / 'record.tex').relative_to(scratch).as_posix()
        plain, rich = _retained_views(row, folder, manifest['effective_config'])
        retained = scratch / config.SUPPORT_DIR / 'Verification' / 'Retained Bodies'
        retained.mkdir(parents=True, exist_ok=True)
        for kind, value, suffix in (('plain', plain, '.txt'), ('html', rich, '.html')):
            path = retained / (_component(row['slug']) + suffix)
            row['retained_' + kind + '_path'] = None
            if value is not None:
                path.write_bytes(value.encode('utf8'))
                row['retained_' + kind + '_path'] = path.relative_to(scratch).as_posix()
        if retained_body_fingerprints(scratch, row) != row['retained_body_fingerprints']:
            raise ValueError('Reconstructed retained body fingerprint differs')
    config_path = f'{config.SUPPORT_DIR}/Verification/effective_config.json'
    write_json(scratch / config_path, manifest['effective_config'])
    prepared['files'] = [{'path': config_path}]
    return prepared
