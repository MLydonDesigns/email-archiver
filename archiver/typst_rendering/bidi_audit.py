# SPDX-License-Identifier: AGPL-3.0-only
"""Conservative reconstruction of fragmented horizontal RTL PDF baselines.

No expected/source string is used to choose a permutation. Unsupported geometry,
embedding, combining marks in odd runs and ambiguous islands are review cases.
Character inventory is only a coverage guard, never an acceptance comparison.
"""
from collections import Counter
import unicodedata as ud

BASELINE_TOL = 0.6  # points; only join genuinely shared physical baselines
EDGE_TOL = 0.15


def strong(value):
    """Find the first strong bidi class; neutral punctuation does not choose direction."""
    return next((ud.bidirectional(c) for c in value if ud.bidirectional(c) in ('L','R','AL')), None)


def has_rtl(value):
    """Detect source or extracted characters with strong right-to-left direction."""
    return any(ud.bidirectional(c) in ('R','AL') for c in value)


def line_text(line):
    """Join extracted spans in their supplied order, before any bidi reconstruction."""
    return ''.join(s['text'] for s in line['spans'])


def baseline(line):
    """Return a horizontal baseline only when all span origins agree within tolerance."""
    if tuple(line.get('dir', (1,0))) != (1.,0.) or line.get('wmode',0)!=0:
        return None
    origins=[s.get('origin') for s in line['spans'] if s['text']]
    if not origins or any(o is None for o in origins):return None
    ys=[o[1] for o in origins]
    return ys[0] if max(ys)-min(ys)<=BASELINE_TOL else None


def groups(lines):
    """Group only consecutive extraction lines sharing a horizontal baseline."""
    pending=[]; y=None
    for line in lines:
        ly=baseline(line)
        if pending and (y is None or ly is None or abs(y-ly)>BASELINE_TOL):
            yield pending;pending=[]
        if not pending:y=ly
        pending.append(line)
    if pending:yield pending


def reconstruct_split_rtl(lines, traces, compact):
    """Reconstruct a restricted RTL line with independently ordered LTR islands.

    Require descending nonoverlapping extracted fragments, RTL first strong
    character, one-to-one trace membership, levels 0/1 and nonoverlapping trace
    intervals. Walk the physical spans from right to left; keep level-zero
    islands internally in LTR order and reverse odd spans internally. A sequence
    of adjacent LTR content spans is ambiguous without additional evidence.
    """
    if len(lines)<2:return None
    y=baseline(lines[0]); raw=''.join(line_text(l) for l in lines)
    if y is None or strong(raw) not in ('R','AL'):return None
    if any(baseline(l) is None or abs(baseline(l)-y)>BASELINE_TOL for l in lines):return None
    boxes=[l['bbox'] for l in lines]
    # The fragments must already identify a single descending horizontal line.
    # Reject columns, overlap and reordered/noncontiguous extraction fragments.
    if any(b[2]>a[0]+EDGE_TOL or a[0]-b[2]>4 for a,b in zip(boxes,boxes[1:])):return None
    left,right=boxes[-1][0],boxes[0][2]
    runs=[]
    for span in traces:
        chars=span.get('chars',[])
        if not chars:continue
        near=[abs(c[2][1]-y)<=BASELINE_TOL for c in chars]
        if not any(near):continue
        x0,_,x1,_=span['bbox']
        if x1<=left+EDGE_TOL or x0>=right-EDGE_TOL:continue
        if not all(near) or x0<left-EDGE_TOL or x1>right+EDGE_TOL:return None
        if tuple(span.get('dir',(1,0)))!=(1.,0.) or span.get('wmode',0)!=0 or span.get('type',0)!=0:return None
        level=span.get('bidi_lvl')
        if level not in (0,1):return None
        value=''.join(chr(c[0]) for c in chars)
        if not value or '\ufffd' in value or any(ud.category(c)=='Cf' for c in value):return None
        if level==1 and any(not (ud.bidirectional(c) in ('R','AL') and ud.category(c).startswith('L') or c.isspace()) for c in value):return None
        if level==0 and has_rtl(value):return None
        # Origins must agree with the visual order used by the trace API.
        if any(b[2][0]<a[2][0]-EDGE_TOL for a,b in zip(chars,chars[1:])):return None
        runs.append((x0,x1,level,value))
    if not runs or not any(r[2]==1 for r in runs):return None
    if Counter(compact(''.join(r[3] for r in runs)))!=Counter(compact(raw)):return None
    runs.sort(key=lambda r:r[0],reverse=True)
    if any(b[1]>a[0]+EDGE_TOL or a[0]-b[1]>4 for a,b in zip(runs,runs[1:])):return None
    # Do not guess order for a multi-span LTR island (font changes, etc.).
    prior_ltr=False; out=[]
    for _,_,level,value in runs:
        is_ltr=level==0 and any(ud.bidirectional(c) in ('L','EN','AN') for c in value)
        if is_ltr and prior_ltr:return None
        # A neutral span alone does not delimit two independent LTR islands.
        # Refuse multiple LTR content spans until an actual RTL run intervenes.
        if level==1:prior_ltr=False
        elif is_ltr:prior_ltr=True
        out.append(value[::-1] if level==1 else value)
    return ''.join(out)
