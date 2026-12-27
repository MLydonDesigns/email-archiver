# SPDX-License-Identifier: AGPL-3.0-only
"""Represent and locate attributed quotation ranges in plain text and HTML."""
from __future__ import annotations

from bs4 import BeautifulSoup
from bs4 import Comment
from bs4 import NavigableString
from dataclasses import dataclass
from dataclasses import replace
import re

from . import config
from .models import MessageRow
from .html import BLOCK_TAGS, SKIP_TAGS, style_map
from .relationships import FIELD, HistoricalAttribution, PREFIX, ancestor_rows, folded, parse_historical_attribution, resolve_attribution

@dataclass(frozen=True)
class Line:
    """One logical line with positions in decoded text or the ordered HTML leaf list."""
    start: int
    end: int
    text: str
    depth: int = 0


@dataclass(frozen=True)
class Region:
    """Half-open range of decoded characters or DOM leaves, including attribution."""
    start: int
    body: int
    end: int
    attr: HistoricalAttribution
    depth: int


@dataclass
class Document:
    """Original decoded view, logical lines and optional DOM context for selecting ranges."""
    raw: str
    lines: list[Line]
    soup: BeautifulSoup | None = None
    leaves: tuple = ()
    styles: dict | None = None

    @property
    def length(self) -> int:
        """Return the number of plain characters or HTML leaves addressed by cut ranges."""
        return len(self.leaves) if self.soup is not None else len(self.raw)

    def project(self, spans: list[tuple[int, int]], *, exclude: bool = False) -> str:
        """Select disjoint ranges without deleting a retained descendant or losing styles."""
        spans = sorted(spans)
        cursor = 0
        parts = []
        for start, end in spans:
            if not cursor <= start <= end <= self.length:
                raise ValueError('Overlapping or invalid quotation ranges')
            parts.append(self.raw[cursor:start] if exclude else self.raw[start:end])
            cursor = end
        if self.soup is None:
            return ''.join(parts) + (self.raw[cursor:] if exclude else '')
        if not spans and exclude:
            return self.raw
        from copy import deepcopy
        # Keep stylesheet and ancestor context in a copy. The original tree
        # must remain intact for later comparisons and independent auditing.
        clone = deepcopy(self.soup)
        nodes = list(dom_leaves(clone))
        if len(nodes) != self.length:
            raise ValueError('DOM clone cannot be synchronized')
        marked = set()
        for start, end in spans:
            marked.update(range(start, end))
        discard = set(range(self.length)) - marked if not exclude else marked
        for i in sorted(discard, reverse=True):
            node = nodes[i]
            parent = node.parent
            node.extract()
            while parent and parent.name not in {'body', 'html', '[document]'}:
                if parent.contents:
                    break
                node, parent = parent, parent.parent
                node.extract()
        # Discard empty structural leftovers of omitted lists and quote wrappers.
        for tag in reversed(clone.find_all(['p', 'div', 'blockquote', 'li', 'ul', 'ol', 'section'])):
            if not tag.get_text(strip=True) and not tag.find(['img', 'hr', 'br', 'style', 'table']):
                tag.decompose()
        return str(clone)


def dom_leaves(soup: BeautifulSoup):
    """Enumerate visible text and structural nodes in the order used by saved ranges."""
    for node in (soup.body or soup).descendants:
        if isinstance(node, Comment) or node.find_parent(list(SKIP_TAGS)):
            continue
        if isinstance(node, NavigableString) or node.name in {'br', 'hr', 'img', 'svg', 'video', 'audio', 'iframe', 'object', 'input'}:
            yield node


def html_document(raw: str, *, historical_policy: str | None = None,
                  max_dom_nodes: int | None = None, max_dom_depth: int | None = None) -> Document:
    """Map HTML leaves to logical lines while retaining the full document for styling."""
    soup = BeautifulSoup(raw, 'html.parser')
    leaves = tuple(dom_leaves(soup))
    lines = []
    start = 0
    previous = None
    chunk = []
    for i, node in enumerate(leaves):
        container = node.find_parent(list(BLOCK_TAGS))
        if container is not previous or node.name in {'br', 'hr'}:
            if chunk:
                lines.append(Line(start, i, ''.join(chunk)))
            start = i
            chunk = []
        if node.name in {'br', 'hr'}:
            start = i + 1
        else:
            chunk.append(str(node) if not node.name else '\ufffc')
        previous = container
    if chunk:
        lines.append(Line(start, len(leaves), ''.join(chunk)))
    return Document(raw, lines, soup, leaves, style_map(soup, historical_policy=historical_policy,
                                                       max_dom_nodes=max_dom_nodes, max_dom_depth=max_dom_depth))


def plain_document(raw: str) -> Document:
    """Track character offsets before stripping indentation from the recognition view."""
    lines = []
    start = 0
    for line in raw.splitlines(keepends=True):
        prefix = PREFIX.match(line)
        depth = prefix[0].count('>') if prefix else 0
        lines.append(Line(start, start + len(line), PREFIX.sub('', line).rstrip('\r\n'), depth))
        start += len(line)
    return Document(raw, lines)


def headers(doc: Document) -> list[tuple[int, int, HistoricalAttribution]]:
    """Recognize bounded header fields, never free-standing labels or a sign-off."""
    result = []
    lines = doc.lines
    for i, line in enumerate(lines):
        first = folded(line.text)
        stop = i
        field = FIELD.fullmatch(first)
        if field and field[1].lower() == 'from':
            labels = ['from']
            for j in range(i + 1, min(i + 30, len(lines))):
                text = folded(lines[j].text)
                f = FIELD.fullmatch(text)
                if f:
                    label = f[1].lower()
                    if label in labels:
                        break
                    labels.append(label)
                    if label == 'subject':
                        stop = j
                        break
                elif text and (labels[-1] not in ('to', 'cc', 'from', 'bcc') or
                               not re.search(r'[^\s<>@]+@[^\s<>@]+', text)):
                    break
            if not (labels[-1] == 'subject' and 'to' in labels and labels[1] in {'sent', 'date'}):
                continue
        elif first.casefold().startswith('on '):
            for j in range(i, min(i + 4, len(lines))):
                if re.search(r'\bwrote:\s*$', lines[j].text, re.I):
                    stop = j
                    break
                if not lines[j].text.strip() or len(lines[j].text) > 700:
                    break
            else:
                continue
            if not re.search(r'\bwrote:\s*$', lines[stop].text, re.I):
                continue
        else:
            continue
        raw = '\n'.join(folded(x.text) for x in lines[i:stop + 1])
        attr = parse_historical_attribution(raw)
        if not attr.sender_address and not (attr.sender_name and attr.sent):
            continue
        if attr.kind == 'citation' and not attr.sent and not attr.sender_address:
            continue
        if result and i <= result[-1][1]:
            continue
        result.append((i, stop, attr))
    return result


def regions(doc: Document) -> list[Region]:
    """Bound each quoted message independently so nested history can be kept or cut."""
    boundaries = headers(doc)
    if len(boundaries) > config.MAX_HISTORY:
        raise ValueError('Too many historical segments for configured limit')
    result = []
    for k, (i, j, attr) in enumerate(boundaries):
        start = doc.lines[i].start
        if i and re.fullmatch(r'-+\s*Original Message\s*-+', folded(doc.lines[i - 1].text), re.I):
            start = doc.lines[i - 1].start
        body = doc.lines[j].end
        end = doc.lines[boundaries[k + 1][0]].start if k + 1 < len(boundaries) else doc.length
        if k + 1 < len(boundaries) and boundaries[k + 1][0]:
            prev = doc.lines[boundaries[k + 1][0] - 1]
            if re.fullmatch(r'-+\s*Original Message\s*-+', folded(prev.text), re.I):
                end = prev.start
        depth = doc.lines[i].depth
        if doc.soup is not None:
            # End Apple/Thunderbird and Gmail quotes at the matching blockquote.
            first = next((x for x in doc.leaves[body:end] if x.name == 'img' or
                          (not x.name and str(x).strip())), None)
            if first is not None:
                containers = first.find_parents('blockquote')
                depth = len(containers)
                if containers:
                    box = containers[0]
                    for pos in range(body, end):
                        if doc.leaves[pos] is first:
                            break
                    for pos in range(pos, end):
                        if all(p is not box for p in doc.leaves[pos].parents):
                            end = pos
                            break
        else:
            # A reply below a closed > block belongs to the current author.
            quoted_depth = None
            for x in doc.lines[j + 1:]:
                if x.start >= end:
                    break
                if not x.text.strip():
                    continue
                if quoted_depth is None:
                    quoted_depth = x.depth
                if x.depth < quoted_depth:
                    end = x.start
                    break
        result.append(Region(start, body, end, attr, depth))
    return result


@dataclass
class MessageSegment:
    """A quoted message with its paired ranges and the proposed historical source."""
    identifier: str
    plain: Region | None
    html: Region | None
    source: MessageRow | None
    identification: str


@dataclass
class Interpretation:
    """Parsed MIME views and the evidence for matching their quotation boundaries."""
    plain: Document | None
    html: Document | None
    segments: list[MessageSegment]
    aligned: bool


def include_outlook_dividers(plain: Document, html: Document, text_regions: list[Region],
                             html_regions: list[Region]) -> None:
    """Attach a paired Outlook line and rule to the header they introduce."""
    for i, (p, h) in enumerate(zip(text_regions, html_regions)):
        if p.attr.kind != 'outlook' or h.attr.kind != 'outlook':
            continue
        header = html.leaves[h.start]
        if not header.find_parent(id='divRplyFwdMsg'):
            continue
        line = re.search(r'(?m)^_{32}\r?\n\Z', plain.raw[:p.start])
        if not line:
            continue
        rule = h.start - 1
        while rule >= 0 and not html.leaves[rule].name and not str(html.leaves[rule]).strip():
            rule -= 1
        if rule < 0 or html.leaves[rule].name != 'hr':
            continue
        for regions_, start in ((text_regions, line.start()), (html_regions, rule)):
            if i and regions_[i - 1].end == regions_[i].start:
                regions_[i - 1] = replace(regions_[i - 1], end=start)
            regions_[i] = replace(regions_[i], start=start)


def interpret(row: MessageRow, rows: list[MessageRow]) -> Interpretation:
    """Align the two scans and require compatible source identities across alternatives."""
    from itertools import zip_longest
    docs = (plain_document(row['body']) if row['body_type'] == 'text/plain' else None,
            html_document(row['html_body']) if row.get('html_body') else None)
    plain, rich = [regions(d) if d else [] for d in docs]
    aligned = None in docs or len(plain) == len(rich)
    if aligned and plain and rich:
        include_outlook_dividers(*docs, plain, rich)
    candidates = ancestor_rows(row, rows)
    segments = []
    # Keep unpaired regions in the audit even if one alternative has fewer
    # quotations. Any boundary disagreement blocks automatic removal.
    for k, (p, h) in enumerate(zip_longest(plain, rich)):
        matches = [resolve_attribution(x.attr, candidates) for x in (p, h) if x]
        parent, reason = matches[0]
        if not aligned:
            parent, reason = None, 'Different numbers of plain and HTML attributions'
        elif any(x[0] is not parent for x in matches):
            parent, reason = None, 'MIME alternatives identify different historical records'
        ident = f"{row['sha256']}:{k+1}:{p.start if p else '-'}:{h.start if h else '-'}"
        segments.append(MessageSegment(ident, p, h, parent, reason))
    return Interpretation(*docs, segments, aligned)
