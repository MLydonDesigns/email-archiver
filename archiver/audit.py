# SPDX-License-Identifier: AGPL-3.0-only
"""Independently inspect saved body views, TeX, PDF rendering and omission decisions."""
from __future__ import annotations

from bs4 import BeautifulSoup
from pathlib import Path
from urllib.parse import unquote
import csv
import re
import unicodedata

from . import config
from .models import MessageRow, QuotationDecision
from .common import csv_safe_cell, progress, sha, sha_file
from .html import SKIP_TAGS, css_color, declarations, image_key, safe_href, signature_evidence
from .segments import dom_leaves
from .storage import write_json
from .tex import display_safe, field

def audit_text(text: str) -> str:
    """Normalize only layout whitespace and standard extraction ligatures.

    Preserve punctuation, currency, signs, capitalization and other symbols.
    This remains a heuristic comparison; a mismatch alone is inconclusive.
    """
    text = unicodedata.normalize('NFC', text)
    for glyph, letters in zip('ﬀﬁﬂﬃﬄﬅﬆ', ('ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st')):
        text = text.replace(glyph, letters)
    return ' '.join(text.split())


def pdf_view(path: Path) -> dict:
    """Read the actual PDF glyphs, fonts, foreground colors and link actions."""
    import pymupdf
    with pymupdf.open(path) as pdf:
        pages, uris, colors, fonts = [], [], set(), set()
        for page in pdf:
            clip = pymupdf.Rect(0, 63, page.rect.width, page.rect.height - 61)
            pages.append(page.get_text(clip=clip))
            uris.extend(item['uri'] for item in page.get_links() if item.get('uri'))
            for block in page.get_text('dict', clip=clip, flags=pymupdf.TEXTFLAGS_TEXT).get('blocks', []):
                for line in block.get('lines', []):
                    for span in line['spans']:
                        if span['text'].strip():
                            colors.add(f"{span['color']:06X}")
                            fonts.add(span['font'])
    content = '\n'.join(pages)
    _, marker, body = content.partition('Message Body\n')
    for label in ('Attachments and Inline Resources', 'Record Provenance'):
        body = body.partition('\n' + label + '\n')[0]
    return dict(pages=len(pages), body=body, uris=uris, colors=sorted(colors), fonts=sorted(fonts), body_marker_found=bool(marker))


def expected_visible(raw: str, hidden: set) -> str:
    """Derive the text and image labels expected in the saved reading copy."""
    soup = BeautifulSoup(raw, 'html.parser')
    for tag in soup.find_all(list(SKIP_TAGS)):
        tag.decompose()
    for image in soup.find_all('img'):
        key = image_key(image)
        image.replace_with('' if key in hidden else '[Image: ' + display_safe(key[1] or 'inline image; see archived resources') + ']')
    return (soup.body or soup).get_text(' ')


def audit_resources(root: Path, row: MessageRow, html: str, tex: str, issues: list, *, blocking: list[str] | None = None) -> set:
    """Confirm payload inventory separately from the attachment listing."""
    hidden = set()
    signatures = {(x['mime_path'], x['sha256']) for x in row.get('signature_images', [])}
    def block(reason):
        issues.append(reason)
        if blocking is not None:
            blocking.append(reason)
    soup = BeautifulSoup(html, 'html.parser')
    for item in row['attachments']:
        part = item['mime_path']
        path = root / item['archive_path']
        if not path.is_file() or sha_file(path) != item['sha256']:
            block('Attachment missing or changed at part ' + part)
        label = (item['filename'] or '(unnamed)') + ' | ' + item['content_type'] + ' | ' + str(item['bytes']) + ' bytes | ' + item['record_id']
        listed = field('MIME ' + part, label) in tex
        suppressed = ((part, item['sha256']) in signatures and item['record_id'] == row['records'][0]['record_id']
                      and config.SIGNATURE_IMAGE_MODE != 'list')
        if suppressed:
            if item.get('disposition') == 'attachment' or not item['content_type'].startswith('image/'):
                block('Genuine attachment suppressed at part ' + part)
            cid = (item.get('content_id') or '').strip('<>')
            for node in soup.find_all('img'):
                src, alt = image_key(node)
                if cid and unquote(src).casefold() == 'cid:' + cid.casefold():
                    if not signature_evidence(node, item):
                        issues.append('Check image suppression for part ' + part)
                    hidden.add((src, alt))
                    if config.SIGNATURE_IMAGE_MODE == 'render' and 'signature-' + item['sha256'] not in tex:
                        issues.append('Signature image missing from TeX at part ' + part)
        if listed == suppressed:
            block('Unexpected resource listing for part ' + part)
    return hidden


def audit_reading(root: Path, row: MessageRow, earlier: list[MessageRow], master=None) -> list[str]:
    """Reopen the saved views and compare them with recorded cuts, TeX and PDF output."""
    if not row.get('individual_tex_path'):
        return []
    issues = []
    blocking = []
    def block(reason):
        issues.append(reason)
        blocking.append(reason)
    plain = (root / row['retained_plain_path']).read_bytes().decode('utf8')
    html = (root / row['retained_html_path']).read_bytes().decode('utf8') if row.get('retained_html_path') else ''
    tex = (root / row['individual_tex_path']).read_text(encoding='utf8')
    body_tex = tex.partition(r'\recordsection{Message Body}')[2].partition(r'\recordsection{')[0]
    hidden = audit_resources(root, row, html, tex, issues, blocking=blocking)
    doc = row['_interpretation']
    retained = row['_retained']
    if plain != row['reading_body'] or html != (retained.html or ''):
        block('Saved body differs from evaluated content')
    decisions = row['quotation_decisions']
    html_ok, plain_ok = html == (retained.html or ''), plain == row['reading_body']
    # Reconstruct from independently enumerated source leaves, without DOM projection.
    if doc.html:
        removed = set()
        for d in decisions:
            if d['applied']:
                pos = d['locations']['html']
                removed.update(range(pos['start'], pos['end_exclusive']))
        def inventory(nodes, excluded):
            return [(n.name, image_key(n)) if n.name == 'img' else str(n)
                    for i, n in enumerate(nodes) if i not in excluded and
                    (n.name == 'img' or (not n.name and str(n).strip()))]
        old = inventory(doc.html.leaves, removed)
        new = inventory(dom_leaves(BeautifulSoup(html, 'html.parser')), set())
        if old != new:
            html_ok = False
            block('Retained DOM differs from source leaf inventory after recorded cuts')
    if doc.plain:
        check = doc.plain.raw
        for d in reversed(decisions):
            if d['applied']:
                pos = d['locations']['plain']
                start, end = pos['start'], pos['end_exclusive']
                if sha(check[start:end].encode()) != d['removed_content_sha256_utf8']:
                    block('Removed text hash mismatch')
                check = check[:start] + check[end:]
        if check != plain:
            plain_ok = False
            block('Decoded offsets do not reconstruct the retained text')
    expected = expected_visible(html, hidden) if html else plain
    normalized = audit_text(expected)
    view = pdf_view(root / row['individual_pdf_path']) if row.get('individual_pdf_path') else None
    pdf_text = audit_text(view['body']) if view else ''
    if html:
        final_dom = BeautifulSoup(html, 'html.parser')
        hrefs = [safe_href(t['href']) for t in final_dom.select('a[href]') if safe_href(t['href'])]
        if view and set(hrefs) - set(view['uris']):
            block('One or more original clickable destinations missing from reading PDF')
        for tag in final_dom.select('ul, ol'):
            if tag.find('li', recursive=False) and len(tag.find_parents(['ul', 'ol'])) < 3:
                if ('\\begin{' + ('itemize' if tag.name == 'ul' else 'enumerate') + '}') not in body_tex:
                    issues.append('Missing native list environment in TeX')
        for tag in final_dom.select('[style], font[color]'):
            color = css_color(declarations(tag.get('style', '')).get('color', tag.get('color', '')))
            if color and color != '000000' and tag.get_text(strip=True):
                if color not in body_tex or (view and color not in view['colors']):
                    issues.append('Check retained foreground color #' + color + ' in TeX/PDF')
        if view and normalized != pdf_text:
            issues.append('Inconclusive PDF text comparison: retained HTML differs from extracted body; inspect lists, images and text')
    elif view and normalized and normalized not in pdf_text:
        issues.append('Inconclusive PDF text comparison: inspect plain text rendering, list markers and links')
    if all(d['applied'] for d in decisions):
        marker = (html and any(t.get_text(strip=True) for t in
                  final_dom.select('blockquote, .gmail_attr, .moz-cite-prefix, .gmail_quote')))
        if marker or re.search(r'(?im)^\s*(?:>\s*\S|On .{1,250} wrote:\s*$|From:[^\n]+\n(?:Sent|Date):)', plain):
            issues.append('Review citation with no resolved attribution in retained content')
    if master and view:
        import pymupdf
        # Printed page numbers start at one. Python ranges start at zero
        # and exclude the stop value, so only the first index shifts.
        begin, end = row['volume_start_page'] - 1, row['volume_end_page']
        merged = ''.join(master[i].get_text() for i in range(begin, end))
        with pymupdf.open(root / row['individual_pdf_path']) as record:
            if merged != ''.join(page.get_text() for page in record):
                block('Master page range differs from individual reading PDF')
    if normalized and not body_tex.strip():
        block('Empty TeX message body')
    # Look for unsegmented copies, without relying on relationship edges.
    current = row['_evidence'][None]
    if current.bridge is not None and current.bridge != current.text:
        issues.append('Authored MIME alternatives differ. Compare retained plain text with the HTML reading copy')
    authored = audit_text(current.text)
    for previous in earlier:
        candidate = audit_text(previous['_evidence'][None].text)
        if len(candidate) >= 100 and candidate in authored and candidate in normalized:
            issues.append('PotentialRedundancy: prior authored body ' + previous['sequence'] + ' in current content')
    for d, seg in zip(decisions, doc.segments):
        material = row['_evidence'][seg.identifier]
        signature = audit_text(material.text)
        if d['applied']:
            d['applied_to_plain'] = plain_ok if seg.plain else None
            d['applied_to_html'] = html_ok if seg.html else None
            if signature and signature not in normalized:
                if (view and signature in pdf_text) or (len(signature) > 32 and signature in audit_text(body_tex)):
                    issues.append('UnappliedOmission: segment ' + seg.identifier + ' still visible')
            category = 'ManualOmission' if d['manual_override'] else 'VerifiedOmitted'
        elif d.get('application_error'):
            category = 'UnappliedOmission'
            issues.append('UnappliedOmission: ' + d['application_error'])
        elif d['outcome'] == 'MODIFIED':
            category = 'RetainedModified'
        elif d['manual_override'] or d.get('policy') or 'partial quotation' in d['reason']:
            category = 'RetainedIntentionalQuotation'
        else:
            category = 'RetainedUncertain'
            if len(signature) > 40 and any(signature == audit_text(p['_evidence'][None].text) for p in earlier):
                issues.append('PotentialRedundancy: retained exact text of ' + str(d['matched_sequence']))
        if not d['applied'] and not material.text:
            issues.append('Attribution without a visible message body')
        d['category'] = category
    if re.search(r'(?im)^(?:On .{1,250} wrote:|From:\s*[^:\n]+)$', expected.strip().split('\n')[-1]):
        issues.append('Check possible trailing attribution')
    if len(normalized) > max(4000, 4 * len(authored)) and not any(d['category'] == 'RetainedModified' for d in decisions):
        issues.append('Large retained history relative to current body')
    issues = list(dict.fromkeys(issues))
    # An extraction mismatch alone is inconclusive. A known missing glyph
    # reported by the compiler is direct evidence of a rendering loss.
    for warning in row.get('individual_typesetting_warnings', []):
        if 'Missing character:' in warning:
            block('Compiler reported a missing character: ' + warning)
    if view and normalized and not pdf_text and view.get('body_marker_found'):
        block('Expected nonempty body but no body glyphs were extracted after the section marker')
    for d in decisions:
        if d['applied'] and (not d['approved'] or not (d['verified'] or d['manual_override'] == 'omit')
                             or (d['applied_to_plain'] is False or d['applied_to_html'] is False)):
            blocking.append('Unsupported or inconsistent applied omission: ' + d['segment_id'])
    row['render_audit'] = dict(issues=list(dict.fromkeys(issues)), blocking_issues=blocking, checked_pdf=bool(view), checked_master=bool(master),
                               text_comparison=('not_checked' if not view else 'match' if normalized == pdf_text else 'inconclusive'),
                               hyperlink_annotations=len(view['uris']) if view else None,
                               glyphs_checked=len(normalized), colors=view['colors'] if view else [])
    for d in decisions:
        d['rendered_pdf_checked'] = bool(view)
        d['rendered_omission_validated'] = bool(d['applied'] and view and not issues and not blocking)
        d['review_required'] = bool(issues or d['outcome'] == 'UNCERTAIN' or d['manual_override']
                                    or d['category'] == 'RetainedModified')
    return issues


def write_audits(root: Path, rows: list[MessageRow], decisions: list[QuotationDecision], omissions: list[QuotationDecision]) -> None:
    """Audit final artifacts before writing per-message findings and per-segment evidence."""
    from contextlib import nullcontext
    import pymupdf
    support = root / config.SUPPORT_DIR
    verify = support / 'Verification'
    audit, report, blocking = [], [], []
    master = rows[0].get('master_pdf_path')
    with (pymupdf.open(root / master) if master else nullcontext()) as volume:
        for i, row in enumerate(progress(rows, desc='Auditing retained content and rendering', unit='email')):
            issues = audit_reading(root, row, rows[:i], volume)
            row['warnings'].extend(issues)
            blocking.extend(f"Email {row['sequence']}: {issue}" for issue in row.get('render_audit', {}).get('blocking_issues', []))
            for record in row['records']:
                blocking.extend(f"Email {row['sequence']} / {record['record_id']}: {warning}"
                                for warning in record.get('typesetting_warnings', []) if 'Missing character:' in warning)
            ds = row.get('quotation_decisions', [])
            review = bool(row['warnings'] or row.get('individual_typesetting_warnings') or any(d['review_required'] for d in ds))
            report.extend('Email ' + row['sequence'] + ' | ' + issue for issue in issues)
            for d in ds:
                if d['review_required']:
                    report.append(f"Email {row['sequence']} | {d['category']} | {d['segment_id']} | "
                                  f"source {d['matched_sequence']} | {d['reason']}")
            audit.append({'Source Sequence': row['sequence'], 'Source Filename': row['filename'],
                          'Generated Filename': row['name'] + '.pdf', 'Source SHA-256': row['sha256'],
                          'Generated PDF Path': row.get('paired_pdf_path'), 'Master PDF Path': master,
                          'Message-ID': row['message_id'], 'Parent Message-ID': row.get('parent_id'),
                          'Parent Sequence': row.get('parent_sequence'), 'Historical Segments': len(ds),
                          'Omitted Segments': sum(d['applied'] for d in ds),
                          'Retained Modified': sum(d['category'] == 'RetainedModified' for d in ds),
                          'Uncertain Segments': sum(d['outcome'] == 'UNCERTAIN' for d in ds),
                          'Omission Status': ', '.join(dict.fromkeys(d['category'] for d in ds)) or 'None',
                          'PDF Validated Omissions': sum(d['rendered_omission_validated'] for d in ds),
                          'Review Required': review, 'Warnings': '; '.join(row['warnings'])})
    write_json(verify / 'Quotation_Decisions.json', {'version': config.ARCHIVE_VERSION, 'decisions': decisions})
    with (support / 'Correspondence_Audit.csv').open('x', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(audit[0]))
        writer.writeheader()
        for record in audit:
            writer.writerow({key: csv_safe_cell(value) for key, value in record.items()})
    (verify / 'Repetition_Audit.txt').write_text('\n'.join(report or ['No review flags.']) + '\n', encoding='utf8')
    print(f"Processed {len(rows)} emails, {len(omissions)} applied omissions, "
          f"{sum(d['rendered_omission_validated'] for d in omissions)} PDF validated, "
          f"{sum(a['Retained Modified'] for a in audit)} retained modified, "
          f"{sum(a['Uncertain Segments'] for a in audit)} uncertain, {len(report)} review entries.")
    if blocking:
        raise RuntimeError('Publication blocked by documentary audit:\n' + '\n'.join(blocking))
