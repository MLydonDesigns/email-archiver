# SPDX-License-Identifier: AGPL-3.0-only
"""Render reading copies, generate the page index and assemble the correspondence volume."""
from __future__ import annotations

from pathlib import Path
from .models import MessageRow, QuotationDecision
from datetime import datetime
from datetime import timezone
from email.message import Message
from pypdf import PdfReader
from pypdf import PdfWriter
from tqdm.auto import tqdm
import csv
import re

from . import config
from .common import csv_safe_cell, progress
from .storage import publish_individual_pdf
from .html import plain_rich_tex, rich_html_tex, signature_display_map, signature_resources, presentation_issue, style_map
from .metadata import header_value, subject_slug
from .tex import ARCHIVE_PREAMBLE, archive_escape, compile_archive, display_safe, field, para_lines

def write_individual(root: Path, row: MessageRow, omission: list[QuotationDecision], compile_pdf: bool) -> None:
    """Save the retained bodies and render the condensed copy for a single email."""
    rid = 'EMAIL ' + row['sequence']
    # The existing archival typography, with explicit reading-copy labelling.
    pre = ARCHIVE_PREAMBLE.replace('Archival Rendering', 'Reading Copy')
    lines = [pre, r'\newcommand{\RecordID}{' + archive_escape(rid) + '}', r'\begin{document}',
             r'{\sffamily\small\bfseries CONDENSED CORRESPONDENCE RECORD\par}\vspace{5pt}',
             r'{\LARGE\bfseries ' + archive_escape(row['subject']) + r'\par}', r'\vspace{8pt}\hrule\vspace{5pt}']
    for name in ('From', 'Sender', 'To', 'Cc', 'Bcc', 'Date', 'Reply-To', 'Message-ID', 'In-Reply-To', 'References'):
        v = header_value(row['msg'], name)
        if v or name in ('From', 'To', 'Cc', 'Bcc', 'Date', 'Message-ID'):
            lines.append(field(name, v or '(not supplied in source)'))
    if row.get('reply_sequences'):
        lines.append(field('Reply Record(s)', ', '.join(row['reply_sequences'])))
    lines += [r'\vspace{8pt}\hrule', r'\recordsection{Message Body}']
    text = row.get('reading_body', row['body'])
    html = row['_retained'].html
    # Save the same views that feed the renderer. The independent audit reads
    # them back from disk and checks the resulting PDF against them.
    retained_dir = root / config.SUPPORT_DIR / 'Verification' / 'Retained Bodies'
    retained_dir.mkdir(parents=True, exist_ok=True)
    plain_file = retained_dir / (row['name'] + '.txt')
    plain_file.write_bytes(text.encode('utf8'))
    row['retained_plain_path'] = plain_file.relative_to(root).as_posix()
    if html is not None:
        html_file = retained_dir / (row['name'] + '.html')
        html_file.write_bytes(html.encode('utf8'))
        row['retained_html_path'] = html_file.relative_to(root).as_posix()
    signature_items, signature_nodes = signature_resources(row)
    row['signature_images'] = [{'mime_path': x['mime_path'], 'sha256': x['sha256'], 'filename': x['filename'], 'reading_mode': config.SIGNATURE_IMAGE_MODE} for x in signature_items]
    if html:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, 'html.parser')
        styles = style_map(soup)
        presentation_warnings = set(styles[None])
        for tag in soup.find_all(True):
            issue = presentation_issue(tag, styles[id(tag)])
            if issue:
                presentation_warnings.add(issue)
            if tag.name in {'td', 'th'} and (tag.get('rowspan') or tag.get('colspan')):
                presentation_warnings.add('Table cell spans retained in source; simplified table rendering requires review')
        row['warnings'].extend(sorted(presentation_warnings))
        lines.append(rich_html_tex(html, signature_display=signature_display_map(root, signature_items, signature_nodes)))
    elif text:
        lines.append(plain_rich_tex(text))
    else:
        lines.append(r'\recordnote{No readable body was selected; consult the complete record.}')
    listed = [item for item in row['attachments'] if item not in signature_items or config.SIGNATURE_IMAGE_MODE == 'list']
    if listed:
        lines += [r'\recordsection{Attachments and Inline Resources}']
        for item in listed:
            lines.append(field('MIME ' + item['mime_path'], (item['filename'] or '(unnamed)') + ' | ' + item['content_type'] + ' | ' + str(item['bytes']) + ' bytes | ' + item['record_id']))
        lines += [r'\recordnote{Saved separately in the archive; attachment contents are not rendered in this PDF.}']
    lines += [r'\recordsection{Record Provenance}', field('Sequence', row['sequence']),
              field('Source Filename', row['filename']), field('Archived Filename', row['name'] + '.eml'), field('Source SHA-256', row['sha256']),
              field('Complete Record', row['records'][0]['record_id'])]
    if config.SHOW_READING_REVIEW_FLAGS and row['warnings']:
        lines += [r'\parttitle{Review Flags}']
        for warning in row['warnings']:
            lines += para_lines(warning)
    lines.append(r'\end{document}')
    tex = root / config.SUPPORT_DIR / 'LaTeX Sources' /f"{row['name']}.tex"
    tex.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    rec = {'record_id': rid}
    if compile_pdf:
        compile_archive(tex, rec)
    row['individual_tex_path'] = tex.relative_to(root).as_posix()
    row['individual_pdf_path'] = None
    if compile_pdf:
        publish_individual_pdf(root, row, tex.with_suffix('.pdf'))
        # Keep editable TeX and the compiler log in support. The finished
        # reading PDF now has a single home in the individual email folder.
        tex.with_suffix('.pdf').unlink()
        row['individual_pdf_path'] = row['paired_pdf_path']
    row['individual_typesetting_warnings'] = rec.get('typesetting_warnings', [])
    row['omitted_quote'] = bool(omission)
    row['matched_sequence'] = omission[0].get('matched_sequence') if omission else None


def write_index_tex(root: Path, rows: list[MessageRow], offset: int) -> Path:
    """Write index TeX and update message page ranges for the proposed offset."""
    pre = ARCHIVE_PREAMBLE.replace('Archival Rendering', 'Volume Index')
    pre += '\n' + r'\usepackage{longtable,array}' + '\n'
    lines = [pre, r'\newcommand{\RecordID}{INDEX}', r'\begin{document}',
             r'{\sffamily\small\bfseries CORRESPONDENCE ARCHIVE\par}\vspace{5pt}',
             r'{\LARGE\bfseries Chronological Correspondence\par}\vspace{8pt}\hrule\vspace{10pt}',
             r'\recordnote{Index follows UTC timestamp and assigned sequence as tie-breaker; undated records follow dated records. Page ranges refer to physical pages of the combined PDF, including this index. Each message retains its own local page numbering.}',
             r'\small\setlength{\tabcolsep}{4pt}\renewcommand{\arraystretch}{1.3}',
             r'\begin{longtable}{@{}p{0.44in}>{\raggedright\arraybackslash}p{1.33in}>{\raggedright\arraybackslash}p{3.65in}p{0.65in}@{}}',
             r'\textbf{No.}&\textbf{Date (Source)}&\textbf{Sender / Subject}&\textbf{Pages}\\\hline\endhead']
    for row in rows:
        first = offset + 1
        offset += row['individual_pages']
        row['volume_start_page'], row['volume_end_page'] = first, offset
        pages = str(first) if first == offset else f'{first}--{offset}'
        lines.append(' & '.join([archive_escape(row['sequence']), archive_escape(row['date_original'] or '(not supplied)'),
                                archive_escape(row['from'] or '(not supplied)') + r'\newline ' + archive_escape(row['subject']), pages]) + r'\\\hline')
    lines += [r'\end{longtable}', r'\end{document}']
    tex = root / config.SUPPORT_DIR / 'Volume_Index.tex'
    tex.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return tex


def build_volume(root: Path, rows: list[MessageRow], master_name: str) -> list[str]:
    """Merge the page index and reading PDFs with one bookmark per message."""
    for r in progress(rows, desc='Counting PDF pages', unit='email'):
        r['individual_pages'] = len(PdfReader(root / r['individual_pdf_path']).pages)
    offset = 1
    # Changes in page-number width can affect the index pagination. Iterate to
    # a fixed point before assembling. Never emit an inconsistent index.
    rec = {'record_id': 'INDEX'}
    if config.SHOW_PROGRESS:
        tqdm.write('Compiling master index (pagination may require multiple passes)...')
    for _ in range(8):
        tex = write_index_tex(root, rows, offset)
        compile_archive(tex, rec)
        index_pages = len(PdfReader(tex.with_suffix('.pdf')).pages)
        if index_pages == offset:
            break
        offset = index_pages
    else:
        raise RuntimeError('Volume Index pagination did not stabilize.')
    writer = PdfWriter()
    writer.append(tex.with_suffix('.pdf'), outline_item='Correspondence index', import_outline=False)
    for r in progress(rows, desc='Assembling master PDF', unit='email'):
        writer.append(root / r['individual_pdf_path'], outline_item=f"Email {r['sequence']} | {display_safe(r['subject'])}", import_outline=False)
    writer.add_metadata({'/Title': 'Chronological Correspondence', '/Subject': 'Condensed reading copies in UTC chronological order; original EML records retained separately'})
    # The standalone index remains a supporting document. The assembled PDF
    # is the main reading entry point, directly beside the manifest.
    out = root / master_name
    with out.open('xb') as stream:
        writer.write(stream)
    writer.close()
    if len(PdfReader(out).pages) != rows[-1]['volume_end_page']:
        raise RuntimeError('Merged PDF page count disagrees with index.')
    return rec.get('typesetting_warnings', [])


def write_csv_index(root: Path, rows: list[MessageRow]) -> None:
    """Export source identities, archive-relative paths and physical page ranges."""
    columns = ['sequence', 'master_pdf_path', 'filename', 'source_relative_path', 'slug', 'filename_date', 'filename_time', 'subject_slug', 'sender_slug', 'sender_slug_basis', 'sender_address', 'applied_sender_alias', 'paired_pdf_path', 'date_original', 'date_utc', 'from', 'to', 'subject', 'message_id', 'reply_sequences',
               'sha256', 'original_path', 'full_record_path', 'full_tex_path', 'individual_pdf_path', 'individual_tex_path',
               'individual_source_path', 'full_source_path', 'individual_pages', 'volume_start_page', 'volume_end_page', 'omitted_quote', 'matched_sequence', 'warnings']
    with (root / config.SUPPORT_DIR / 'Correspondence_Index.csv').open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            # Spreadsheet-safe cells; exact values remain in the JSON manifest.
            values = {k: row.get(k) for k in columns}
            for k, v in values.items():
                if isinstance(v, list):
                    v = '; '.join(v)
                values[k] = csv_safe_cell(v)
            writer.writerow(values)


def master_filename(rows: list[MessageRow], now: datetime | None = None) -> str:
    """Use the UTC build date and normalized thread subject to name the combined PDF."""
    if config.MASTER_SUBJECT_OVERRIDE is not None:
        msg = Message()
        msg['Subject'] = config.MASTER_SUBJECT_OVERRIDE
        subject = subject_slug(msg)
    else:
        origins = [r for r in rows if not r.get('parent_id') or r.get('graph_uncertain')]
        labels = {r['subject_slug'] for r in origins or rows}
        subject = next(iter(labels)) if len(labels) == 1 else 'MultipleSubjects'
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date().isoformat()
    name = config.MASTER_FILENAME_TEMPLATE.format(date=stamp, subject=subject)
    if not re.fullmatch(r'[A-Za-z0-9_.-]+\.pdf', name) or len(name) > 180:
        raise ValueError('Unsafe master filename.')
    return name
