# SPDX-License-Identifier: AGPL-3.0-only
"""Source inventory, stable numbering, manifest integrity and transactional publication."""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from email import policy
from email.message import Message
from email.parser import BytesParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from tqdm.auto import tqdm
import json
import os
import re
import shutil
import csv
import stat
import sys

from . import config
from .common import csv_safe_cell, progress, sha, sha_file
from .metadata import get_date
from .models import FileEntry, MessageRow

def create_archive_folders(root: Path) -> None:
    """Create the same directory tree in staging for every rendering mode."""
    (root / config.RAW_DIR).mkdir()
    (root / config.INDIVIDUAL_DIR).mkdir()
    support = root / config.SUPPORT_DIR
    support.mkdir()
    for name in ('LaTeX Sources', 'Complete Records', 'Attachments', 'Verification'):
        (support / name).mkdir()


def publish_individual_pdf(root: Path, row: MessageRow, source: Path) -> None:
    """Pair a final PDF with its EML stem and record the archive-relative path."""
    # In full-only mode the public copy is the complete record. In both other
    # modes it is the condensed reading copy. Never overwrite a colliding stem.
    dest = root / config.INDIVIDUAL_DIR /f"{row['name']}.pdf"
    with source.open('rb') as src, dest.open('xb') as stream:
        shutil.copyfileobj(src, stream)
    row['paired_pdf_path'] = dest.relative_to(root).as_posix()


def write_json(path: Path, obj: object) -> None:
    """Save Unicode and escaped control characters in a human-readable JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=True, indent=2) + '\n', encoding='utf-8')


def _linked(path: Path) -> bool:
    """Reject symbolic links and Windows reparse points, including junctions."""
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0)
                                     & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _safe_tree(root: Path):
    """Walk without descending through reparse points or special directories."""
    seen = set()
    def fail(error):
        raise error
    for current, directories, files in os.walk(root, onerror=fail, followlinks=False):
        for name in sorted(directories + files):
            path = Path(current) / name
            key = path.relative_to(root).as_posix()
            if not _relative_file_path(key) or key.casefold() in seen:
                raise RuntimeError(f'Unsafe or duplicate path: {key!r}')
            seen.add(key.casefold())
            if _linked(path) or not (path.is_dir() or path.is_file()) or (path.is_file() and path.stat().st_nlink > 1):
                raise RuntimeError(f'Unexpected linked archive member or non-regular file: {path}')
            yield path


def file_manifest(root: Path) -> list[FileEntry]:
    """Inventory every saved file except the manifest, which would otherwise hash itself."""
    result = []
    files = []
    for path in sorted(_safe_tree(root)):
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):
            raise RuntimeError(f'Unexpected linked archive member or non-regular file: {path}')
        if path.is_file() and path != root / 'manifest.json':
            files.append(path)
    for p in progress(files, desc='Hashing archive files', unit='file'):
        result.append({'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size,
                       'sha256': sha_file(p)})
    return result


def _relative_file_path(name: object) -> bool:
    """Only accept canonical, archive-relative POSIX paths on every platform."""
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name:
        return False
    path = PurePosixPath(name)
    return (not path.is_absolute() and path.as_posix() == name and name != '.'
            and '..' not in path.parts and not PureWindowsPath(name).drive
            and all(not part.endswith(('.', ' ')) and not re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', part.split('.')[0].rstrip())
                    and not any(ord(c) < 32 or c in '<>"|?*' for c in part) for part in path.parts))


def _verified_inventory(root: Path, entries: list[FileEntry], errors: list[str]) -> dict[str, FileEntry]:
    """Check every file once; never follow a linked archive member."""
    expected: dict[str, FileEntry] = {}
    canonical = set()
    for entry in progress(entries, desc='Verifying archive files', unit='file'):
        name = entry['path']
        if not _relative_file_path(name) or name.casefold() == 'manifest.json' or name.casefold() in canonical:
            errors.append(f'Unsafe or duplicate path: {name!r}')
            continue
        if (type(entry['bytes']) is not int or entry['bytes'] < 0
                or not isinstance(entry['sha256'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', entry['sha256'])):
            errors.append('Invalid file size or digest: ' + name)
            continue
        canonical.add(name.casefold())
        path = root / name
        expected[name] = entry
        if path.resolve() != path or any(_linked(parent) for parent in (path, *path.parents)
                                         if parent != root and root in parent.parents and parent.exists()):
            errors.append('Unsafe linked archive member: ' + name)
        elif (not path.is_file() or path.stat().st_size != entry['bytes']
              or sha_file(path) != entry['sha256']):
            errors.append('Missing or modified: ' + name)
    actual = set()
    for path in _safe_tree(root):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            errors.append('Linked archive member: ' + name)
        elif path.is_file() and name != 'manifest.json':
            actual.add(name)
    errors.extend('Unexpected file: ' + name for name in sorted(actual - expected.keys()))
    errors.extend('Listed path is not a regular archive file: ' + name
                  for name in sorted(expected.keys() - actual))
    return expected


def _check_fingerprint(path: str, digest: str, size: int | None,
                       inventory: dict[str, FileEntry], errors: list[str], label: str) -> None:
    """Compare metadata with an independently checked file inventory."""
    entry = inventory.get(path)
    if (entry is None or not isinstance(digest, str) or entry['sha256'] != digest
            or (size is not None and (type(size) is not int or entry['bytes'] != size))):
        errors.append(f'{label}: {path}')


def _verify_complete_record(row: dict, inventory: dict[str, FileEntry],
                            compile_complete: bool, errors: list[str], *, native: bool = False,
                            compact_native: bool = False) -> None:
    """Check V8 layout-2 source copies, saved MIME representations and attachments.

    This checks recorded fingerprints and cross-references, not whether the MIME
    parser correctly interpreted an email. A trusted manifest is still required.
    """
    records = row['records']
    if not isinstance(records, list) or not records:
        errors.append('Missing complete record for sequence ' + row['sequence'])
        return
    top_source = PurePosixPath(row['full_record_path'] if native else row['full_tex_path'])
    folder = top_source.parent.parent
    if (top_source.name != ('record.pdf' if native else 'record.tex') or top_source.parent.name != records[0]['record_id']
            or folder.name != row['slug']
            or folder.parent.name.casefold() != 'complete records'
            or folder.parent.parent.as_posix().casefold() != config.SUPPORT_DIR.casefold()):
        errors.append('Incorrect complete-record path for sequence ' + row['sequence'])
        return
    expected_pdf = top_source.with_suffix('.pdf').as_posix() if compile_complete else None
    if row.get('full_record_path') != expected_pdf:
        errors.append('Incorrect complete PDF path for sequence ' + row['sequence'])
    duplicate_source = (folder / 'source.eml').as_posix()
    if compact_native:
        if duplicate_source in inventory:
            errors.append('Duplicate top-level EML in compact archive: ' + row['sequence'])
    else:
        _check_fingerprint(duplicate_source, row['sha256'], row['bytes'],
                           inventory, errors, 'Complete source copy mismatch')
    record_ids = set()
    embedded_ids = set()
    attachment_parts = {}
    for index, record in enumerate(records):
        record_id = record['record_id']
        if (not _relative_file_path(record_id) or '/' in record_id or record_id in record_ids):
            errors.append(f'Unsafe or duplicate complete record ID: {record_id!r}')
            continue
        record_ids.add(record_id)
        record_folder = folder / record_id
        if not native and (record_folder / 'record.tex').as_posix() not in inventory:
            errors.append('Missing complete record TeX: ' + record_id)
        if compile_complete and (record_folder / 'record.pdf').as_posix() not in inventory:
            errors.append('Missing complete record PDF: ' + record_id)
        source_info = record['source']
        if (source_info['sha256'] != row['sha256'] or source_info['bytes'] != row['bytes']
                or source_info['sequence'] != row['sequence']):
            errors.append('Inconsistent source identity: ' + record_id)
        if index == 0:
            representation = PurePosixPath(row['original_path']) if compact_native else folder / 'source.eml'
            if record['record_representation'] != 'original EML bytes':
                errors.append('Top-level record is not labelled as original EML: ' + record_id)
        else:
            representation = record_folder / 'embedded-reserialized.eml'
            if record['record_representation'] == 'original EML bytes':
                errors.append('Embedded record incorrectly labelled as original EML: ' + record_id)
        _check_fingerprint(representation.as_posix(), record['record_representation_sha256'],
                           record['record_representation_bytes'], inventory, errors,
                           'Record representation mismatch')
        part_ids = set()
        for part in record['mime_parts']:
            part_id = part['mime_path']
            if part_id in part_ids:
                errors.append(f'Duplicate MIME part: {record_id} / {part_id}')
            part_ids.add(part_id)
            embedded_ids.update(part.get('embedded_records', []))
            saved = part.get('saved_as')
            if saved is None:
                continue
            if not _relative_file_path(saved) or not PurePosixPath(saved).is_relative_to('parts'):
                errors.append(f'Unsafe MIME payload path: {record_id} / {saved!r}')
                continue
            _check_fingerprint((record_folder / saved).as_posix(), part['sha256'], part['bytes'],
                               inventory, errors, 'MIME payload mismatch')
            if part['attachment_or_inline_resource']:
                attachment_parts[(record_id, part_id)] = part
    if embedded_ids != record_ids - {records[0]['record_id']}:
        errors.append('Inconsistent embedded record references for sequence ' + row['sequence'])
    for item in row['attachments']:
        key = (item['record_id'], item['mime_path'])
        original = attachment_parts.pop(key, None)
        if original is None or any(item[k] != original[k] for k in ('sha256', 'bytes', 'saved_as')):
            errors.append(f'Inconsistent attachment reference: {key}')
        expected_attachment = (folder.parent.parent / 'Attachments' / row['slug'] /
                               item['record_id'] / PurePosixPath(item['saved_as']).name).as_posix()
        if item['archive_path'] != expected_attachment:
            errors.append(f'Incorrect attachment copy path: {key}')
        _check_fingerprint(item['archive_path'], item['sha256'], item['bytes'], inventory,
                           errors, 'Attachment copy mismatch')
    if attachment_parts:
        errors.append('Missing attachment inventory entries for sequence ' + row['sequence'])


def _verify_messages(manifest: dict, inventory: dict[str, FileEntry], errors: list[str]) -> None:
    """Check archive metadata without opening paths supplied by message rows."""
    layout = manifest.get('layout_version', 1)
    current_schema = manifest.get('schema_version') == config.ARCHIVE_VERSION
    current_layout = layout in (config.LAYOUT_VERSION, config.TYPST_LAYOUT_VERSION)
    native = layout == config.TYPST_LAYOUT_VERSION
    contract = manifest.get('renderer_artifacts', {}).get('contract_version')
    compact_native = native and contract == 2
    master_only = native and contract == 3
    pdf_dir = config.INDIVIDUAL_DIR if current_layout else '.'
    settings = manifest.get('settings', {})
    messages = manifest.get('messages', [])
    if not isinstance(messages, list) or (current_schema and not messages):
        errors.append('Expected a non-empty message inventory for V8.')
        return
    master = manifest.get('master_pdf_path')
    if current_layout and master and Path(master).parent != Path('.'):
        errors.append('Master PDF must be in the archive root.')
    if current_schema and settings.get('create_master_pdf') and not master:
        errors.append('Missing master PDF path.')
    if master and master not in inventory:
        errors.append('Master PDF missing from manifest.')
    source_paths_seen = set()
    input_paths_seen = set()
    sequences = set()
    last_page = None
    if current_schema and current_layout:
        mode = settings['mode']
        compile_pdfs = settings['compile_pdfs']
        if mode not in {'full', 'individual', 'both'} or type(compile_pdfs) is not bool:
            errors.append('Invalid V8 rendering settings.')
        if native and (settings.get('renderer') != 'typst' or mode != 'both' or not compile_pdfs or not settings.get('create_master_pdf')):
            errors.append('Invalid native Typst archive settings.')
        if not native and settings.get('renderer', 'xelatex') != 'xelatex':
            errors.append('Invalid legacy renderer setting.')
        if type(settings.get('create_master_pdf')) is not bool:
            errors.append('Invalid master rendering setting.')
        if not settings.get('create_master_pdf') and master:
            errors.append('Unexpected master PDF for disabled master rendering.')
        if settings.get('create_master_pdf') and (mode == 'full' or not compile_pdfs):
            errors.append('Master PDF requested without compiled reading copies.')
    for row in messages:
        sequence = row['sequence']
        original_path = row['original_path']
        if current_schema or layout == 1:
            if not isinstance(sequence, str) or not re.fullmatch(r'[0-9]{1,8}', sequence):
                errors.append(f'Invalid source sequence: {sequence!r}')
            elif int(sequence) in sequences:
                errors.append('Duplicate source sequence: ' + sequence)
            else:
                sequences.add(int(sequence))
            input_path = row.get('source_relative_path') or row['filename']
            if not _relative_file_path(input_path):
                errors.append(f'Unsafe source-relative path: {input_path!r}')
            elif input_path.casefold() in input_paths_seen or original_path in source_paths_seen:
                errors.append('Duplicate source path for sequence ' + sequence)
            if isinstance(input_path, str):
                input_paths_seen.add(input_path.casefold())
            source_paths_seen.add(original_path)
        for key in ('full_record_path', 'full_tex_path', 'individual_tex_path', 'individual_pdf_path',
                    'retained_plain_path', 'retained_html_path', 'master_pdf_path'):
            if row.get(key) and row[key] not in inventory:
                errors.append('Unlisted ' + key + ' for record ' + sequence)
        if current_layout:
            if row.get('master_pdf_path') != master:
                errors.append('Inconsistent master PDF path for record ' + sequence)
            if row.get('individual_pdf_path') != row.get('paired_pdf_path') and settings['mode'] != 'full':
                errors.append('Inconsistent individual PDF path for record ' + sequence)
            for key in ('full_record_path', 'full_tex_path', 'individual_tex_path', 'retained_plain_path', 'retained_html_path'):
                if row.get(key) and not Path(row[key].casefold()).is_relative_to(config.SUPPORT_DIR.casefold()):
                    errors.append('Incorrect support path for ' + key + ' in record ' + sequence)
        _check_fingerprint(original_path, row['sha256'], row.get('bytes'), inventory, errors,
                           'Source hash mismatch')
        if manifest.get('schema_version') in {'4.0', '5.0', '5.1', '6.0', '7.0', '7.1', config.ARCHIVE_VERSION}:
            source = Path(original_path)
            if source.parent.as_posix().casefold() != config.RAW_DIR.casefold() or source.stem != row['slug']:
                errors.append('Incorrect EML pairing: ' + sequence)
            if settings['compile_pdfs'] and not master_only:
                pdf = Path(row.get('paired_pdf_path') or 'missing')
                if (pdf.parent.as_posix().casefold() != pdf_dir.casefold() or pdf.stem != source.stem
                        or pdf.suffix != '.pdf' or pdf.as_posix() not in inventory):
                    errors.append('Missing or incorrect PDF pairing: ' + sequence)
        if current_schema and current_layout:
            if master_only:
                if any(row.get(key) is not None for key in ('full_record_path', 'full_tex_path', 'individual_tex_path',
                        'individual_pdf_path', 'paired_pdf_path', 'individual_pages', 'individual_source_path',
                        'full_source_path', 'retained_plain_path', 'retained_html_path')):
                    errors.append('Unexpected per-message artifact pointer: ' + sequence)
            elif mode != 'full':
                required = ['retained_plain_path']
                if not compact_native:
                    required.append('individual_source_path' if native else 'individual_tex_path')
                for key in required:
                    if not row.get(key):
                        errors.append('Missing ' + key + ' for record ' + sequence)
                display = next((part for part in row['records'][0]['mime_parts']
                                if part['mime_path'] == row.get('display_body_path')), None)
                if display and display['content_type'] == 'text/html' and not row.get('retained_html_path'):
                    errors.append('Missing retained HTML for record ' + sequence)
                if compile_pdfs and not row.get('individual_pdf_path'):
                    errors.append('Missing reading PDF for record ' + sequence)
            if master:
                first, end, count = (row['volume_start_page'], row['volume_end_page'], row['individual_pages'])
                if (not all(type(n) is int for n in (first, end)) or first <= 1
                        or (not master_only and (type(count) is not int or count <= 0)) or end < first or (not native and end - first + 1 != count)
                        or (last_page is not None and first != last_page + 1)):
                    errors.append('Inconsistent master page range for record ' + sequence)
                last_page = end
            if not master_only:
                _verify_complete_record(row, inventory, compile_pdfs and mode != 'individual', errors,
                                        native=native, compact_native=compact_native)
    if current_schema:
        raw_files = {name for name in inventory if Path(name).parent.as_posix().casefold() == config.RAW_DIR.casefold()
                     and Path(name).suffix.lower() == '.eml'}
        if raw_files != source_paths_seen:
            errors.append('Raw EML inventory does not correspond to the message inventory.')



def _verify_artifacts(root: Path, manifest: dict, inventory: dict[str, FileEntry], errors: list[str]) -> None:
    """Cross-check verified audit artifacts and actual compiled page relationships."""
    from pypdf import PdfReader
    support = config.SUPPORT_DIR
    # Historical layout-2 folder labels may differ only by case.
    def entry(relative):
        matches = [name for name in inventory if name.casefold() == relative.casefold()]
        if len(matches) != 1:
            errors.append('Missing required artifact: ' + relative)
            return None
        return root / matches[0]
    verification = support + '/Verification/'
    master_only = (manifest.get('layout_version') == config.TYPST_LAYOUT_VERSION
                   and manifest.get('renderer_artifacts', {}).get('contract_version') == 3)
    compact_native = (manifest.get('layout_version') == config.TYPST_LAYOUT_VERSION
                      and manifest.get('renderer_artifacts', {}).get('contract_version') in (2, 3))
    if not master_only:
        entry(verification + 'Processing_Log.txt')
    if not compact_native:
        decisions_path = entry(verification + 'Quotation_Decisions.json')
        omissions_path = entry(verification + 'omitted_content.json')
        entry(verification + 'Repetition_Audit.txt')
        entry(verification + 'converter.py')
    if not master_only:
        audit_path = entry(support + '/Correspondence_Audit.csv')
        index_path = entry(support + '/Correspondence_Index.csv')
    if errors:
        return
    rows = manifest['messages']
    recorded = [d for row in rows for d in row.get('quotation_decisions', [])]
    by_id = {d['segment_id']: d for d in recorded}
    if len(by_id) != len(recorded):
        errors.append('Duplicate quotation decision identifiers')
    applied = [d for d in recorded if d['applied']]
    if not compact_native:
        decisions = json.loads(decisions_path.read_text(encoding='utf-8'))
        omissions = json.loads(omissions_path.read_text(encoding='utf-8'))
        if decisions['version'] != manifest['schema_version'] or omissions['version'] != manifest['schema_version']:
            errors.append('Inconsistent decision schema')
        if (len(decisions['decisions']) != len(recorded)
                or len({d['segment_id'] for d in decisions['decisions']}) != len(recorded)
                or any(by_id.get(d['segment_id']) != d for d in decisions['decisions'])):
            errors.append('Quotation decision records disagree')
        applied = [d for d in decisions['decisions'] if d['applied']]
        if applied != omissions['omissions']:
            errors.append('Applied omission records disagree')
    if (manifest['omission_count'] != len(applied)
            or manifest['pdf_validated_omissions'] != sum(d.get('rendered_omission_validated', False) for d in applied)):
        errors.append('Applied omission records disagree')
    by_sequence = {row['sequence']: row for row in rows}
    for row in rows:
        ds = row.get('quotation_decisions', [])
        row_applied = [d for d in ds if d['applied']]
        if manifest['settings']['mode'] != 'full' and (row.get('omitted_quote') is not bool(row_applied) or row.get('matched_sequence') != (row_applied[0].get('matched_sequence') if row_applied else None)):
            errors.append('Manifest omission summary disagrees: ' + row['sequence'])
        for d in ds:
            if (d['source_sequence'] != row['sequence'] or d['source_sha256'] != row['sha256']
                    or d['source_message_id'] != row['message_id']
                    or type(d['applied']) is not bool or (d['action'] == 'omit') != d['applied']
                    or (d['applied'] and (not d['approved'] or not (d['verified'] or d['manual_override'] == 'omit')))):
                errors.append('Inconsistent omission decision: ' + d['segment_id'])
            if d['applied']:
                ref = by_sequence.get(d['matched_sequence'])
                if not ref or ref['sha256'] != d.get('matched_source_sha256') or ref['message_id'] != d['matched_message_id']:
                    errors.append('Omission reference identity mismatch: ' + d['segment_id'])
                for key, content in (('removed_content_sha256_utf8', 'removed_content'), ('removed_html_sha256_utf8', 'removed_html_reserialized')):
                    if master_only:
                        if content in d:
                            errors.append('Unexpected duplicate omitted fragment: ' + d['segment_id'])
                        # Exact fragment bytes are reconstructed and hashed by
                        # the master-only verifier below.
                    elif key in d and sha(d[content].encode()) != d[key]:
                        errors.append('Omission content hash mismatch: ' + d['segment_id'])
    if master_only:
        if not errors:
            from .typst_rendering.verification import verify_native_artifacts
            verify_native_artifacts(root, manifest, inventory, errors)
        return
    with audit_path.open(encoding='utf-8-sig', newline='') as stream:
        audit = list(csv.DictReader(stream))
    with index_path.open(encoding='utf-8-sig', newline='') as stream:
        index = list(csv.DictReader(stream))
    if len(audit) != len(rows) or len(index) != len(rows):
        errors.append('Inconsistent correspondence index or audit length')
    else:
        for row, a, i in zip(rows, audit, index):
            if (a['Source Sequence'] != row['sequence'] or a['Source SHA-256'] != row['sha256']
                    or a['Omitted Segments'] != str(sum(d['applied'] for d in row.get('quotation_decisions', [])))
                    or a['Historical Segments'] != str(len(row.get('quotation_decisions', [])))
                    or a['PDF Validated Omissions'] != str(sum(d.get('rendered_omission_validated', False) for d in row.get('quotation_decisions', [])))
                    or a['Retained Modified'] != str(sum(d.get('category') == 'RetainedModified' for d in row.get('quotation_decisions', [])))
                    or a['Uncertain Segments'] != str(sum(d.get('outcome') == 'UNCERTAIN' for d in row.get('quotation_decisions', [])))
                    or i['sequence'] != row['sequence'] or i['sha256'] != row['sha256']
                    or any(i[k] != ('' if row.get(k) is None else str(csv_safe_cell(row[k])))
                           for k in ('volume_start_page', 'volume_end_page', 'individual_pages', 'filename', 'source_relative_path', 'original_path', 'slug', 'paired_pdf_path', 'full_record_path', 'full_tex_path', 'individual_pdf_path', 'individual_tex_path', 'master_pdf_path', 'message_id', 'matched_sequence', 'omitted_quote'))):
                errors.append('Inconsistent correspondence index or audit: ' + row['sequence'])
            if manifest.get('layout_version') == config.TYPST_LAYOUT_VERSION:
                if (a.get('Generated PDF Path') != csv_safe_cell(row['paired_pdf_path'])
                        or a.get('Master PDF Path') != csv_safe_cell(row['master_pdf_path'])
                        or a.get('Typst Verified Omission Applications') != str(row['typst_application_verified'])
                        or any(i.get(k) != (csv_safe_cell(row.get(k)) or '') for k in ('individual_source_path', 'full_source_path'))):
                    errors.append('Inconsistent native audit/index paths: ' + row['sequence'])
    if not manifest['settings']['compile_pdfs']:
        return
    if manifest.get('layout_version') == config.TYPST_LAYOUT_VERSION:
        from .typst_rendering.verification import verify_native_artifacts
        verify_native_artifacts(root, manifest, inventory, errors)
        return
    master_name = manifest.get('master_pdf_path')
    try:
        from contextlib import ExitStack
        with ExitStack() as stack:
            def reader(name):
                return PdfReader(stack.enter_context((root / name).open('rb')))
            master = reader(master_name) if master_name else None
            index_pdf = entry(support + '/Volume_Index.pdf') if master else None
            if master and index_pdf is None:
                return
            index = reader(index_pdf.relative_to(root).as_posix()) if master else None
            index_pages = len(index.pages) if index else 0
            if master:
                if any(page.extract_text() != master.pages[i].extract_text() for i, page in enumerate(index.pages)):
                    errors.append('Master index content mismatch')
                expected_destinations = [0] + [r['volume_start_page'] - 1 for r in rows]
                destinations = [master.get_destination_page_number(d) for d in master.outline]
                if destinations != expected_destinations or rows[0]['volume_start_page'] != index_pages + 1 or rows[-1]['volume_end_page'] != len(master.pages):
                    errors.append('Master PDF page ranges or bookmarks disagree')
            for row in rows:
                if manifest['settings']['mode'] == 'full':
                    if not len(reader(row['full_record_path']).pages):
                        errors.append('Complete PDF has no pages: ' + row['sequence'])
                    if inventory[row['paired_pdf_path']]['sha256'] != inventory[row['full_record_path']]['sha256']:
                        errors.append('Full-mode paired PDF differs from complete record')
                    continue
                pdf = reader(row['individual_pdf_path'])
                if len(pdf.pages) != row['individual_pages']:
                    errors.append('Actual PDF page count mismatch: ' + row['sequence'])
                if master and all(0 <= i < len(master.pages) for i in range(row['volume_start_page']-1, row['volume_end_page'])):
                    for individual, i in zip(pdf.pages, range(row['volume_start_page']-1, row['volume_end_page'])):
                        if individual.extract_text() != master.pages[i].extract_text():
                            errors.append('Master PDF content mismatch: ' + row['sequence'])
                            break
    except Exception as exc:
        errors.append(f'Cannot verify PDF relationships: {exc}')

def _load_verified_manifest(root: Path) -> tuple[dict, str]:
    """Read once, verify this exact manifest, and return its SHA-256 for publication."""
    if not root.is_dir() or _linked(root) or root.resolve() != root:
        raise RuntimeError(f'Unsafe archive root: {root}')
    manifest_path = root / 'manifest.json'
    errors: list[str] = []
    try:
        if not manifest_path.is_file() or _linked(manifest_path) or manifest_path.stat().st_nlink > 1:
            raise RuntimeError(f'Verification failed: manifest must be a regular file: {manifest_path}')
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, dict) or not isinstance(manifest['files'], list):
            raise ValueError('Expected a manifest object with a file inventory')
        schema = manifest.get('schema_version')
        if schema not in {'4.0', '5.0', '5.1', '6.0', '7.0', '7.1', '8.0'}:
            raise RuntimeError(f'Unsupported archive schema: {schema!r}')
        layout = manifest.get('layout_version', 1)
        if type(layout) is not int or layout not in (1, 2, 3) or (layout in (2, 3) and schema != '8.0'):
            raise RuntimeError(f'Unsupported schema/layout combination: {schema!r}/{layout!r}')
        if not manifest['files'] or not isinstance(manifest['messages'], list) or not manifest['messages']:
            raise ValueError('Expected non-empty message inventory and file inventory')
        settings = manifest['settings']
        if not isinstance(settings, dict) or type(settings['compile_pdfs']) is not bool or ('mode' in settings and settings['mode'] not in {'both', 'full', 'individual'}):
            raise ValueError('Invalid rendering settings')
        if manifest.get('status') not in {'complete', 'completed_with_warnings'}:
            raise RuntimeError('Archive did not complete.')
        # Inspect the complete tree before hashing any declared path.
        list(_safe_tree(root))
        inventory = _verified_inventory(root, manifest['files'], errors)
        _verify_messages(manifest, inventory, errors)
        if not errors and layout in (2, 3):
            _verify_artifacts(root, manifest, inventory, errors)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise RuntimeError(f'Verification failed: malformed manifest at {manifest_path}: {exc}') from exc
    if errors:
        raise RuntimeError('Verification failed:\n' + '\n'.join(errors))
    # Detect a manifest replaced during verification. This does not make the
    # entire directory transaction atomic against unrelated external writers.
    if manifest_path.is_symlink() or sha_file(manifest_path) != sha(raw):
        raise RuntimeError('Manifest changed during verification: ' + str(manifest_path))
    tqdm.write(f'Verified {len(inventory)} files against manifest. Status: {manifest["status"]}.')
    return manifest, sha(raw)


def verify_archive(folder: Path | str) -> bool:
    """Verify file bytes and manifest consistency; raise on failure, return True on success.

    Legacy layouts retain their historical pairing rules. Layout 3 also
    reconstructs the native source projection and checks actual PDF content
    and recorded cut application. Historical eligibility is not reevaluated.
    No authenticity claim is made.
    """
    root = Path(folder).absolute()
    if root.resolve() != root or _linked(root):
        raise RuntimeError(f'Unsafe linked archive root: {root}')
    _load_verified_manifest(root)
    return True


@dataclass(frozen=True)
class ArchiveVersion:
    """State needed to verify and back up the version read before a rebuild."""
    digest: str
    messages: list[dict]
    backup: Path
    layout: int
    settings: dict | None = None
    effective: dict | None = None


def previous_archive(root: Path) -> ArchiveVersion | None:
    """Only rotate a verified V8 archive, never an unrelated directory or link."""
    if root.is_symlink() or root.resolve() != root or (root.exists() and _linked(root)):
        raise FileExistsError(f'Archive destination cannot be a link or junction: {root}')
    if not root.exists():
        return None
    try:
        manifest, digest = _load_verified_manifest(root)
        if manifest['schema_version'] != config.ARCHIVE_VERSION or not manifest['messages']:
            raise ValueError('Expected a non-empty V8 archive')
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise FileExistsError(f'Cannot safely update {root}. Existing files left intact. {exc}') from exc
    number = 1
    backup = root.with_name(f'outputs-{number:04d}')
    while backup.exists() or backup.is_symlink():
        number += 1
        backup = root.with_name(f'outputs-{number:04d}')
    effective = next((e['path'] for e in manifest['files'] if e['path'].casefold() ==
                      (config.SUPPORT_DIR + '/Verification/effective_config.json').casefold()), None)
    effective_data = manifest.get('effective_config') if manifest.get('renderer_artifacts', {}).get('contract_version') == 3 else None
    if effective:
        raw = (root / effective).read_bytes()
        expected = next(e for e in manifest['files'] if e['path'] == effective)
        if sha(raw) != expected['sha256']:
            raise RuntimeError('Predecessor effective configuration changed during verification')
        effective_data = json.loads(raw)
    return ArchiveVersion(digest, manifest['messages'], backup, manifest.get('layout_version', 1),
                          manifest['settings'], effective_data)


def source_paths(folder: Path) -> list[Path]:
    """Prune archive trees before descent, including incomplete staging folders."""
    paths = []
    def fail(error):
        raise error
    for current, directories, files in os.walk(folder, onerror=fail):
        base = Path(current)
        resolved_base = base.resolve()
        directories[:] = [name for name in directories if config.RECURSIVE
                          and not re.fullmatch(r'outputs(?:-\d+)?', name, re.I)
                          and not name.startswith(('.email-archive-v8-', '.v8-'))
                          and not (base / name / 'manifest.json').is_file()
                          and not _linked(base / name)
                          and (base / name).resolve() == resolved_base / name]
        paths.extend(base / name for name in files if name.lower().endswith('.eml'))
    return sorted(paths)


def check_source_file(path: Path) -> None:
    """Reject links, special files and oversized source files before opening them."""
    if not path.is_file() or _linked(path) or path.stat().st_nlink > 1:
        raise ValueError(f'Source must be a regular, non-linked EML file: {path}')
    if path.stat().st_size > config.MAX_SOURCE_BYTES:
        raise ValueError('Source exceeds configured byte limit: ' + path.name)


def read_source_bytes(path: Path) -> bytes:
    """Read a source without exceeding its configured byte limit, even if it grew."""
    check_source_file(path)
    with path.open('rb') as stream:
        data = stream.read(config.MAX_SOURCE_BYTES + 1)
    if len(data) > config.MAX_SOURCE_BYTES:
        raise ValueError('Source exceeds configured byte limit: ' + path.name)
    return data


@dataclass(frozen=True)
class ArchiveSource:
    """Input fingerprint and header used to plan a stable sequence before rendering."""
    path: Path
    digest: str
    header: Message
    sequence: str = ''
    auto_numbered: bool = False


def collect_sources(input_dir: Path, previous: ArchiveVersion | None, *,
                    fingerprints: dict[Path, str] | None = None) -> list[ArchiveSource]:
    """Freeze prior IDs and assign additions; optionally capture every input digest.

    Include byte-identical exports skipped during updates in the digest map, so
    publication can detect a duplicate that becomes a different message.
    """
    old = {}
    if previous:
        for row in previous.messages:
            key = Path(row.get('source_relative_path') or row['filename'])
            if key in old or not re.fullmatch(r'\d+', row['sequence']):
                raise ValueError('Ambiguous archive source paths or sequence numbers')
            old[key] = row
    numbered = {}
    additions = []
    known = {row['sha256'] for row in old.values()}
    for path in progress(source_paths(input_dir), desc='Checking source emails', unit='email'):
        data = read_source_bytes(path)
        digest = sha(data)
        if fingerprints is not None:
            fingerprints[path] = digest
        key = path.relative_to(input_dir)
        prior = old.pop(key, None)
        if prior and digest != prior['sha256']:
            raise ValueError(f'Previously archived source changed: {key}. Restore its original bytes before updating.')
        # A second download can have a new filename and identical bytes.
        # Different bytes with the same Message-ID still need separate records.
        if previous and not prior and digest in known:
            tqdm.write(f'Skipping byte-identical copy: {key}')
            continue
        known.add(digest)
        msg = BytesParser(policy=policy.default).parsebytes(data, headersonly=True)
        msg.set_payload(None)  # The header-only parser also returns the unparsed body.
        source = ArchiveSource(path, digest, msg)
        # Exporter suffixes such as "-2" are not sequence assignments. Once
        # published, only the manifest assigns existing IDs, regardless of names.
        match = None if previous else re.search(config.SEQUENCE_PATTERN, path.stem)
        label = prior['sequence'] if prior else match.group(1) if match else ''
        if not label:
            additions.append(source)
            continue
        if not re.fullmatch(r'[0-9]{1,8}', label):
            raise ValueError(f'SEQUENCE_PATTERN captured a non-numeric sequence in {path.name}: {label!r}')
        number = int(label)
        if number in numbered:
            raise ValueError(f'Duplicate sequence {number}: {numbered[number].path.name}, {path.name}')
        numbered[number] = replace(source, sequence=label,
                                   auto_numbered=bool(prior and prior.get('auto_numbered')))
    if old:
        raise ValueError('Previously archived source missing. Restore before updating: ' + ', '.join(map(str, old)))
    if not numbered and not additions:
        raise ValueError('No .eml files found. Check INPUT_DIR.')
    width = max([config.SEQUENCE_WIDTH] + [len(s.sequence) for s in numbered.values()])
    if not previous:
        numbered = {n: replace(s, sequence=str(n).zfill(width)) for n, s in numbered.items()}
    def chronological(source):
        date = get_date(source.header)
        return date is None, date, source.path
    additions.sort(key=chronological)
    start = max(numbered, default=-1) + 1
    if previous and additions and start + len(additions) - 1 >= 10 ** max(len(r['sequence']) for r in previous.messages):
        raise ValueError('Sequence capacity exceeded; explicit identity migration required.')
    for number, source in enumerate(additions, start):
        numbered[number] = replace(source, sequence=str(number).zfill(width), auto_numbered=True)
    return [numbered[n] for n in sorted(numbered)]


def publish_archive(staged: Path, current: Path, previous: ArchiveVersion | None) -> None:
    """Serialize the two same-directory renames and roll back a failed promotion."""
    lock = current.parent / '.email-archive-v8-publish'
    lock.mkdir()
    try:
        if previous:
            # Compilation may have taken minutes. Recheck both the manifest
            # and the inventoried files before moving the current directory.
            if current.resolve() != current or current.is_symlink():
                raise RuntimeError('The existing archive changed during generation. Re-run the update.')
            _, digest = _load_verified_manifest(current)
            if digest != previous.digest:
                raise RuntimeError('The existing archive changed during generation. Re-run the update.')
            if previous.backup.exists() or previous.backup.is_symlink():
                raise FileExistsError(f'Backup destination already exists: {previous.backup}')
            current.rename(previous.backup)
        try:
            if current.exists() or current.is_symlink():
                raise FileExistsError(f'Archive destination appeared during processing: {current}')
            staged.rename(current)
        except BaseException:
            # If promotion failed after the backup rename, restore the last
            # verified folder unless another process has occupied its path.
            if previous and (current.exists() or current.is_symlink()):
                print(f'Rollback not attempted: destination {current} is occupied; predecessor at {previous.backup}, staging at {staged}', file=sys.stderr)
            elif previous:
                try:
                    previous.backup.rename(current)
                except OSError as rollback_error:
                    print(f'Rollback failed: {rollback_error}; predecessor at {previous.backup}, staging at {staged}', file=sys.stderr)
            raise
    finally:
        primary = sys.exc_info()[0] is not None
        try:
            lock.rmdir()
        except OSError as cleanup_error:
            print(f'Publication lock cleanup failed at {lock}: {cleanup_error}', file=sys.stderr)
            if not primary:
                raise
    if previous:
        tqdm.write(f'Previous archive preserved: {previous.backup}')
