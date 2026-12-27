# SPDX-License-Identifier: AGPL-3.0-only
"""Compare source and quotation text, formatting, links and inline payload evidence."""
from __future__ import annotations

from bs4 import Tag
from dataclasses import asdict
from dataclasses import dataclass
from dataclasses import field as data_field
from enum import Enum
from urllib.parse import parse_qs
from urllib.parse import unquote
from urllib.parse import unquote_plus
from urllib.parse import urlsplit
import re
import unicodedata
from typing import TypeVar

from . import config
from .common import sha
from .models import LayerCheck, MessageRow
from .html import presentation_issue, css_color, declarations, image_key, safe_href
from .historical_policy import authorized_offset
from .relationships import PREFIX, folded, possible_offsets
from .segments import Document, Interpretation, MessageSegment, Region, html_document, interpret

class Equivalence(str, Enum):
    """The three possible comparison outcomes before applying the omission policy."""
    EQUIVALENT = 'EQUIVALENT'
    MODIFIED = 'MODIFIED'
    UNCERTAIN = 'UNCERTAIN'


def compare_plain(quoted: str, original: str) -> tuple[Equivalence, str]:
    """Compare plain bodies with quotation prefixes and paragraph boundaries accounted for."""
    a, b = plain_signature(unquoted(quoted)), plain_signature(original)
    if not a or not b:
        return Equivalence.UNCERTAIN, 'Empty text cannot establish equivalence.'
    if a == b:
        return Equivalence.EQUIVALENT, 'Full text and paragraph structure agree after controlled normalization.'
    return Equivalence.MODIFIED, 'Text, punctuation, capitalization, symbols, or paragraph structure differ.'


def canonical_web_target(url: str) -> str | None:
    """Only compare through a well-formed Safe Links wrapper. Never dereference it."""
    for _ in range(6):
        if not safe_href(url):
            return None
        try:
            p = urlsplit(url)
            if not re.fullmatch(r'[a-z0-9-]+\.safelinks\.protection\.outlook\.com', p.hostname or ''):
                break
            if (p.scheme != 'https' or p.path not in ('', '/') or p.fragment or '@' in p.netloc
                    or p.port not in (443, None) or re.search('%(?![0-9a-fA-F]{2})', p.query)):
                break
            values = parse_qs(p.query, keep_blank_values=True, errors='strict', max_num_fields=32)
            if len(values.get('url', [])) != 1 or set(values) - {'url', 'data', 'sdata', 'reserved', 'user', 'correlationId'}:
                break
            dst = values['url'][0]
            inner = urlsplit(dst)
            if not safe_href(dst) or inner.scheme not in ('http', 'https') or not inner.hostname or '@' in inner.netloc:
                break
            url = dst
        except (ValueError, UnicodeError):
            break
    return url


def automatic_link_label(target: str, label: str) -> str | None:
    """Accept a new automatic link only when its target agrees with the visible label."""
    try:
        p = urlsplit(target)
        if p.username or p.password or p.port or p.fragment or '#' in target:
            return None
        if (p.scheme == 'https' and p.netloc == 'www.google.com' and p.path.startswith('/maps/search/')
                and parse_qs(p.query, keep_blank_values=True) == {'entry': ['gmail'], 'source': ['g']}):
            address = folded(unquote_plus(p.path[len('/maps/search/'):]))
            if address == label and re.match(r'^\d+\s+\S+', address):
                return label
        if p.query or '?' in target:
            return None
        if p.scheme == 'mailto' and not p.netloc and re.fullmatch(r'[^@\s]+@[^@\s]+', label):
            return label if unquote(p.path) == label else None
        if p.scheme == 'tel' and not p.netloc:
            def phone(s):
                """Recognize formatting-only telephone differences without changing other digits."""
                if re.fullmatch(r'\+?[\d ().-]+', s) and 7 <= len(re.sub(r'\D', '', s)) <= 15:
                    return re.sub(r'[ ().-]', '', s)
            if phone(label) and phone(label) == phone(unquote(p.path)):
                return label
        if p.scheme in ('http', 'https') and p.hostname:
            if target == label:
                return label
            if (p.path in ('', '/') and p.netloc.casefold() == label.casefold()
                    and re.fullmatch(r'(?:[\w-]+\.)+[a-zA-Z]{2,63}', label)):
                return label
    except (ValueError, UnicodeError):
        return None
    return None


@dataclass
class Features:
    """Comparison evidence indexed by non-space positions in the visible HTML text."""
    text: str = ''
    paragraphs: list[str] = data_field(default_factory=list)
    lists: list = data_field(default_factory=list)
    structured: list = data_field(default_factory=list)
    links: list[tuple[int, int, str, str]] = data_field(default_factory=list)
    emphasis: list[tuple[int, int, tuple[str, ...]]] = data_field(default_factory=list)
    colors: list[tuple[int, int, tuple[str, str | None]]] = data_field(default_factory=list)
    images: list[tuple[int, str, str, str | None]] = data_field(default_factory=list)
    issues: set[str] = data_field(default_factory=set)
    transformations: set[str] = data_field(default_factory=set, compare=False)


def inline_image(node: Tag, row: dict, features: Features) -> tuple:
    """Resolve one local image reference to a MIME type and payload fingerprint."""
    src, alt = image_key(node)
    cid = unquote(src[4:]).strip('<>') if src.lower().startswith('cid:') else None
    items = [x for x in row.get('attachments', []) if x['content_type'].startswith('image/')
             and (not row.get('records') or x['record_id'] == row['records'][0]['record_id'])
             and ((cid and cid == (x.get('content_id') or '').strip('<>')) or
                  any(k.lower() == 'content-location' and v == src for k, v in x.get('headers', [])))]
    if len(items) != 1:
        features.issues.add('Inline image has no unique local MIME payload')
        return alt, src, None
    features.transformations.add('CID or Content-Location resolved to MIME type and payload SHA-256')
    return alt, items[0]['content_type'], items[0]['sha256']


def word_file_badge(tag: Tag, doc: Document) -> bool:
    """Recognize the specific Word link style used for a file label and embedded icon."""
    style = doc.styles[id(tag)]
    return bool(tag.name == 'span' and tag.get('class') == ['MsoSmartlink'] and tag.parent.name == 'a'
                and tag.parent.find('img', src=re.compile('^cid:', re.I)) and not tag.has_attr('style')
                and style.get('background') == '#F3F2F1' and style.get('color') == 'blue'
                and style.get('text-decoration') == 'underline'
                and style.get('mso-style-priority') == '99' and tag.parent.find_previous('style'))


def effective_style(tag: Tag, doc: Document, f: Features, cache: dict) -> tuple:
    """Cache inherited emphasis and colors and flag styles that cannot be verified."""
    if tag is None or tag.name == '[document]':
        return (), ('000000', None)
    if id(tag) in cache:
        return cache[id(tag)]
    inherited, (fg, bg) = effective_style(tag.parent, doc, f, cache)
    marks = set(inherited)
    style = doc.styles[id(tag)].copy()
    issue = presentation_issue(tag, style)
    if issue:
        f.issues.add(issue)
    # Word emits this rule for every visited/unvisited link. Explicit spans still count.
    if tag.name == 'a' and 'href' in tag.attrs and style.get('color') == 'blue' and style.get('text-decoration') == 'underline':
        explicit = declarations(tag.get('style', ''))
        if (not {'text-decoration', 'color'} & explicit.keys() and
                any(re.search(r'a:link\s*,\s*span\.MsoHyperlink\b', t.text, re.I) for t in doc.soup.find_all('style'))):
            style.pop('color')
            style.pop('text-decoration')
            f.transformations.add('Word default a:link/MsoHyperlink presentation')
    if word_file_badge(tag, doc):
        for prop in ('color', 'background', 'text-decoration'):
            style.pop(prop)
        f.transformations.add('Word MsoSmartlink built-in file badge with embedded icon')
    if tag.name == 'img' and bg is None:
        # Word can wrap both the icon and the label in the same badge. Only
        # the label loses default styling. Keep the icon's actual background.
        badge = tag.find_parent('span', class_='MsoSmartlink')
        if badge and word_file_badge(badge, doc):
            bg = css_color(doc.styles[id(badge)]['background'])
            f.transformations.add('Inherited Word file icon background from enclosing badge')
    if set(style) & {'font', 'text-transform'}:
        f.issues.add('Unsupported compound font or text transformation')
    for name, names, prop, active, reset in (
        ('bold', {'b', 'strong', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}, 'font-weight',
         {'bold', 'bolder', '600', '700', '800', '900'}, {'normal', '400'}),
        ('italic', {'em', 'i', 'cite'}, 'font-style', {'italic', 'oblique'}, {'normal'})):
        value = style.get(prop, '').lower()
        if tag.name in names or value in active:
            marks.add(name)
        if value in reset:
            marks.discard(name)
        elif value and value not in active:
            f.issues.add('Unsupported ' + prop)
    decoration = style.get('text-decoration-line', style.get('text-decoration', '')).lower()
    if tag.name == 'u' or 'underline' in decoration:
        marks.add('underline')
    if tag.name in ('s', 'del', 'strike') or 'line-through' in decoration:
        marks.add('strike')
    if tag.name in ('sub', 'sup', 'code'):
        marks.add(tag.name)
    if tag.name == 'mark':
        bg = 'FFFF00'
    for kind, value in [('fg', style.get('color')), ('bg', style.get('background-color', style.get('background', tag.get('bgcolor'))))]:
        if not value:
            continue
        if value.lower() == 'transparent':
            if kind == 'fg':
                f.issues.add('Transparent foreground color cannot establish visual equivalence')
            continue
        color = css_color(value)
        if not color or 'rgba' in value.lower() or 'hsla' in value.lower():
            f.issues.add('Unresolved or translucent color')
        elif kind == 'fg':
            fg = color
        else:
            bg = color
    result = tuple(sorted(marks)), (fg, bg)
    cache[id(tag)] = result
    return result


_RunValue = TypeVar('_RunValue')


def add_run(runs: list[tuple[int, int, _RunValue]], position: int, length: int, value: _RunValue) -> None:
    """Merge adjacent spans only when their effective formatting or value agrees."""
    if runs and runs[-1][1] == position and runs[-1][2] == value:
        runs[-1] = (runs[-1][0], position + length, value)
    else:
        runs.append((position, position + length, value))


def list_structure(tag: Tag) -> tuple:
    """Capture ancestor list kinds, numbering rules and item-specific values."""
    parents = tag.find_parents(['ul', 'ol'])
    if tag.name == 'li':
        return tuple((p.name, p.get('start', '1'), p.get('type', ''), p.has_attr('reversed'))
                     for p in reversed(parents)), tag.get('value', ''), tag.get('type', '')
    return (), tag.get('style', '')


def html_features(doc: Document, start: int, end: int, row: dict) -> Features:
    """Record exact visible runs indexed by non-space character positions."""
    f = Features()
    f.issues.update(doc.styles[None])
    cache, anchors, seen = {}, {}, set()
    chunks = []
    position = 0
    new_line = {ln.start for ln in doc.lines}
    for i in range(start, end):
        node = doc.leaves[i]
        if i in new_line:
            chunks.append('\n')
        if node.name in ('br', 'hr'):
            if node.name == 'hr':
                f.structured.append((position, 'hr'))
            continue
        if node.name and node.name != 'img':
            f.issues.add('Unverified active or embedded HTML resource')
            continue
        tag = node if node.name else node.parent
        if node.name == 'img':
            f.images.append((position, *inline_image(node, row, f)))
            text = '\ufffc'
        else:
            text = unicodedata.normalize('NFC', str(node).replace('\n', ' ').replace('\r', ' '))
        chunks.append(text)
        length = len(''.join(text.split()))
        if not length:
            continue
        marks, colors = effective_style(tag, doc, f, cache)
        add_run(f.emphasis, position, length, marks)
        add_run(f.colors, position, length, colors)
        for ancestor in node.parents:
            key = id(ancestor)
            name = ancestor.name
            if name == 'a' and ancestor.has_attr('href'):
                if key not in anchors:
                    original = str(ancestor['href'])
                    target = canonical_web_target(original)
                    if not target:
                        f.issues.add('Unsupported link destination')
                    if target and target != original:
                        f.transformations.add('Verified Microsoft Safe Links wrapper')
                    anchors[key] = [position, 0, folded(ancestor.get_text()), target or original]
                anchors[key][1] = position + length
            if key in seen:
                continue
            seen.add(key)
            if name == 'li' or (name == 'p' and 'mso-list' in doc.styles[key] and not ancestor.find_parent('li')):
                f.lists.append((position, list_structure(ancestor)))
            if name in {'pre', 'code', 'table', 'td', 'th', 'tr'} or doc.styles.get(key, {}).get('white-space', '').startswith('pre'):
                f.structured.append((position, name, ancestor.get('rowspan'), ancestor.get('colspan'),
                                     ancestor.get_text().replace('\r\n', '\n')))
        position += length
    f.links = [tuple(x) for x in anchors.values()]
    # A BR and a paragraph break at the same location create the same line boundary.
    f.paragraphs = [folded(x) for x in ''.join(chunks).split('\n') if folded(x)]
    f.text = ' '.join(f.paragraphs)
    return f


def html_comparison_features(raw: str) -> tuple[Features, str | None]:
    """Extract comparison evidence for an isolated fragment and report unsupported features."""
    doc = html_document(raw)
    features = html_features(doc, 0, doc.length, {})
    return features, '; '.join(sorted(features.issues)) or None


def links_agree(q: Features, ref: Features) -> bool:
    """Check existing link positions and targets before evaluating any added links."""
    # Consume each original link once. A changed destination cannot pass as
    # an automatically generated link, even if its visible label is unchanged.
    remaining = list(q.links)
    for link in ref.links:
        if link not in remaining:
            return False
        remaining.remove(link)
    for start, end, label, url in remaining:
        if any(start < b and a < end for a, b, *_ in ref.links):
            return False
        if not automatic_link_label(url, label):
            return False
        q.transformations.add('Verified additional ' + urlsplit(url).scheme + ' link at previously unlinked label')
    return True


def unquoted(text: str) -> str:
    """Remove only the common level of a consistently indented citation."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').split('\n')
    depths = [m[0].count('>') if (m := PREFIX.match(line)) else 0 for line in lines if PREFIX.sub('', line).strip()]
    for _ in range(min(depths, default=0)):
        lines = [re.sub(r'^[ \t]*>[ \t]?', '', line) for line in lines]
    return '\n'.join('' if re.fullmatch(r'(?:>\s*)+', line) else line for line in lines)


def plain_signature(text: str) -> tuple:
    """Keep hard paragraph breaks and spacing in potentially structured lines."""
    lines = text.replace('\r\n', '\n').replace('\r', '\n').strip('\n').split('\n')
    result, para = [], []
    for line in lines + ['']:
        if line.strip() and not re.search(r'^\s|(?:\t| {2,})|^(?:[-*+]|\d+[.)])\s', line):
            para.append(line)
        else:
            if para:
                result.append(folded(' '.join(para)))
                para = []
            if line.strip():
                result.append(unicodedata.normalize('NFC', line))
    return tuple(result)


def reconcile_plain(text: str, f: Features, charset: str='') -> str:
    """Check a plain alternative against its own DOM, including annotations at their label offsets."""
    if folded(text) == f.text:
        return folded(text)
    lists = {i for i, _ in f.lists}
    annotations = {end: dest for start, end, label, dest in f.links}
    bold = [(a, b) for a, b, marks in f.emphasis if 'bold' in marks]
    images = {i: alt for i, alt, *_ in f.images}
    plain = unicodedata.normalize('NFC', text)
    position = 0
    rendered = []
    after_annotation = False
    for line in plain.splitlines():
        if after_annotation and rendered and line.lstrip().startswith(tuple('.,;:!?')):
            line = line.lstrip()
            rendered[-1] = rendered[-1].rstrip() + line[0]
            position += 1
            line = line[1:]
        after_annotation = False
        if position in lists and re.match(r'^\s*[-*+\u2022]\s+', line):
            line = re.sub(r'^\s*[-*+\u2022]\s+', '', line)
            lists.remove(position)
            f.transformations.add('Plain list markers at HTML list item positions')
        if re.fullmatch(r'\s*\*[^*]+\*\s*', line):
            unmarked = line.strip()[1:-1]
            if any(lo <= position and position + len(''.join(unmarked.split())) <= hi for lo, hi in bold):
                line = unmarked
                f.transformations.add('Gmail asterisk markup verified against bold HTML')
        i = 0
        result = []
        while i < len(line):
            if line[i] == '<' and position in annotations:
                end = line.find('>', i + 1)
                if end > i:
                    target = line[i + 1:end]
                    expected = annotations[position]
                    if ((canonical_web_target(target) == expected) or
                            (expected.startswith(('mailto:', 'tel:')) and target == expected.split(':', 1)[1])):
                        annotations.pop(position)
                        f.transformations.add('Plain angle-bracket target verified against HTML at the same label')
                        i = end + 1
                        after_annotation = not line[i:].strip()
                        if i < len(line) and line[i] in '.,;:!?':
                            while result and result[-1].isspace():
                                result.pop()
                        if i < len(line) and line[i] in '.,;:!?' and not ''.join(result).strip():
                            if rendered:
                                rendered[-1] += line[i]
                                position += 1
                                i += 1
                        continue
            if line[i] == '[' and position in images:
                alt = images[position]
                variants = {alt}
                if charset in ('windows-1252', 'cp1252') and alt.startswith('\u200b'):
                    variants.add('?' + alt[1:])
                labels = ['[' + prefix + label + ']' for prefix in ('', 'image: ') for label in variants]
                match = next((label for label in labels if line.startswith(label, i)), None)
                if match:
                    f.transformations.add('Plain image marker matched HTML alt label and position')
                    result.append('\ufffc')
                    position += 1
                    i += len(match)
                    continue
            result.append(line[i])
            position += int(not line[i].isspace())
            i += 1
        if ''.join(result).strip():
            rendered.append(''.join(result))
    return folded(' '.join(rendered))


@dataclass
class Evidence:
    """One body or quotation with its original text, HTML features and reconciled text."""
    plain: str | None
    rich: Features | None
    bridge: str | None

    @property
    def text(self) -> str:
        """Expose the authored comparison text, preferring the structured HTML representation when available."""
        return self.rich.text if self.rich else folded(self.plain or '')


def evidence(row: MessageRow, doc: Interpretation, segment: MessageSegment | None=None) -> Evidence:
    """Extract either the authored prefix or a quoted body without its attribution."""
    def limits(kind, source):
        """Select the half-open region for an authored body or one historical segment."""
        if segment:
            part = getattr(segment, kind)
            return part.body, part.end
        first = next((getattr(x, kind) for x in doc.segments if getattr(x, kind)), None)
        return 0, first.start if first else source.length
    plain = rich = bridge = None
    if doc.plain and (not segment or segment.plain):
        lo, hi = limits('plain', doc.plain)
        plain = doc.plain.raw[lo:hi]
        if segment:
            plain = unquoted(plain)
    if doc.html and (not segment or segment.html):
        lo, hi = limits('html', doc.html)
        rich = html_features(doc.html, lo, hi, row)
        if plain is not None:
            charset = next((entry['charset'] for rec in row.get('records', []) for entry in rec['mime_parts']
                            if entry['mime_path'] == row['body_path']), None)
            bridge = reconcile_plain(plain, rich, charset or '')
    return Evidence(plain, rich, bridge)


def prepare(row: MessageRow, rows: list[MessageRow]) -> Interpretation:
    """Cache the parsed message and per-segment evidence for reuse by later replies."""
    if '_interpretation' not in row:
        doc = interpret(row, rows)
        row['_interpretation'] = doc
        # None selects the sender's own opening text. Each remaining key
        # identifies an independently verifiable historical segment.
        row['_evidence'] = {None: evidence(row, doc)}
        for seg in doc.segments:
            row['_evidence'][seg.identifier] = evidence(row, doc, seg)
    return row['_interpretation']


def compare_evidence(q: Evidence, ref: Evidence) -> tuple[dict[str, LayerCheck], list[str]]:
    """Every applicable layer must agree. Similarity is deliberately absent."""
    checks = {}
    changes = {'NFC, line endings and presentation whitespace'}
    def check(layer, ok, detail=''):
        """Record a separate equivalence finding rather than collapsing distinct evidence layers."""
        checks[layer] = {'result': 'UNCERTAIN' if ok is None else 'EQUIVALENT' if ok else 'MODIFIED',
                         'reason': detail or ('matches' if ok else 'differs')}
    check('visible_text', q.text == ref.text if q.text and ref.text else None)
    for key, categories in [('punctuation', 'P'), ('numbers_and_symbols', 'NS'), ('case_sensitive_letters', 'L')]:
        def select(text):
            """Select source text used for conservative alternate-body reconciliation."""
            return ''.join(c for c in text if unicodedata.category(c)[0] in categories)
        check(key, select(q.text) == select(ref.text))
    for part, label in ((q, 'quotation'), (ref, 'reference')):
        if part.rich:
            changes.update(part.rich.transformations)
            if part.rich.issues:
                check(label + '_resources', None, '; '.join(sorted(part.rich.issues)))
        if part.bridge is not None:
            ok = part.bridge == part.text
            check(label + '_alternatives', True if ok else None,
                  'Plain text corroborates HTML' if ok else 'Plain and HTML alternatives disagree')
        else:
            checks[label + '_alternatives'] = {'result': 'UNAVAILABLE', 'reason': 'Only one MIME representation'}
    if q.rich and ref.rich:
        left, right = q.rich, ref.rich
        for key in ('paragraphs', 'lists', 'structured', 'emphasis', 'colors', 'images'):
            check(key, getattr(left, key) == getattr(right, key))
        check('links', links_agree(left, right), 'Label, position and destination checked')
        changes.update(left.transformations)
        if q.plain is not None and ref.plain is not None:
            def columns(value):
                """Recognize supported column alignment changes conservatively."""
                return [line for line in value.splitlines() if re.search(r'\t|\d {2,}[-+$\d]', line)]
            check('plain_columns', columns(q.plain) == columns(ref.plain))
        if left.structured or right.structured:
            if q.plain is not None and ref.plain is not None:
                check('structured_plain', plain_signature(q.plain) == plain_signature(ref.plain))
    elif q.rich or ref.rich:
        check('rich_representation', None, 'Only one side has HTML. Cannot corroborate visual attributes')
    else:
        check('plain_structure', plain_signature(q.plain or '') == plain_signature(ref.plain or ''))
        changes.add('Common quote prefix removed from quoted lines')
    return checks, sorted(changes)


def location(doc: Document, reg: Region, path: str | None, source: MessageRow | None) -> dict:
    """Record half-open offsets, MIME identity and a digest of the decoded source view."""
    attr = reg.attr
    data = asdict(attr)
    data['sent'] = attr.sent.isoformat() if attr.sent else None
    data['possible_offset_minutes'] = possible_offsets(attr, source) if source else []
    if (source and config.HISTORICAL_EQUIVALENCE_POLICY == 'outlook-v1'
            and authorized_offset(attr, source, data['possible_offset_minutes'], config.HISTORICAL_TIMEZONE)):
        data['authorized_historical_timezone'] = config.HISTORICAL_TIMEZONE
    return dict(mime_part=path, units='DOM leaves' if doc.soup else 'decoded characters',
                start=reg.start, body_start=reg.body, end_exclusive=reg.end, depth=reg.depth,
                attribution=data, decoded_sha256_utf8=sha(doc.raw.encode()))


def unsafe_header(doc: Interpretation, seg: MessageSegment) -> str:
    """Identify content inside an attribution that would be unsafe to remove with it."""
    if seg.html:
        for node in doc.html.leaves[seg.html.start:seg.html.body]:
            if node.name in ('img', 'object', 'video', 'svg', 'input', 'iframe'):
                return 'Non-text content inside attribution'
            for tag in ([node] if isinstance(node, Tag) else []) + list(node.parents):
                if isinstance(tag, Tag):
                    issue = presentation_issue(tag, doc.html.styles.get(id(tag), {}))
                    if issue:
                        return 'Attribution presentation: ' + issue
            link = node.find_parent('a', href=True)
            if link and not automatic_link_label(link['href'], folded(link.get_text())):
                return 'Attribution contains an unverified link'
    if seg.plain:
        raw = doc.plain.raw[seg.plain.start:seg.plain.body]
        for m in re.finditer(r'([^\s<>]+@[^\s<>]+)<mailto:([^<>]+)>', raw, re.I):
            if m[1].casefold() != m[2].casefold():
                return 'Attribution mail link and label disagree'
    return ''


def outcome(layers: dict[str, LayerCheck]) -> str:
    """Combine applicable layer results, prioritizing demonstrated edits over uncertainty."""
    results = {v['result'] for v in layers.values()}
    if 'MODIFIED' in results:
        return 'MODIFIED'
    return 'UNCERTAIN' if 'UNCERTAIN' in results else 'EQUIVALENT'
