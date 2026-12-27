# SPDX-License-Identifier: AGPL-3.0-only
"""Source-relative image presentation and conservative rendering-only link isolation."""
from copy import deepcopy
import math
import re
import unicodedata
from bs4 import NavigableString, Comment

CSS_UNITS = {'px': .75, 'pt': 1., 'in': 72., 'cm': 72/2.54, 'mm': 72/25.4, 'pc': 12.}
MAX_WIDTH_PT, MAX_HEIGHT_PT = 468., 360.


def length_pt(value, *, html=False):
    """Fixed positive CSS lengths only. Unknown/relative units are not guessed."""
    if value is None or str(value).strip().lower() in ('', 'auto'):
        return None
    m = re.fullmatch(r'([+]?(?:\d+(?:\.\d*)?|\.\d+))\s*(px|pt|in|cm|mm|pc)?', str(value).strip().lower())
    if not m or (m[2] is None and not html):
        raise ValueError('Unsupported image dimension')
    v = float(m[1])*CSS_UNITS[m[2] or 'px']
    if not math.isfinite(v) or not 0 < v <= 100000:
        raise ValueError('Unsupported image dimension')
    return v


def source_layout(tag, style, pixels, warn):
    """Respect fixed CSS/HTML dimensions, then natural 96dpi CSS pixel size.

    Preserve aspect ratio within an authored bounding box. Cap the graphic to
    printable dimensions; the template can further shrink it in narrow containers.
    CSS percentages, em and complicated layouts are explicitly reviewable.
    """
    wpx,hpx=pixels
    raw={k:str(tag[k]) for k in ('width','height','align') if tag.has_attr(k)}
    css={k:style[k] for k in ('width','height','max-width','max-height','display','vertical-align','float','object-fit') if k in style}
    def dimension(key):
        """Resolve an authored fixed length and warn when its units cannot be reproduced."""
        try:
            return length_pt(css[key]) if key in css else length_pt(raw.get(key),html=True)
        except ValueError:
            warn('Unsupported source image dimension; intrinsic aspect ratio retained')
            return None
    width,height=dimension('width'),dimension('height')
    intrinsic=(wpx*.75,hpx*.75)
    if width is None and height is None: width,height=intrinsic
    elif width is None: width=height*wpx/hpx
    elif height is None: height=width*hpx/wpx
    else:
        factor=min(width/intrinsic[0],height/intrinsic[1])
        if abs(width/height-wpx/hpx)/(wpx/hpx)>.03:
            warn('Source image dimensions alter aspect ratio; contained without distortion')
        width,height=intrinsic[0]*factor,intrinsic[1]*factor
    for key,axis in [('max-width',0),('max-height',1)]:
        if key in css:
            try:
                limit=length_pt(css[key])
                if limit is not None:
                    factor=min(1,limit/(width,height)[axis]);width*=factor;height*=factor
            except ValueError:
                warn('Unsupported relative image size constraint; review presentation')
    if min(width,height)<.25:
        warn('Source image size is too small for legible rendering; intrinsic size used')
        width,height=intrinsic
    factor=min(1,MAX_WIDTH_PT/width,MAX_HEIGHT_PT/height)
    width,height=width*factor,height*factor
    if factor<1: warn('Image scaled to fit printable bounds; original pixels preserved')
    display=css.get('display','').strip().lower()
    floating=css.get('float','none').strip().lower()
    # An icon next to text is inline regardless of MIME/filename. Size alone
    # never makes an image decorative or authorizes an omission.
    inline=(display not in {'block','table','flex','grid','none'} and floating in {'','none'} and height<=24 and width<=120)
    align=css.get('vertical-align',raw.get('align','baseline')).strip().lower()
    if align not in ('baseline','middle','bottom','top','text-bottom','text-top'):
        warn('Unsupported source image alignment; baseline used');align='baseline'
    if floating not in ('','none') or display in ('flex','grid','table'):
        warn('Unsupported source image flow; displayed in normal document order')
    if css.get('object-fit','contain') not in ('contain','scale-down','none'):
        warn('Source image cropping or distortion not reproduced; full image retained')
    # Positive baseline moves upward from the bottom of the inline box.
    baseline=0.0 if align in ('baseline','bottom') else (min(4.,height*.25) if align in ('middle','text-bottom') else max(0.,height-9.))
    label=short_link_label(tag) if inline and width<=32 else None
    return {'mode':'inline' if inline else 'block','width_pt':round(width,4),'height_pt':round(height,4),
            'baseline_pt':round(baseline,4),'intrinsic_px':[wpx,hpx],'source_attributes':raw,'source_css':css,
            'visible_caption':False,'short_link_label':label}


def short_link_label(tag):
    """Conservative same-anchor, image-first, short LTR label grouping.

    Avoid unbreakable groups in narrow table cells; never invent labels or
    pair separate links just because they have the same destination.
    """
    anchor=tag.find_parent('a')
    if not anchor or not anchor.get('href') or len(anchor.find_all('img'))!=1 or tag.find_parent(['td','th']): return None
    before=[]; after=[]; found=False
    for item in anchor.descendants:
        if item is tag: found=True
        elif isinstance(item,NavigableString) and not isinstance(item,Comment):
            (after if found else before).append(str(item))
        elif found and getattr(item,'name',None) in {'br','p','div','table','ul','ol'}:return None
    clean=lambda v:re.sub(r'\s+',' ',v.replace('\u200b','')).strip()
    label=clean(''.join(after))
    if clean(''.join(before)) or not 0<len(label)<=32 or any(unicodedata.bidirectional(c) in {'R','AL','AN'} for c in label):return None
    return label


def group_short_image_links(doc):
    """Keep short same-anchor labels beside their images using a neutral box.

    The box contains the independent image link and styled text link as
    siblings; it does not apply text decorations to the image.
    """
    def linked_text(n,url,inside=False):
        """Recognize only text under the same link destination as the source image."""
        if n['kind']=='text':return n['value'] if inside else None
        if n['kind']=='link':
            if n['url']!=url:return None
            inside=True
        elif n['kind']!='format':return None
        parts=[linked_text(c,url,inside) for c in n.get('children',[])]
        return ''.join(parts) if all(p is not None for p in parts) else None
    clean=lambda v:re.sub(r'\s+',' ',v.replace('\u200b','')).strip()
    def visit(seq):
        """Walk nested body, list and table children without losing inherited structure."""
        seq=deepcopy(seq)
        for n in seq:
            if 'children' in n:n['children']=visit(n['children'])
            for k in ('items','cells'):
                for item in n.get(k,[]):item['children']=visit(item['children'])
        out=[];i=0
        while i<len(seq):
            n=seq[i];p=n.get('presentation',{});label=p.get('short_link_label');url=n.get('image_url')
            if n['kind']=='image' and p.get('mode')=='inline' and label and url:
                j=i+1;parts=[]
                while j<len(seq):
                    t=linked_text(seq[j],url)
                    if t is None:break
                    parts.append(t);j+=1;joined=clean(''.join(parts))
                    if joined==label:
                        out.append({'kind':'inline_group','children':seq[i:j]});i=j;break
                    if not label.startswith(joined):break
                else:joined=None
                if i==j:continue
            out.append(n);i+=1
        return out
    result=deepcopy(doc)
    for body in result['bodies']:body['nodes']=visit(body['nodes'])
    if leaf_signature(result)!=leaf_signature(doc):raise ValueError('Inline grouping changed documentary content')
    return result

def has_image(n):
    """Find image descendants without treating containers as image occurrences."""
    return n['kind']=='image' or any(has_image(c) for c in n.get('children',[])) or any(has_image(c) for k in ('items','cells') for i in n.get(k,[]) for c in i['children'])


def isolate_images(doc):
    """Promote image leaves out of inline decoration/link wrappers.

    This is the V5.1 tested transformation. Fail closed if a wrapper spans a
    nested block with images: such scopes need explicit semantic handling.
    The caller keeps the original projected document for independent audit.
    """
    def visit(seq):
        """Walk nested body, list and table children without losing inherited structure."""
        out=[]
        for original in seq:
            n=deepcopy(original); kind=n['kind']
            if 'children' in n: n['children']=visit(n['children'])
            for k in ('items','cells'):
                for i in n.get(k,[]): i['children']=visit(i['children'])
            if kind in ('format','link') and any(has_image(c) for c in n['children']):
                pending=[]
                for c in n['children']:
                    if c['kind']!='image':
                        if has_image(c):
                            # Text-only scopes spanning a paragraph may be safely
                            # pushed into that paragraph's contents. Do not do this
                            # for hyperlinks or decorations around complex blocks.
                            if kind=='format' and c['kind'] in ('paragraph','heading','quote') and not set(n['style']) & {'background','underline','strike','script'}:
                                if pending: out.append({**n,'children':pending});pending=[]
                                out.append({**c,'children':visit([{**n,'children':c['children']}])})
                                continue
                            raise ValueError('Image inside non-inline wrapper; needs separate review')
                        pending.append(c); continue
                    if pending: out.append({**n,'children':pending});pending=[]
                    if kind=='link':
                        if 'image_url' in c and c['image_url']!=n['url']: raise ValueError('Nested conflicting image links')
                        c['image_url']=n['url']
                    else: c['image_style']={**n['style'],**c.get('image_style',{})}
                    out.append(c)
                if pending: out.append({**n,'children':pending})
            else: out.append(n)
        return out
    result=deepcopy(doc)
    for b in result['bodies']: b['nodes']=visit(b['nodes'])
    if leaf_signature(result)!=leaf_signature(doc):
        raise ValueError('Image normalization changed source content, styles or links')
    return result


def leaf_signature(doc):
    """Verify leaf data, ordered effective image style and text scopes/links."""
    result=[]
    def visit(seq,styles=(),urls=()):
        """Walk nested body, list and table children without losing inherited structure."""
        for n in seq:
            k=n['kind']
            if k=='format': visit(n['children'],styles+(n['style'],),urls)
            elif k=='link': visit(n['children'],styles,urls+(n['url'],))
            elif k=='image':
                merged={}
                for s in styles: merged.update(s)
                merged.update(n.get('image_style',{}))
                plain={k:v for k,v in n.items() if k not in ('image_style','image_url')}
                result.append(('image',plain,merged,urls[-1] if urls else n.get('image_url')))
            elif 'children' in n: visit(n['children'],styles,urls)
            elif 'items' in n or 'cells' in n:
                for key in ('items','cells'):
                    for item in n.get(key,[]): visit(item['children'],styles,urls)
            else: result.append((k,n,styles,urls))
    for b in doc['bodies']: visit(b['nodes'])
    return result


def image_occurrences(documents):
    """Original source-image occurrences and inherited links for independent audit."""
    def visit(seq, url=None):
        """Walk nested body, list and table children without losing inherited structure."""
        for n in seq:
            if n['kind']=='image': yield n,n.get('image_url',url)
            else:
                yield from visit(n.get('children',[]),n['url'] if n['kind']=='link' else url)
                for key in ('items','cells'):
                    for i in n.get(key,[]): yield from visit(i['children'],url)
    for d in documents:
        for b in d['bodies']: yield from visit(b['nodes'])
