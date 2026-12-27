# SPDX-License-Identifier: AGPL-3.0-only
"""Translate verified retained and complete bodies to a narrow, data-only tree.

The archive is authoritative. No interpretation here authorizes omission.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from email import policy
from email.parser import BytesParser
from pathlib import Path
from hashlib import sha256
from urllib.parse import unquote
import re
import json
import shutil
from bs4 import BeautifulSoup, Comment, Doctype, Declaration, ProcessingInstruction, NavigableString, Tag
from PIL import Image
from .image_layout import source_layout


@dataclass
class Projection:
    nodes: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    source_checks: dict = field(default_factory=dict)


def literal(value):
    # Preserve Unicode; expose unsafe control characters instead of dropping them.
    return ''.join(c if c in '\n\t' or (ord(c) >= 32 and not 127 <= ord(c) <= 159 and not 0xD800 <= ord(c) <= 0xDFFF and ord(c) != 0x200B) else f'[U+{ord(c):04X}]' for c in str(value).replace('\r\n', '\n').replace('\r', '\n'))


def display_literal(value):
    # Source zero-width space is a legitimate break opportunity in body text.
    # Preserve it without displaying the diagnostic notation used in raw metadata.
    return "\u200b".join(literal(part) for part in str(value).split("\u200b"))


def node(kind, **values):
    return {'kind': kind, **values}


def plain_nodes(text):
    # Exact original labels and quotation prefixes, including indentation.
    return [node('plain', value=display_literal(text.replace('\r\n', '\n').replace('\r', '\n')).expandtabs(4))] if text else []


def digest(data):
    return sha256(data).hexdigest()


class HtmlProjection:
    """Map supported HTML constructs into a fixed Typst vocabulary; warn otherwise."""
    def __init__(self, archive, assets, attachments=(), signature_keys=None, mode='render', *, settings=None):
        from archiver import html
        self.html = html
        self.archive, self.assets = archive, assets
        self.attachments = list(attachments)
        self.signature_keys = signature_keys or {}
        self.mode = mode
        settings = settings or {}
        self.historical_policy = settings.get('HISTORICAL_EQUIVALENCE_POLICY')
        self.max_dom_nodes = settings.get('MAX_DOM_NODES')
        self.max_dom_depth = settings.get('MAX_DOM_DEPTH')
        self.warnings = []

    def warn(self, reason):
        if reason not in self.warnings:
            self.warnings.append(reason)

    def project(self, raw):
        self.warnings = []
        soup = BeautifulSoup(raw, 'html.parser')
        self.styles = self.html.style_map(soup, historical_policy=self.historical_policy,
                                         max_dom_nodes=self.max_dom_nodes, max_dom_depth=self.max_dom_depth)
        for issue in sorted(self.styles[None]):
            self.warn(issue)
        nodes = self.children(soup)
        from .source_audit import source_checks
        return Projection(nodes, list(self.warnings), source_checks(raw,nodes))

    def children(self, tag, pre=False):
        out = []
        for child in tag.children:
            out.extend(self.visit(child, pre))
        return out

    def visit(self, tag, pre=False):
        if isinstance(tag, Comment):
            if re.search(r'\[if\b', str(tag), re.I):
                self.warn('Conditional HTML preserved only in original representation')
            return []
        if isinstance(tag, (Doctype, Declaration, ProcessingInstruction)):
            return []
        if isinstance(tag, NavigableString):
            value = display_literal(tag)
            if not pre:
                value = re.sub(r'[\t\r\n\f ]+', ' ', value)
            return [node('text', value=value)] if value else []
        if not isinstance(tag, Tag):
            return []
        name = tag.name.lower()
        if name in self.html.SKIP_TAGS:
            if name not in {'head', 'meta', 'title', 'style'}:
                self.warn(f'Non-rendered HTML element <{name}>; original HTML retained')
            return []
        style = self.styles[id(tag)]
        issue = self.html.presentation_issue(tag, style, historical_policy=self.historical_policy)
        if issue == 'Unsupported HTML visibility or direction attribute':
            # Presentation only: the historical equivalence engine retains its
            # independent direction safeguards. Suppress a notice only for an
            # ordinary direction attribute supported by this renderer. Recheck
            # every other visibility, CSS and layout restriction independently.
            direction_attr = str(tag.get('dir','')).strip().lower()
            ordinary_block = name in {'p','div'} and name in self.html.BLOCK_TAGS and direction_attr in {'ltr','rtl'}
            ordinary_root = name in {'html','body'} and direction_attr=='ltr' and not (tag.parent and str(tag.parent.get('dir','ltr')).lower()!='ltr')
            css_direction = str(style.get('direction','')).strip().lower()
            css_bidi = str(style.get('unicode-bidi','normal')).strip().lower()
            if (ordinary_block or ordinary_root) and not tag.has_attr('hidden') and css_direction in ('',direction_attr) and css_bidi=='normal':
                # A shallow tag is sufficient for the core presentation check;
                # do not reparse descendants or mutate the source DOM.
                clone = BeautifulSoup('', 'html.parser').new_tag(name, attrs=dict(tag.attrs))
                clone.attrs.pop('dir',None)
                issue = self.html.presentation_issue(clone,style, historical_policy=self.historical_policy)
        if issue:
            self.warn(issue)
        if name == 'img':
            result = self.image(tag)
        elif name == 'br':
            result = [node('break')]
        elif name == 'hr':
            result = [node('rule')]
        elif name == 'pre':
            result = [node('pre', value=display_literal(tag.get_text()).expandtabs(4))]
        elif name in {'ul', 'ol'}:
            result = self.list_nodes(tag)
        elif name == 'table':
            result = self.table_nodes(tag)
        else:
            content = self.children(tag, pre)
            if name == 'a':
                url = str(tag.get('href', ''))
                safe = self.html.safe_href(url)
                if safe:
                    content = [node('link', url=safe, children=content or [node('text', value=literal(url))])]
                elif url:
                    self.warn('Unsupported hyperlink destination; shown as literal text')
                    content += [node('text', value=' [Destination: ' + literal(url) + ']')]
            weight = style.get('font-weight', '').lower()
            font_style = style.get('font-style', '').lower()
            decoration = style.get('text-decoration-line', style.get('text-decoration', '')).lower()
            formatting = {}
            if name in {'b','strong','th'} or weight in {'bold','bolder','600','700','800','900'}:
                formatting['bold'] = True
            if weight in {'normal','400'}:
                formatting['bold'] = False
            if name in {'em','i','cite'} or font_style in {'italic','oblique'}:
                formatting['italic'] = True
            if font_style == 'normal':
                formatting['italic'] = False
            if name == 'u' or 'underline' in decoration:
                formatting['underline'] = True
            if name in {'s','strike','del'} or 'line-through' in decoration:
                formatting['strike'] = True
            if name in {'sup','sub'}:
                formatting['script'] = name
            if name == 'code':
                formatting['mono'] = True
            direction = str(tag.get('dir', style.get('direction', ''))).strip().lower()
            if direction in {'ltr','rtl'} and name != 'bdo':
                formatting['direction'] = direction
            elif direction or name in {'bdo','bdi'}:
                self.warn('Explicit bidi isolation or override requires source review')
            color = self.html.css_color(style.get('color', ''))
            background = self.html.css_color(style.get('background-color', style.get('background', ''))) or ('FFFF00' if name == 'mark' else None)
            # Foreground white without a known dark background can disappear.
            if color and not issue and not (color == 'FFFFFF' and not background):
                formatting['color'] = color
            elif style.get('color'):
                self.warn('Foreground color not faithfully supported; displayed legibly')
            if background and not (color == background):
                formatting['background'] = background
            elif background:
                formatting.pop('color', None)
                self.warn('Identical foreground/background colors; text displayed legibly')
            # Explicitly warn about stylistic attributes beyond the limited vocabulary.
            for prop in ('font-size','font-family','text-align','width','height','margin-left','padding-left','white-space'):
                if prop in style:
                    self.warn(f'CSS {prop} not reproduced exactly')
            if formatting:
                content = [node('format', style=formatting, children=content)]
            if name == 'blockquote':
                result = [node('quote', children=content)]
            elif name in {'h1','h2','h3','h4','h5','h6'}:
                result = [node('heading', children=content)]
            elif name in self.html.BLOCK_TAGS:
                result = [node('paragraph', children=content, **({'direction': direction} if direction in ('ltr','rtl') else {}))]
            else:
                if name not in {'html','body','span','a','b','strong','i','em','cite','u','s','strike','del','sup','sub','font','mark','code','small','big','bdi','bdo','wbr'}:
                    self.warn(f'Unrecognized HTML element <{name}>; child text retained')
                result = content
        if issue:
            return [node('review', value=issue), *result]
        return result

    def list_nodes(self, tag):
        items = tag.find_all('li', recursive=False)
        rev = tag.has_attr('reversed')
        def integer(value, default):
            try:
                return int(value)
            except (TypeError, ValueError):
                self.warn('Invalid ordered-list number; fallback label used')
                return default
        current = integer(tag.get('start', len(items) if rev else 1), 1)
        result, output = [], []
        def flush():
            if result:
                output.append(node('list', items=list(result), ordered=tag.name=='ol'))
                result.clear()
        for item in tag.children:
            if isinstance(item, Comment) or isinstance(item,NavigableString) and not str(item).strip():
                continue
            if isinstance(item,Tag) and item.name=='li':
                current = integer(item.get('value', current), current)
                label = self.html.ordered_label(current, str(tag.get('type','1'))) + '.' if tag.name == 'ol' else {'circle':'◦','square':'▪'}.get(str(tag.get('type','disc')).lower(),'•')
                result.append({'label':label, 'children':self.visit(item)})
                current += -1 if rev else 1
            elif isinstance(item,Tag) and item.name in ('ul','ol') and result:
                # Outlook sometimes places a nested list directly after its LI.
                # Attach only to the immediately preceding item, never move it
                # past later siblings.
                result[-1]['children'].extend(self.visit(item))
            elif isinstance(item,Tag) and item.name in ('ul','ol'):
                # A leading nested list has no LI parent in the HTML. Preserve
                # the explicit depth, but do not invent a parent association.
                flush()
                continuation=self.visit(item)
                for child in continuation:
                    if child['kind']=='list':child['indent_extra']=child.get('indent_extra',0)+1
                output.extend(continuation)
                self.warn('Nested list continuation has no explicit parent item; original position and depth retained')
            else:
                flush()
                self.warn('Ambiguous list child retained in source order')
                output.extend(self.visit(item))
        flush()
        return output

    def table_nodes(self, tag):
        rows = [r for r in tag.find_all('tr') if r.find_parent('table') is tag]
        occupied = set()
        cells = []
        try:
            # Direct text outside cells can occur in malformed exports. Keep
            # it visible with a review marker rather than dropping it.
            for parent in [tag,*rows]:
                if any(isinstance(n,NavigableString) and not isinstance(n,Comment) and str(n).strip() for n in parent.children):
                    raise ValueError('text outside cells')
            for y, row in enumerate(rows):
                x = 0
                for cell in row.find_all(['th','td'], recursive=False):
                    while (x,y) in occupied:
                        x += 1
                    w,h = int(cell.get('colspan',1)), int(cell.get('rowspan',1))
                    if not (1 <= w <= 32 and 1 <= h <= 100 and y+h <= len(rows) and x+w <= 32):
                        raise ValueError('unsupported span')
                    area = {(i,j) for i in range(x,x+w) for j in range(y,y+h)}
                    if occupied & area:
                        raise ValueError('overlapping spans')
                    occupied |= area
                    cells.append({'x':x,'y':y,'w':w,'h':h,'header':cell.name=='th','children':self.visit(cell)})
                    x += w
            if not cells:
                raise ValueError('empty table')
        except (ValueError, TypeError):
            self.warn('Malformed or oversized table: cell associations require source review')
            return [node('review', value='Table fallback — source review required'), *self.children(tag)]
        captions = [node('paragraph', children=self.children(c)) for c in tag.find_all('caption', recursive=False)]
        return captions + [node('table', columns=max(i for i,j in occupied)+1, cells=cells)]

    def image(self, tag):
        src, alt = self.html.image_key(tag)
        # Exact CID or Content-Location match; never open arbitrary HTML paths.
        cid = unquote(src[4:]).strip('<>').casefold() if src.lower().startswith('cid:') else ''
        matches = [a for a in self.attachments if a['content_type'] in {'image/png','image/jpeg'} and ((cid and (a.get('content_id') or '').strip('<>').casefold()==cid) or (src and any(k.lower()=='content-location' and str(v).strip()==src for k,v in a.get('headers',[]))))]
        signature = self.signature_keys.get((src,alt))
        item = matches[0] if len(matches)==1 else None
        if item and signature and item['sha256']==signature['sha256']:
            if self.mode == 'hide':
                return []
            if self.mode == 'list':
                return [node('text', value='[Image: '+display_literal(alt or 'signature image')+']')]
        if item:
            raw = (self.archive / item['archive_path']).read_bytes()
            if digest(raw) != item['sha256']:
                raise ValueError('Inline resource digest mismatch')
            suffix = '.png' if item['content_type']=='image/png' else '.jpg'
            try:
                from io import BytesIO
                with Image.open(BytesIO(raw), formats=['PNG','JPEG']) as im:
                    if im.width*im.height > 16_000_000 or im.format != ('PNG' if suffix=='.png' else 'JPEG'):
                        raise ValueError('unsupported image')
                    dimensions = im.size
                    im.verify()
                name = item['sha256'] + suffix
                self.assets.mkdir(exist_ok=True)
                (self.assets/name).write_bytes(raw)
                style = self.styles[id(tag)]
                presentation = source_layout(tag,style,dimensions,self.warn)
                # Alt text is separate from body copy and source bytes remain authoritative.
                # Retain the actual alt attribute, including an explicitly empty value.
                source_alt = display_literal(tag.get('alt','')) if tag.has_attr('alt') else None
                if source_alt is None:
                    self.warn('Source image lacks alternative text; accessibility review required')
                background = self.html.css_color(style.get('background-color', style.get('background','')))
                return [node('image', path='assets/'+name, alt=display_literal(alt or item.get('filename') or 'Inline image'), source_alt=source_alt, presentation=presentation, image_style={'background':background} if background else {})]
            except (OSError, ValueError, Image.DecompressionBombError):
                self.warn('Local image cannot be safely rendered; original bytes retained')
        self.warn('Unresolved or unsupported image; original reference retained, no fetch attempted')
        return [node('text',value='[Image: '+display_literal(alt or 'unlabelled image')+' | '+literal(src)+']')]


def fields_from_message(msg):
    from archiver.metadata import header_value
    fields = []
    for name in ('From','Sender','To','Cc','Bcc','Date','Reply-To','Message-ID','In-Reply-To','References'):
        value = header_value(msg, name)
        if value or name in {'From','To','Cc','Bcc','Date','Message-ID'}:
            fields.append([name, literal(value or '(not supplied in source)')])
    return fields


def part_fields(part):
    fields = []
    for key, label in [('filename','Filename'),('disposition','Disposition'),('content_id','Content-ID'),('charset','Charset'),('representation','Representation'),('saved_as','Saved Path'),('bytes','Bytes'),('sha256','SHA-256')]:
        if part.get(key) is not None:
            fields.append([label,literal(part[key])])
    if part.get('embedded_records'):
        fields.append(['Child Records',', '.join(part['embedded_records'])])
    return fields


def resource_fields(items):
    return [[f"{a['record_id']} / {a['mime_path']}", literal(f"{a.get('filename') or '(unnamed)'} | {a['content_type']} | {a['bytes']} bytes")] for a in items]


def payload_body(archive, folder, part):
    from archiver.mime import decoded_text_from_entry
    raw = (folder / part['saved_as']).read_bytes()
    if digest(raw) != part['sha256']:
        raise ValueError('MIME body digest mismatch')
    return decoded_text_from_entry(part,raw)


def complete_documents(archive, row, assets, settings=None):
    from archiver.mime import raw_header_block
    full = (archive / (row.get('full_tex_path') or row['full_record_path'])).parent.parent
    documents = []
    for rec in row['records']:
        folder = full / rec['record_id']
        source = archive / row['original_path'] if rec['record_representation']=='original EML bytes' else folder / 'embedded-reserialized.eml'
        raw = source.read_bytes()
        if digest(raw) != rec['record_representation_sha256']:
            raise ValueError('Complete record digest mismatch')
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        items = [a for a in row['attachments'] if a['record_id']==rec['record_id']]
        converter = HtmlProjection(archive,assets,items,settings=settings)
        # Only eligible transfer-decoded views: attachment branches are never
        # promoted to enclosing message bodies. Render every alternative.
        views = [p for p in rec['mime_parts'] if p.get('saved_as') and p['content_type'] in {'text/plain','text/html'} and not p['attachment_or_inline_resource'] and p['representation']=='transfer-decoded payload']
        views.sort(key=lambda p:p['mime_path']!=rec['display_body_mime_path'])
        bodies = []
        source_warnings = list(rec['warnings'])
        warnings = []
        for p in views:
            value, warning = payload_body(archive, folder,p)
            projection = converter.project(value) if p['content_type']=='text/html' else Projection(plain_nodes(value))
            bodies.append({'label':f"MIME part {p['mime_path']} | {p['content_type']}", 'nodes':projection.nodes, 'source_checks':projection.source_checks})
            warnings.extend(projection.warnings)
            if warning:
                warnings.append(warning)
        info = rec['source']
        doc = {'type':'complete', 'id':rec['record_id'], 'subject':literal(msg.get('Subject','(subject not supplied)')), 'headers':fields_from_message(msg), 'bodies':bodies,
               'resources':resource_fields(items), 'material_notices':list(dict.fromkeys(map(literal,rec['warnings']))), 'source_warnings':list(dict.fromkeys(map(literal,source_warnings))), 'render_warnings':[w for w in dict.fromkeys(map(literal,warnings)) if w not in set(map(literal,source_warnings))], 'warnings':list(dict.fromkeys(map(literal,[*source_warnings,*warnings]))),
               'provenance':[['Sequence',info['sequence']],['Source File',literal(info['original_filename'])],['Archived Filename',literal(info['slugified_filename'])],['Source Bytes',str(info['bytes'])],['Source SHA-256',info['sha256']],['Record ID',rec['record_id']],['MIME Path',rec['mime_path_in_source']],['Representation',rec['record_representation']],['Record Bytes',str(rec['record_representation_bytes'])],['Record SHA-256',rec['record_representation_sha256']],['Generated UTC',rec['generated_utc']]],
               'raw_headers':literal(raw_header_block(raw)), 'parts':[{'label':f"Part {p['mime_path']} | {p['content_type']}", 'fields':part_fields(p), 'headers':[[literal(k),literal(v)] for k,v in p['headers']], 'defects':list(map(literal,p['defects']))} for p in rec['mime_parts']]}
        documents.append(doc)
    return documents


def reading_document(archive,row,assets,settings,mode=None):
    from archiver import html
    msg = BytesParser(policy=policy.default).parsebytes((archive / row['original_path']).read_bytes())
    main = row['records'][0]
    mode = mode or settings.get('SIGNATURE_IMAGE_MODE','list')
    # Reuse the existing recognition policy on original HTML. The recorded
    # review settings are passed explicitly, without mutating process configuration.
    part = next((p for p in main['mime_parts'] if p['mime_path']==main['display_body_mime_path'] and p['content_type']=='text/html'),None)
    original_html = None
    if part:
        original_html,_ = payload_body(archive,(archive / (row.get('full_tex_path') or row['full_record_path'])).parent,part)
    signatures, mapping = html.signature_resources(
        {**row, 'html_body': original_html},
        reviewed_labels=set(settings.get('SIGNATURE_IMAGE_ALT_TEXTS', [])),
        reviewed_hashes=set(settings.get('SIGNATURE_IMAGE_SHA256', [])),
    )
    recorded = {(a['mime_path'],a['sha256']) for a in row.get('signature_images',[])}
    sig_ids = {(a['mime_path'],a['sha256']) for a in signatures}
    if sig_ids != recorded:
        # No new omission decisions based on a changed classifier.
        mapping,signatures = {},[]
        signature_warning = ['Signature classification differs from archived decision; resources retained']
    else:
        signature_warning = []
    items = [a for a in row['attachments'] if a['record_id']==main['record_id']]
    converter = HtmlProjection(archive,assets,items,mapping,mode,settings=settings)
    plain = (archive / row['retained_plain_path']).read_text(encoding='utf8')
    rich = (archive / row['retained_html_path']).read_text(encoding='utf8') if row.get('retained_html_path') else None
    body = converter.project(rich) if rich is not None else Projection(plain_nodes(plain))
    listed = [a for a in row['attachments'] if a not in signatures or mode=='list']
    bodies = [{'label':'Retained HTML' if rich is not None else 'Retained plain text','nodes':body.nodes, 'source_checks':body.source_checks}]
    # Conflicting authored alternatives are significant information. The
    # production decision engine reports this uncertainty; the candidate also
    # displays the retained plain alternative in a distinctly labelled section.
    if rich is not None and any('Authored MIME alternatives differ' in w for w in row['warnings']):
        bodies.append({'label':'Retained plain alternative — differs from HTML','nodes':plain_nodes(plain)})
    headers = fields_from_message(msg)
    if row.get('reply_sequences'):
        headers.append(['Reply Record(s)',', '.join(row['reply_sequences'])])
    applied = [d for d in row.get('quotation_decisions',[]) if d['applied']]
    return {'type':'reading', 'id':'EMAIL '+row['sequence'],'sequence':row['sequence'],'subject':literal(row['subject']), 'headers':headers,
            'bodies':bodies, 'resources':resource_fields(listed),
            'material_notices':list(dict.fromkeys(map(literal,main['warnings']))),
            'source_warnings':list(dict.fromkeys(map(literal,row['warnings']))), 'render_warnings':[w for w in dict.fromkeys(map(literal,[*body.warnings,*signature_warning])) if w not in set(map(literal,row['warnings']))], 'warnings':list(dict.fromkeys(map(literal,[*row['warnings'],*body.warnings,*signature_warning]))),
            'provenance':[['Sequence',row['sequence']],['Source Filename',literal(row['filename'])],['Archived Filename',literal(row['name']+'.eml')],['Source SHA-256',row['sha256']],['Complete Record',main['record_id']]],
            'omissions': [{'segment_id':d['segment_id'],'matched_sequence':d.get('matched_sequence'),'category':d.get('category',d['action']),'reason':literal(d['reason'])} for d in applied], 'signature_mode':mode}
