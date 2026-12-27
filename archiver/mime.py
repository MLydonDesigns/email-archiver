# SPDX-License-Identifier: AGPL-3.0-only
"""Preserve original EML and MIME representations, then select trustworthy body views."""
from __future__ import annotations

from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from pathlib import Path
from typing import Literal
from .models import MessageRow, MimePart, MimeRecord, SourceInfo
from email.parser import BytesParser
import re
import shutil

from . import config
from .common import message_ids, safe_name, sha
from .html import html_visible, plain_rich_tex, rich_html_tex
from .metadata import filename_metadata, get_date, header_value
from .storage import read_source_bytes
from .tex import ARCHIVE_PREAMBLE, archive_escape, compile_archive, field, para_lines

def raw_header_block(data: bytes) -> str:
    """Read the header block up to the first empty line, preserving original folding."""
    # Preserve the top-level header bytes in source.eml. The PDF shows a textual view.
    match = re.search(rb'\r\n\r\n|\n\n|\r\r', data)
    block = data[:match.start()] if match else data
    return block.decode('utf-8', errors='backslashreplace')


def _decode_payload(data: bytes, charset: str) -> tuple[str, Literal['invalid_bytes', 'unknown_charset'] | None]:
    """Use the declared charset, exposing undecodable bytes instead of dropping them."""
    try:
        return data.decode(charset), None
    except LookupError:
        return data.decode('utf-8', errors='backslashreplace'), 'unknown_charset'
    except UnicodeError:
        return data.decode(charset, errors='backslashreplace'), 'invalid_bytes'


def decoded_text(part: EmailMessage, data: bytes) -> tuple[str, str | None]:
    """Decode a MIME text part for display and report any fallback or escaped bytes."""
    charset = part.get_content_charset() or 'ascii'
    text, issue = _decode_payload(data, charset)
    if issue == 'invalid_bytes':
        return text, f'Decoding issue for declared charset {charset}; undecodable bytes shown as escapes.'
    if issue == 'unknown_charset':
        return text, f'Unknown charset {charset}; UTF-8 with byte escapes used for display.'
    return text, None


def part_defects(part: EmailMessage) -> list[str]:
    """Convert parser diagnostics into strings that can travel with a MIME part."""
    return [type(d).__name__ + (': ' + str(d) if str(d) else '') for d in part.defects]


def archive_record(
    msg: EmailMessage, root: Path, source_info: SourceInfo, record_id: str,
    source_bytes: bytes, basis: str, stamp: str, records: list[MimeRecord],
    compile_pdf: bool, mime_path: str = "1", *, write_sources: bool = True,
) -> MimeRecord:
    """Preserve one message and its MIME tree before any reading-copy omissions."""
    folder = root / record_id
    folder.mkdir()
    payload_dir = folder / 'parts'
    payload_dir.mkdir()
    record: MimeRecord = {'record_id': record_id, 'mime_path_in_source': mime_path, 'record_representation': basis,
              'record_representation_sha256': sha(source_bytes), 'record_representation_bytes': len(source_bytes),
              'source': source_info, 'generated_utc': stamp, 'mime_parts': [], 'warnings': []}
    records.append(record)
    if basis != 'original EML bytes':
        (folder / 'embedded-reserialized.eml').write_bytes(source_bytes)
    views: list[_BodyView] = []
    def walk(part: EmailMessage, path: str, parent_attachment: bool = False) -> None:
        # A nested text part inside an attachment belongs to that attachment.
        # Propagate the flag so it cannot become the enclosing email's body.
        typ = part.get_content_type()
        disp = part.get_content_disposition()
        is_attachment = parent_attachment or disp == 'attachment' or bool(part.get_filename())
        entry: MimePart = {'mime_path': path, 'content_type': typ, 'disposition': disp, 'filename': part.get_filename(), 'attachment_or_inline_resource': bool(is_attachment or part.get('Content-ID') or typ in ('message/rfc822', 'message/global')),
                 'content_id': str(part.get('Content-ID', '')) or None, 'charset': part.get_content_charset(),
                 'headers': [[k, v] for k, v in part.raw_items()], 'defects': []}
        record['mime_parts'].append(entry)
        if typ in ('message/rfc822', 'message/global') and part.is_multipart():
            # The parser exposes the enclosed email as a new message object.
            # Label its serialized bytes separately from the original EML.
            data = part.as_bytes(policy=policy.SMTP)
            representation = 'reserialized MIME wrapper (not original byte slice)'
            entry['embedded_records'] = []
            for i, child in enumerate(part.iter_parts(), 1):
                cid = f'{source_info["id"]}-M{len(records)+1:03d}'
                entry['embedded_records'].append(cid)
                archive_record(child, root, source_info, cid, child.as_bytes(policy=policy.SMTP),
                               'reserialized embedded message (not original byte slice)', stamp, records, compile_pdf,f'{path}.{i}', write_sources=write_sources)
        elif part.is_multipart():
            entry['representation'] = 'MIME container; retained in original EML'
            for i, child in enumerate(part.iter_parts(), 1):
                walk(child,f'{path}.{i}', is_attachment)
            entry['defects'] = part_defects(part)
            return
        else:
            data = part.get_payload(decode=True)
            representation = 'transfer-decoded payload'
            if data is None:
                data = part.as_bytes(policy=policy.SMTP)
                representation = 'reserialized MIME part (not original byte slice)'
                record['warnings'].append(f'{path}: no decoded byte payload; MIME part reserialized.')
        ext = {'text/plain': '.txt', 'text/html': '.html', 'message/rfc822': '.eml', 'message/global': '.eml'}.get(typ, '.bin')
        fn = path.replace('.', '-') + '-' + safe_name(part.get_filename() or 'payload' + ext)
        dest = payload_dir / fn
        dest.write_bytes(data)
        entry.update({'representation': representation, 'bytes': len(data), 'sha256': sha(data), 'saved_as': dest.relative_to(folder).as_posix(), 'defects': part_defects(part)})
        if typ in ('text/plain', 'text/html') and not is_attachment and representation == 'transfer-decoded payload':
            txt, warning = decoded_text(part, data)
            if warning:
                record['warnings'].append(f'{path}: {warning}')
            views.append(_BodyView(path, typ, txt))
    walk(msg, mime_path)
    for entry in record['mime_parts']:
        for defect in entry['defects']:
            record['warnings'].append(f'{entry["mime_path"]}: MIME parser reported {defect}')
    if not views:
        record['warnings'].append('No eligible text/plain or text/html message body was found.')
    # Preserve every eligible view. Prefer plain text for character offsets
    # and rich HTML for display, with either usable on its own.
    comparison_view = next((v for v in views if v.content_type == 'text/plain'), views[0] if views else None)
    preferred = next((v for v in views if v.content_type == 'text/html'), comparison_view)
    record['primary_body_mime_path'] = comparison_view.mime_path if comparison_view else None
    record['display_body_mime_path'] = preferred.mime_path if preferred else None
    if write_sources:
        tex = _write_complete_tex(msg, folder, record, source_bytes, views, preferred)
        if compile_pdf:
            compile_archive(tex, record)
    elif compile_pdf:
        raise ValueError("Cannot compile a record without writing its source")
    return record


@dataclass(frozen=True)
class _BodyView:
    """One decoded, eligible body representation in the saved MIME tree."""

    mime_path: str
    content_type: str
    text: str


def _write_complete_tex(
    msg: EmailMessage, folder: Path, record: MimeRecord, source_bytes: bytes,
    views: list[_BodyView], preferred: _BodyView | None,
) -> Path:
    """Write every eligible body and the technical inventory to complete-record TeX."""
    source_info = record['source']
    record_id = record['record_id']
    mime_path = record['mime_path_in_source']
    basis = record['record_representation']
    stamp = record['generated_utc']
    subject = str(msg.get('Subject', '(subject not supplied)'))
    lines = [ARCHIVE_PREAMBLE, r'\newcommand{\RecordID}{' + archive_escape(record_id) + '}', r'\begin{document}',
             r'{\sffamily\small\bfseries EMAIL RECORD\par}\vspace{5pt}',
             r'{\LARGE\bfseries ' + archive_escape(subject) + r'\par}', r'\vspace{8pt}\hrule\vspace{5pt}']
    for name in ('From', 'Sender', 'To', 'Cc', 'Bcc', 'Date', 'Reply-To', 'Message-ID', 'In-Reply-To', 'References'):
        vals = msg.get_all(name, [])
        if vals or name in ('From', 'To', 'Cc', 'Bcc', 'Date', 'Message-ID'):
            lines.append(field(name, header_value(msg, name) if vals else '(not supplied in record)'))
    lines += [r'\vspace{8pt}\hrule', r'\recordsection{Message Body}']
    if preferred:
        label = f'MIME part {preferred.mime_path} | {preferred.content_type}'
        if preferred.content_type == 'text/html':
            label += ' | rich-text rendering; see preserved HTML'
        lines += [r'\recordnote{' + archive_escape(label) + '}', rich_html_tex(preferred.text) if preferred.content_type == 'text/html' else plain_rich_tex(preferred.text)]
    else:
        lines += [r'\recordnote{No readable body was selected. See the MIME inventory and preserved source.}']
    count = sum('saved_as' in e for e in record['mime_parts'])
    lines += [r'\recordsection{End of Displayed Message}', r'\recordnote{' + archive_escape(f'{count} MIME payload file(s) preserved in this record folder. Additional body representations, if present, and technical metadata follow.') + '}']
    attachments = [e for e in record['mime_parts'] if e['attachment_or_inline_resource'] and e.get('saved_as')]
    if attachments:
        lines += [r'\parttitle{Attachment and Inline Resource Summary}']
        for e in attachments:
            lines.append(field('Part ' + e['mime_path'], (e['filename'] or '(unnamed)') + ' | ' + e['content_type'] + ' | ' + str(e['bytes']) + ' bytes in saved representation'))
    for view in views:
        path, typ, txt = view.mime_path, view.content_type, view.text
        if preferred and path == preferred.mime_path:
            continue
        lines += [r'\clearpage', r'\recordsection{Additional Body Representation}', r'\recordnote{' + archive_escape(f'MIME part {path} | {typ} | '+('rich-text rendering; HTML preserved separately' if typ == 'text/html' else 'decoded text; retained without deduplication')) + '}', rich_html_tex(txt) if typ == 'text/html' else plain_rich_tex(txt)]
    lines += [r'\clearpage', r'{\sffamily\small\bfseries ARCHIVAL APPENDIX\par}', r'\recordsection{Source and Integrity}',
              r'\recordnote{The following fields are generated by the conversion utility. They are not statements made by the email sender.}',
              field('Sequence', source_info['sequence']), field('Source File', source_info['original_filename']), field('Archived Filename', source_info['slugified_filename']), field('Source Bytes',f"{source_info['bytes']:,}"), field('Source SHA-256', source_info['sha256']),
              field('Record ID', record_id), field('MIME Path', mime_path), field('Representation', basis), field('Record SHA-256', record['record_representation_sha256']), field('Generated UTC', stamp), field('Utility Version', config.CONVERTER_VERSION),
              r'\recordnote{Original bytes are retained as source.eml in the enclosing full-record folder. Hashes identify bytes, not sender authenticity or delivery. For embedded messages, reserialized bytes are expressly distinguished from the original source.}',
              r'\recordsection{Processing Notes}']
    for warning in record['warnings'] or ['No MIME parser or text decoding warning was recorded before typesetting.']:
        lines += para_lines(warning)
    lines += [r'\recordnote{Display wraps long lines and normalizes line endings and tabs. Control characters may be shown as code points. HTML is rendered with supported formatting; remote content is never fetched. Attachments are preserved separately, not rendered. Review the compilation log and manifest for typesetting warnings.}',
              r'\recordsection{Complete Message Headers}', r'\recordnote{Header order and folding shown from the record byte representation; non-UTF-8 bytes are displayed as escapes. Source bytes remain authoritative.}'] + para_lines(raw_header_block(source_bytes), True)
    lines += [r'\recordsection{MIME and Attachment Inventory}', r'\recordnote{All traversed MIME parts are listed, including body alternatives, containers, inline resources and attachments. Hashes refer to the saved representation indicated.}']
    for e in record['mime_parts']:
        lines += [r'\parttitle{' + archive_escape(f"Part {e['mime_path']}  |  {e['content_type']}") + '}']
        for k, label in [('filename', 'Filename'), ('disposition', 'Disposition'), ('content_id', 'Content-ID'), ('charset', 'Charset'), ('representation', 'Representation'), ('saved_as', 'Saved Path'), ('bytes', 'Bytes'), ('sha256', 'SHA-256')]:
            if e.get(k) is not None:
                lines.append(field(label, str(e[k])))
        if e.get('embedded_records'):
            lines.append(field('Child Records', ', '.join(e['embedded_records'])))
        if e['mime_path'] != mime_path:
            lines += [r'\recordnote{Part headers (as parsed):}'] + para_lines('\n'.join(f'{k}: {v}' for k, v in e['headers']), True)
    lines += [r'\end{document}']
    tex = folder / 'record.tex'
    tex.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return tex



def load_message(seq: str, path: Path, root: Path, stamp: str, compile_full: bool) -> MessageRow:
    """Save both original byte copies and prepare one row for matching and display."""
    raw = read_source_bytes(path)
    digest = sha(raw)
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    naming = filename_metadata(msg, seq)
    name = naming['slug']
    original = root / config.RAW_DIR /f'{name}.eml'
    with original.open('xb') as stream:
        stream.write(raw)
    full = root / config.SUPPORT_DIR / 'Complete Records' / name
    full.mkdir()
    (full / 'source.eml').write_bytes(raw)
    info = {'original_filename': path.name, 'slugified_filename': original.name,
            'bytes': len(raw), 'sha256': digest,
            'id': f'EML-{digest[:16].upper()}', 'sequence': seq}
    records: list[MimeRecord] = []
    main = archive_record(msg, full, info, info['id'] + '-M001', raw,
                          'original EML bytes', stamp, records, compile_full)
    # Work from the saved payloads. A decoding warning prevents automatic
    # omissions while still allowing the original and its display to be saved.
    body_entry = next((x for x in main['mime_parts'] if x['mime_path'] == main['primary_body_mime_path']), None)
    body = ''
    matchable = False
    if body_entry:
        payload = full / main['record_id'] / body_entry['saved_as']
        body, warning = decoded_text_from_entry(body_entry, payload.read_bytes())
        if body_entry['content_type'] == 'text/html':
            matchable = not warning and not main['warnings']
            body = html_visible(body)
        else:
            # A flowed body, parser defects, malformed decoding, or a non-primary
            # text part are not safe candidates for automatic quote omission.
            part = msg.get_body(preferencelist=('plain',))
            matchable = bool(part is not None and not warning and not main['warnings']
                             and str(part.get_param('format', '')).lower() != 'flowed'
                             and part.get_payload(decode=True) == payload.read_bytes())
    display = next((e for e in main['mime_parts'] if e['mime_path'] == main['display_body_mime_path']), None)
    body_parts = [e for e in main['mime_parts'] if e.get('saved_as') and
                  e['content_type'] in ('text/plain', 'text/html') and not e['attachment_or_inline_resource']]
    if len({p['content_type'] for p in body_parts}) != len(body_parts):
        matchable = False
        main['warnings'].append('Multiple eligible bodies of the same type require review.')
    rich = None
    if display and display['content_type'] == 'text/html':
        rich, warning = decoded_text_from_entry(display, (full / main['record_id'] / display['saved_as']).read_bytes())
        html_part = msg.get_body(preferencelist=('html',))
        matchable = bool(matchable and not warning and html_part is not None and rich.strip() and
                         sha(html_part.get_payload(decode=True) or b'') == display['sha256'])
    attachments = []
    for record in records:
        for entry in record['mime_parts']:
            if not entry['attachment_or_inline_resource'] or not entry.get('saved_as'):
                continue
            src = full / record['record_id'] / entry['saved_as']
            dest_dir = root / config.SUPPORT_DIR / 'Attachments' / name / record['record_id']
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / src.name
            shutil.copyfile(src, dest)
            attachments.append({**entry, 'record_id': record['record_id'],
                                'archive_path': dest.relative_to(root).as_posix()})
    ids = message_ids(header_value(msg, 'Message-ID'))
    date = get_date(msg)
    return {'sequence': seq, 'filename': path.name, 'name': name, 'sha256': digest,
            'bytes': len(raw), 'original_path': original.relative_to(root).as_posix(), **naming,
            'full_record_path': (full / main['record_id'] / 'record.pdf').relative_to(root).as_posix() if compile_full else None,
            'full_tex_path': (full / main['record_id'] / 'record.tex').relative_to(root).as_posix(),
            'records': records, 'attachments': attachments, 'msg': msg,
            'body': body, 'html_body': rich, 'body_path': main['primary_body_mime_path'], 'display_body_path': main['display_body_mime_path'],
            'body_type': body_entry['content_type'] if body_entry else None,
            'matchable': matchable, 'message_id': ids[0] if len(ids) == 1 else None,
            'reply_ids': message_ids(header_value(msg, 'In-Reply-To')),
            'references': message_ids(header_value(msg, 'References')),
            'date_utc': date.isoformat() if date else None, 'warnings': list(naming['naming_warnings']),
            'subject': header_value(msg, 'Subject') or '(No subject)',
            'from': header_value(msg, 'From'), 'to': header_value(msg, 'To'),
            'date_original': header_value(msg, 'Date')}


def decoded_text_from_entry(entry: MimePart, data: bytes) -> tuple[str, str | None]:
    """Reopen a saved MIME view using the complete record's decoding policy."""
    text, issue = _decode_payload(data, entry['charset'] or 'ascii')
    warning = {'invalid_bytes': 'Decoding issue', 'unknown_charset': 'Unknown charset'}.get(issue)
    return text, warning
