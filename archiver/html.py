# SPDX-License-Identifier: AGPL-3.0-only
"""Local HTML interpretation, CSS handling, safe links and rendering of rich bodies."""
from __future__ import annotations

from pathlib import Path
from .models import Attachment, MessageRow
from bs4 import BeautifulSoup
from bs4 import Comment
from bs4 import NavigableString
from bs4 import Tag
from tinycss2.color3 import parse_color
from urllib.parse import unquote
from urllib.parse import urlsplit
import re
import shutil
import tinycss2

from . import config
from .historical_policy import benign_office_comments, benign_direction
from .common import canonical
from .tex import archive_escape, para_lines

BLOCK_TAGS = {'p', 'div', 'section', 'article', 'header', 'footer', 'blockquote', 'li', 'ul', 'ol', 'table', 'tr', 'td', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'pre', 'hr', 'address', 'dl', 'dt', 'dd'}


SKIP_TAGS = {'script', 'style', 'head', 'iframe', 'object', 'embed', 'template', 'noscript', 'meta', 'link', 'title'}


COLOR_NAMES = {'black': '000000', 'white': 'FFFFFF', 'red': 'FF0000', 'blue': '0000FF', 'green': '008000', 'yellow': 'FFFF00', 'purple': '800080', 'gray': '808080', 'grey': '808080', 'orange': 'FFA500', 'maroon': '800000', 'navy': '000080', 'teal': '008080', 'silver': 'C0C0C0', 'lime': '00FF00', 'fuchsia': 'FF00FF', 'aqua': '00FFFF', 'brown': 'A52A2A', 'darkred': '8B0000', 'darkblue': '00008B', 'darkgreen': '006400', 'rebeccapurple': '663399'}


def css_color(value: object) -> str | None:
    """Convert supported CSS colors to six hexadecimal digits for TeX and comparisons."""
    v = str(value).strip().lower()
    if v in COLOR_NAMES:
        return COLOR_NAMES[v]
    if re.fullmatch(r'#[0-9a-f]{6}', v):
        return v[1:].upper()
    if re.fullmatch(r'#[0-9a-f]{3}', v):
        return ''.join(c * 2 for c in v[1:]).upper()
    m = re.fullmatch(r'rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)', v)
    if m and all(0 <= int(x) <= 255 for x in m.groups()):
        return ''.join(f'{int(x):02X}' for x in m.groups())
    try:
        c = parse_color(v)
        if c is not None and c != 'currentColor' and c.alpha > 0:
            return ''.join(f'{max(0,min(255,round(x*255))):02X}' for x in (c.red, c.green, c.blue))
    except (TypeError, ValueError, AttributeError):
        pass
    return None


def _parse_declarations(raw: object) -> tuple[dict[str, str], bool]:
    parsed = [d for d in tinycss2.parse_declaration_list(str(raw), skip_comments=True,
                                                        skip_whitespace=True) if d.type == 'declaration']
    return ({d.lower_name: tinycss2.serialize(d.value).strip() for d in parsed},
            any(d.important for d in parsed))


def declarations(raw: object) -> dict[str, str]:
    """Read declared CSS values; callers select supported properties and never fetch URLs."""
    return _parse_declarations(raw)[0]


def style_map(soup: BeautifulSoup, *, historical_policy: str | None = None,
              max_dom_nodes: int | None = None, max_dom_depth: int | None = None) -> dict[int | None, dict[str, str] | set[str]]:
    """Resolve supported stylesheet and inline declarations for each parsed element."""
    historical_policy = config.HISTORICAL_EQUIVALENCE_POLICY if historical_policy is None else historical_policy
    max_dom_nodes = config.MAX_DOM_NODES if max_dom_nodes is None else max_dom_nodes
    max_dom_depth = config.MAX_DOM_DEPTH if max_dom_depth is None else max_dom_depth
    styles = {}
    for count, node in enumerate(soup.descendants, 1):
        if count > max_dom_nodes or sum(1 for _ in node.parents) > max_dom_depth:
            raise ValueError('HTML exceeds configured size or nesting limit')
    # Email styles are usually simple class/element selectors. CSS specificity
    # approximated for ordinary rules; inline declarations take precedence.
    rules = []
    issues = set()
    if any(re.search(r'\[if\b', str(c), re.I) for c in soup.find_all(string=lambda x: isinstance(x, Comment))):
        if historical_policy != 'outlook-v1' or not benign_office_comments(soup):
            issues.add('Conditional client-specific HTML markup')
    if soup.select('link[rel~=stylesheet]'):
        issues.add('External stylesheet unavailable')
    for tag in soup.find_all('style'):
        for rule in tinycss2.parse_stylesheet(tag.get_text(), skip_comments=True, skip_whitespace=True):
            if rule.type != 'qualified-rule':
                if rule.type == 'error' or (rule.type == 'at-rule' and rule.lower_at_keyword not in {'font-face', 'page', 'list'}):
                    issues.add('Conditional, imported or malformed stylesheet')
                continue
            decl, important = _parse_declarations(tinycss2.serialize(rule.content))
            if important:
                issues.add('Unsupported CSS !important precedence')
            for selector in tinycss2.serialize(rule.prelude).split(','):
                selector = selector.strip()
                if not selector:
                    continue
                if re.search(r'::|:(?:before|after|first-letter|first-line)\b', selector, re.I):
                    issues.add('Unsupported CSS pseudo-element selector')
                    continue
                specificity = (selector.count('#'), selector.count('.') + selector.count('[') + selector.count(':'), len(re.findall(r'(?:^|\s|>)\w+', selector)))
                rules.append((specificity, selector, decl))
    from soupsieve import SelectorSyntaxError
    for _, selector, decl in sorted(rules, key=lambda x:x[0]):
        try:
            for tag in soup.select(selector):
                styles.setdefault(id(tag), {}).update(decl)
        except (SelectorSyntaxError, NotImplementedError):
            issues.add('Unresolved stylesheet selector')
    styles[None] = issues
    for tag in soup.find_all(True):
        d = styles.setdefault(id(tag), {})
        if tag.name == 'font' and tag.get('color'):
            d.setdefault('color', tag['color'])
        decl, important = _parse_declarations(tag.get('style', ''))
        if important:
            issues.add('Unsupported CSS !important precedence')
        d.update(decl)
    return styles



# These mechanisms can affect meaning or order and are outside our renderer.
_UNSUPPORTED_PRESENTATION = frozenset({
    'opacity', 'filter', 'clip', 'clip-path', 'mask', 'mask-image', 'transform',
    'content', 'text-indent', 'unicode-bidi', 'direction', 'writing-mode',
    'vertical-align', 'letter-spacing', 'word-spacing', 'text-shadow',
    'background-image', 'overflow', 'overflow-x', 'overflow-y', 'z-index',
    'flex-direction', 'order', 'grid-area', 'grid-template', 'list-style',
    'list-style-type', 'list-style-image', 'font-variant', 'font-stretch',
})


def presentation_issue(tag: Tag, style: dict[str, str], *, historical_policy: str | None = None) -> str | None:
    """Flag presentation that may hide, reorder or materially change text.

    Normal font sizes, default static positioning, and ordinary email margins
    and padding are not treated as unknown evidence.
    """
    historical_policy = config.HISTORICAL_EQUIVALENCE_POLICY if historical_policy is None else historical_policy
    if (tag.has_attr('hidden') or tag.name in {'bdo', 'bdi'}
            or (tag.has_attr('dir') and (historical_policy != 'outlook-v1'
                                         or not benign_direction(tag)))):
        return 'Unsupported HTML visibility or direction attribute'
    if style.get('display', '').lower() in {'none', 'flex', 'grid', 'inline-flex', 'inline-grid'} or style.get('visibility', '').lower() in {'hidden', 'collapse'} or style.get('mso-hide', '').lower() == 'all':
        return 'Unsupported CSS visibility or layout'
    if style.get('position', '').lower() not in {'', 'static'}:
        return 'Unsupported CSS positioning'
    if any(prop in style for prop in ('top', 'right', 'bottom', 'left', 'inset')):
        return 'Unsupported CSS positioning offsets'
    benign = {'opacity': {'1', '1.0', '100%'}, 'overflow': {'visible'},
              'overflow-x': {'visible'}, 'overflow-y': {'visible'},
              'vertical-align': {'baseline'}, 'letter-spacing': {'normal'},
              'word-spacing': {'normal'}, 'direction': {'ltr'}, 'unicode-bidi': {'normal'},
              'text-indent': {'0', '0px', '0pt'}, 'filter': {'none'},
              'background-image': {'none'}, 'transform': {'none'},
              'font-variant': {'normal'}, 'font-stretch': {'normal'}, 'text-shadow': {'none'}}
    props = {prop for prop in _UNSUPPORTED_PRESENTATION & style.keys()
             if style[prop].strip().lower() not in benign.get(prop, set())}
    if props:
        return 'Unsupported CSS presentation: ' + ', '.join(sorted(props))
    size = str(style.get('font-size', '')).strip().lower()
    if size:
        if size in {'xx-small', 'x-small', 'smaller'}:
            return 'Uncertain small CSS font size'
        match = re.fullmatch(r'([+-]?\d+(?:\.\d+)?|[+-]?\.\d+)(px|pt|pc|em|rem|%|in|cm|mm)?', size)
        if match:
            value, unit = float(match[1]), match[2]
            if value <= 0 or (unit in {'px', 'pt'} and value < 6) or (unit in {'em', 'rem', 'pc'} and value < .5) or (unit == '%' and value < 50) or (unit == 'in' and value < .083) or (unit == 'cm' and value < .21) or (unit == 'mm' and value < 2.1):
                return 'Unsupported zero or very small CSS font size'
        elif size not in {'small', 'medium', 'large', 'x-large', 'xx-large', 'larger', 'inherit', 'initial', 'normal'}:
            return 'Unsupported CSS font size'
    if tag.name == 'font' and str(tag.get('size', '')) in {'0', '1', '-3', '-4'}:
        return 'Unsupported small HTML font size'
    return None

def safe_href(url: str) -> str | None:
    """Accept supported single-line destinations without contacting external services."""
    url = str(url).strip()
    # Do not emit executable schemes or ambiguous/multiline destinations.
    if not url or any(ord(c) < 33 or ord(c) == 127 for c in url):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() in {'https', 'http'} and parsed.netloc:
            return url
        if parsed.scheme.lower() in {'mailto', 'tel'} and parsed.path:
            return url
    except ValueError:
        pass
    return None


def latex_href(url: str, label: str, explicit_color: bool = False) -> str:
    """Escape a hyperlink destination separately from its already formatted label."""
    url = safe_href(url)
    if not url:
        return label
    # hyperref accepts escaped special characters in its URL argument.
    escaped = ''.join({'\\': r'\textbackslash{}', '{': r'\{', '}': r'\}', '%': r'\%', '#': r'\#', '&': r'\&', '_': r'\_', '$': r'\$', '^': r'\^{}', '~': r'\string~'}.get(c, c) for c in url)
    return r'\href{' + escaped + '}{' + (label if explicit_color else r'\textcolor[HTML]{174A87}{' + label + '}') + '}'


def inline_plain(text: str) -> str:
    """Turn supported plain-text link annotations and bare URLs into clickable labels."""
    # Convert common Outlook plain-text label<URL> and bare URLs to links.
    # Only the explicit label is displayed when it can be identified safely.
    out = []
    pos = 0
    pattern = r'(?P<label>[^\n<>]{1,100}?)<(?P<target>(?:https?://|mailto:|tel:)[^<>\s]+)>|(?P<bare>https?://[^\s<>]+)'
    for m in re.finditer(pattern, text, re.I):
        out.append(archive_escape(text[pos:m.start()]))
        if m['target']:
            label = m['label']
            target = m['target']
            lead = ''
            # Restrict label to text after a colon, sentence boundary or leading whitespace.
            cut = max(label.rfind(': '), label.rfind('. '))
            if cut >= 0:
                lead, label = label[:cut + 2], label[cut + 2:]
            out.append(archive_escape(lead) + latex_href(target, archive_escape(label or target)))
        else:
            target = m['bare']
            clean = target.rstrip('.,;!?')
            out.append(latex_href(clean, archive_escape(clean)) + archive_escape(target[len(clean):]))
        pos = m.end()
    out.append(archive_escape(text[pos:]))
    return ''.join(out)


def plain_rich_tex(text: str) -> str:
    """Render plain lines and group consecutive list items into native TeX lists."""
    lines = canonical(text).split('\n')
    out = []
    stack = []
    def close_all():
        while stack:
            out.append(r'\end{' + stack.pop()[1] + '}')
    for line in lines:
        m = re.match(r'^(\s*)([*•–-]|(?:\d+|[A-Za-z]|[IVXLCDMivxlcdm]+)[.)])\s+(\S.*)$', line)
        if m:
            indent = len(m[1].expandtabs(4))
            env = 'itemize' if m[2] in '*•–-' else 'enumerate'
            while stack and indent < stack[-1][0]:
                out.append(r'\end{' + stack.pop()[1] + '}')
            if stack and indent == stack[-1][0] and env != stack[-1][1]:
                out.append(r'\end{' + stack.pop()[1] + '}')
            if not stack or indent > stack[-1][0]:
                if len(stack) >= 3:
                    indent = stack[-1][0]
                else:
                    stack.append((indent, env))
                    out.append(r'\begin{' + env + '}')
            out.append(r'\item[{' + archive_escape(m[2]) + '}] ' + inline_plain(m[3]))
        elif not line.strip():
            close_all()
            out.append(r'\par\smallskip')
        elif stack and line.startswith(' '):
            out.append(inline_plain(line.strip()) + ' ')
        else:
            close_all()
            out.append(r'\noindent ' + inline_plain(line) + r'\par')
    close_all()
    return '\n'.join(out)


def image_key(node: Tag) -> tuple[str, str]:
    """Identify an HTML image reference by its source and alternative label."""
    return str(node.get('src', '')).strip(), str(node.get('alt', '')).strip()


def signature_evidence(node: Tag, item: Attachment, *,
                       reviewed_hashes: set[str] | None = None,
                       reviewed_labels: set[str] | None = None) -> bool:
    """Require positive context. A filename or an arbitrary CID is insufficient."""
    if item.get('disposition') == 'attachment':
        return False
    src, alt = image_key(node)
    if item['sha256'].casefold() in {s.casefold() for s in (config.SIGNATURE_IMAGE_SHA256 if reviewed_hashes is None else reviewed_hashes)}:
        return True
    if alt and alt.casefold() in {s.strip().casefold() for s in (config.SIGNATURE_IMAGE_ALT_TEXTS if reviewed_labels is None else reviewed_labels)}:
        return True
    if not src.lower().startswith('cid:') or node.find_parent('a') or not alt:
        return False
    if node.find_parent(class_=re.compile(r'^(gmail_signature|moz-signature|AppleMailSignature)$', re.I)):
        return bool(re.search(r'\b(logo|signature)\b', alt, re.I))
    block = node.find_parent('p')
    if not block or block.get_text(strip=True) or item.get('disposition') != 'inline':
        return False
    # Compact footer graphic immediately after a mail, phone and web contact block.
    before = block.find_all_previous('p', limit=7)
    after = next((p for p in block.find_all_next(['p', 'div']) if p.get_text(strip=True)), None)
    links = [x['href'] for p in before[:3] for x in p.select('a[href]')]
    width = re.search(r'width:\s*([\d.]+)(px|in)\b', node.get('style', ''))
    small = bool(width and re.fullmatch(r'\d+(?:\.\d+)?', width[1]) and
                 float(width[1]) * (96 if width[2] == 'in' else 1) <= 320)
    return (small and any(v.startswith('mailto:') for v in links)
            and any(v.startswith('https:') for v in links)
            and any(re.search(r'\d{3}[-. ]\d{3}[-. ]\d{4}', p.get_text()) for p in before)
            and (after is None or re.match(r'^(From:|On )', after.get_text(strip=True), re.I) is not None))


def signature_resources(row: MessageRow, *, reviewed_hashes: set[str] | None = None,
                        reviewed_labels: set[str] | None = None) -> tuple[list[Attachment], dict[tuple[str, str], Attachment]]:
    """Identify signature images through an exact reviewed alt label + MIME CID,
    or a reviewed payload hash. Never hide arbitrary image001.png attachments."""
    soup = BeautifulSoup(row.get('html_body') or '', 'html.parser')
    hashes = {x.casefold() for x in (config.SIGNATURE_IMAGE_SHA256 if reviewed_hashes is None else reviewed_hashes)}
    items = []
    mapping = {}
    for item in row['attachments']:
        if not item['content_type'].startswith('image/') or item.get('disposition') == 'attachment':
            continue
        if item['record_id'] != row['records'][0]['record_id']:
            continue
        cid = (item.get('content_id') or '').strip('<>').casefold()
        locations = {str(v).strip() for k, v in item.get('headers', []) if k.casefold() == 'content-location'}
        nodes = []
        for node in soup.find_all('img'):
            src, alt = image_key(node)
            source_matches = (bool(cid) and src.lower().startswith('cid:') and unquote(src[4:]).strip('<>').casefold() == cid) or (bool(src) and src in locations)
            if source_matches and signature_evidence(node, item, reviewed_hashes=reviewed_hashes, reviewed_labels=reviewed_labels):
                nodes.append(node)
        if nodes or (item.get('disposition') != 'attachment' and item['sha256'].casefold() in hashes):
            items.append(item)
            for node in nodes:
                mapping[image_key(node)] = item
    return items, mapping


def signature_display_map(root: Path, items: list[Attachment], mapping: dict[tuple[str, str], Attachment]) -> dict[tuple[str, str], str]:
    """Choose a placeholder, suppression or a verified local graphic for each signature."""
    if config.SIGNATURE_IMAGE_MODE == 'list':
        return {}
    result = {}
    for key, item in mapping.items():
        result[key] = ''
        if config.SIGNATURE_IMAGE_MODE != 'render':
            continue
        suffix = {'image/png': '.png', 'image/jpeg': '.jpg'}.get(item['content_type'])
        if suffix is None:
            result[key] = archive_escape('[Image: ' + (key[1] or 'signature image') + ']')
            continue
        # Local archived bytes only, a generated ASCII-only filename for TeX.
        filename = 'signature-' + item['sha256'] + suffix
        dest = root / config.SUPPORT_DIR / 'LaTeX Sources' / filename
        if not dest.exists():
            from PIL import Image
            with Image.open(root / item['archive_path'], formats=['JPEG', 'PNG']) as pic:
                if pic.width * pic.height > 16_000_000 or pic.format != ('PNG' if suffix == '.png' else 'JPEG'):
                    raise ValueError('Unsupported or oversized signature image')
                pic.verify()
            shutil.copyfile(root / item['archive_path'], dest)
        result[key] = r'\includegraphics[width=1.8in,height=0.8in,keepaspectratio]{' + filename + '}'
    return result



def ordered_label(number: int, kind: str) -> str:
    """Format HTML's decimal, alphabetic and Roman ordered-list labels."""
    if kind in {'a', 'A'} and 0 < number <= 10**8:
        label = ''
        while number:
            number, digit = divmod(number - 1, 26)
            label = chr(ord('a') + digit) + label
        return label.upper() if kind == 'A' else label
    if kind in {'i', 'I'} and 0 < number < 4000:
        label = ''
        for value, glyph in ((1000, 'M'), (900, 'CM'), (500, 'D'), (400, 'CD'), (100, 'C'), (90, 'XC'), (50, 'L'), (40, 'XL'), (10, 'X'), (9, 'IX'), (5, 'V'), (4, 'IV'), (1, 'I')):
            count, number = divmod(number, value)
            label += glyph * count
        return label.lower() if kind == 'i' else label
    return str(number)

def rich_html_tex(raw: str, signature_display: dict[tuple[str, str], str] | None = None) -> str:
    """Walk supported HTML in document order and emit escaped, styled TeX locally."""
    soup = BeautifulSoup(raw, 'html.parser')
    styles = style_map(soup)
    def render(node, depth=0, in_link=False, inherited_color=None):
        # Recurse through supported elements, passing color and list depth
        # down to children. Only escaped text reaches the generated document.
        if isinstance(node, Comment):
            return ''
        if isinstance(node, NavigableString):
            return archive_escape(re.sub(r'\s+', ' ', str(node)))
        if not isinstance(node, Tag) or node.name in SKIP_TAGS:
            return ''
        name = node.name
        s = styles.get(id(node), {})
        color = css_color(s.get('color', ''))
        effective_color = color or inherited_color
        presentation = presentation_issue(node, s)
        # Expose textual material even if the source presentation suppresses it.
        # The original DOM remains in the complete record.
        warning = archive_escape('[Presentation review: ' + presentation + '] ') if presentation else ''
        if name == 'pre':
            return '\n'.join(para_lines(node.get_text(), True))
        if name == 'br':
            return r'\leavevmode\newline{}'
        if name == 'hr':
            return '\n' + r'\par\smallskip\hrule\smallskip' + '\n'
        if name == 'img':
            key = image_key(node)
            if signature_display is not None and key in signature_display:
                return signature_display[key]
            return archive_escape('[Image: ' + str(node.get('alt') or 'inline image; see archived resources') + ']')
        if name in {'ul', 'ol'}:
            env = 'itemize' if name == 'ul' else 'enumerate'
            items = [x for x in node.children if isinstance(x, Tag) and x.name == 'li']
            if not items:
                return ''.join(render(c, depth, in_link, effective_color) for c in node.children)
            def integer(value, default):
                try:
                    return int(value)
                except (TypeError, ValueError):
                    return default
            reverse = node.has_attr('reversed')
            number = integer(node.get('start'), len(items) if reverse else 1)
            step = -1 if reverse else 1
            result = ['\\begin{' + env + '}'] if depth < 4 else []
            for item in node.children:
                if isinstance(item, Tag) and item.name == 'li':
                    number = integer(item.get('value'), number)
                    label = ordered_label(number, item.get('type', node.get('type', '1'))) + '.' if name == 'ol' else '•'
                    number += step
                    value = render(item, depth + 1, in_link, effective_color)
                    if depth < 4:
                        result.append(r'\item[{' + archive_escape(label) + '}] ' + value)
                    else:
                        result.append(r'\par\noindent ' + archive_escape(label) + ' ' + value)
                elif isinstance(item, Tag) or (isinstance(item, NavigableString) and str(item).strip()):
                    if depth < 4 and not any(x.startswith(r'\item') for x in result):
                        result.append(r'\item[] ')
                    result.append(render(item, depth + 1, in_link, effective_color))
            if depth >= 4:
                return '\n'.join(result)
            result.append('\\end{' + env + '}')
            return '\n' + '\n'.join(result) + '\n'
        if name == 'table':
            # Preserve each cell in reading order; avoid overflowing wide email tables.
            rows = []
            for tr in node.find_all('tr', recursive=True):
                if tr.find_parent('table') is not node:
                    continue
                cells = [render(c, depth, in_link, effective_color).strip() for c in tr.find_all(['td', 'th'], recursive=False)]
                rows.append(' \\quad | \\quad '.join(cells) + r'\par')
            return '\n' + r'\par\smallskip' + '\n'.join(rows) + r'\smallskip' + '\n'
        # Word stores the original label in an mso-list:Ignore span. Keep
        # the displayed label rather than substituting a new bullet or number.
        if name in {'p', 'div'} and not node.find_parent('li') and ('mso-list' in s or any('MsoListParagraph' in str(c) for c in node.get('class', []))):
            marker = next((child for child in node.find_all(True)
                           if styles.get(id(child), {}).get('mso-list', '').lower() == 'ignore'), None)
            if marker is not None:
                label = marker.get_text(strip=True)
                marker.extract()
                val = ''.join(render(c, depth, in_link, effective_color) for c in node.children).strip()
                if label and val:
                    return '\n' + r'\begin{itemize}\item[{' + archive_escape(label) + '}] ' + val + r'\end{itemize}' + '\n'
                return warning + archive_escape(label) + ' ' + val
        val = ''.join(render(c, depth, in_link or name == 'a', effective_color) for c in node.children)
        weight = s.get('font-weight', '').lower()
        if name in {'b', 'strong', 'th', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} or weight in {'bold', 'bolder', '600', '700', '800', '900'}:
            val = r'{\bfseries ' + val + '}'
        elif weight in {'normal', '400'}:
            val = r'{\mdseries ' + val + '}'
        if name in {'i', 'em', 'cite'} or s.get('font-style', '').lower() in {'italic', 'oblique'}:
            val = r'{\itshape ' + val + '}'
        elif s.get('font-style', '').lower() == 'normal':
            val = r'{\upshape ' + val + '}'
        # Underline only inline material; avoid boxing a paragraph or a list.
        decoration = s.get('text-decoration-line', s.get('text-decoration', '')).lower()
        if (name == 'u' or 'underline' in decoration) and name not in BLOCK_TAGS and not node.find(list(BLOCK_TAGS)):
            # Keep the link outside the underline so long labels can wrap.
            if not node.find(True) and len(val) > 48:
                val = ' '.join(r'\underline{' + word + '}' if word else '' for word in val.split(' '))
            else:
                val = r'\underline{' + val + '}'
        if name == 'a':
            val = latex_href(node.get('href', ''), val or archive_escape(node.get('href', '')), bool(effective_color))
        if name in {'sup', 'sub'}:
            val = ('\\textsuperscript{' if name == 'sup' else '\\textsubscript{') + val + '}'
        if name in {'s', 'strike', 'del'} or 'line-through' in decoration:
            val = r'\sout{' + val + '}'
        background = css_color(s.get('background-color', s.get('background', ''))) or ('FFFF00' if name == 'mark' else None)
        if background and name not in BLOCK_TAGS and not node.find(list(BLOCK_TAGS)):
            val = r'\colorbox[HTML]{' + background + '}{' + val + '}'
        color = css_color(s.get('color', ''))
        if color:
            val = r'{\color[HTML]{' + color + '}' + val + '}'
        val = warning + val
        if name == 'li':
            return val
        if name in BLOCK_TAGS:
            if not val.strip():
                return r'\par\smallskip' + '\n'
            return '\n' + r'\par ' + val + r'\par' + ('\\smallskip' if name in {'p', 'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} else '') + '\n'
        return val
    return render(soup.body or soup)


def html_visible(raw: str) -> str:
    """Derive a text view for HTML-only mail while retaining block and line breaks."""
    soup = BeautifulSoup(raw, 'html.parser')
    for tag in soup.find_all(list(SKIP_TAGS)):
        tag.decompose()
    for tag in soup.find_all('br'):
        tag.replace_with('\n')
    for tag in soup.find_all(list(BLOCK_TAGS)):
        tag.insert_before('\n')
        tag.append('\n')
    return (soup.body or soup).get_text()
