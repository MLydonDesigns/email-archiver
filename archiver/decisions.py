# SPDX-License-Identifier: AGPL-3.0-only
"""Apply preservation and omission policy and synchronize retained body views."""
from __future__ import annotations

from dataclasses import dataclass
import re

from . import config
from .common import sha
from .models import MessageRow, QuotationDecision
from .evidence import Features, compare_evidence, effective_style, location, outcome, prepare, unsafe_header
from .html import html_visible
from .relationships import attribution_difference
from .segments import Document, MessageSegment, html_document
FORWARD_MARK = re.compile(r'(?im)^\s*(?:[-_ ]*(?:forwarded message|begin forwarded message)[-_: ]*)\s*$')

def decide(row: MessageRow, rows: list[MessageRow], seg: MessageSegment, prior: list[QuotationDecision], enabled: bool) -> QuotationDecision:
    """Record attribution, comparison and policy evidence before applying any deletion."""
    doc = row['_interpretation']
    source = seg.source
    q = row['_evidence'][seg.identifier]
    decision = dict(segment_id=seg.identifier, source_sequence=row['sequence'], source_sha256=row['sha256'],
                    source_message_id=row['message_id'], source_mime_path=row['body_path'],
                    matched_sequence=source['sequence'] if source else None,
                    matched_message_id=source['message_id'] if source else None,
                    locations={}, manual_override=None, normalizations=[], action='retain',
                    candidate=True, verified=False, applied=False)
    for key, path in (('html', row.get('display_body_path')), ('plain', row['body_path'])):
        part = getattr(seg, key)
        if part:
            decision['locations'][key] = location(getattr(doc, key), part, path, source)
    # A matching body alone cannot justify deleting an attribution containing
    # extra material, a forwarded selection or an unreliable MIME view.
    blocked = unsafe_header(doc, seg)
    if not doc.aligned:
        blocked = 'Unpaired MIME quotation boundaries'
    if source and source.get('date_utc') and row.get('date_utc') and source['date_utc'] > row['date_utc']:
        blocked = 'Referenced record postdates the reply'
    if not row.get('matchable') or (source and not source.get('matchable')):
        blocked = 'Unreliable decoding, MIME body selection, duplicate source or chronology'
    if FORWARD_MARK.search(row['body']) or re.match(r'^\s*fw(?:d)?:', row.get('subject', ''), re.I):
        blocked = 'Forwarded message retained with its context'
    if not source:
        blocked = blocked or seg.identification
    checks = {}
    reason = seg.identification
    if source:
        for region in (seg.plain, seg.html):
            if region:
                blocked = blocked or attribution_difference(region.attr, source)
        prepare(source, rows)
        ref = source['_evidence'][None]
        source_doc = source['_interpretation']
        if not source_doc.aligned:
            blocked = 'Archived MIME boundaries disagree'
        for key in ('plain', 'html'):
            source_view = getattr(source_doc, key)
            if not source_view:
                continue
            for idx, x in enumerate(source_doc.segments):
                reg = getattr(x, key)
                if not reg or reg.end == source_view.length:
                    continue
                following = source_doc.segments[idx + 1:idx + 2]
                next_reg = getattr(following[0], key) if following else None
                stop = next_reg.start if next_reg else source_view.length
                if key == 'html':
                    extra = any(n.name == 'img' or (not n.name and str(n).strip()) for n in source_view.leaves[reg.end:stop])
                else:
                    extra = bool(source_view.raw[reg.end:stop].strip())
                if extra:
                    blocked = 'Archived author content continues after a closed quote'

        checks, changes = compare_evidence(q, ref)
        if seg.plain and q.plain != doc.plain.raw[seg.plain.body:seg.plain.end].replace('\r\n', '\n').replace('\r', '\n'):
            changes.append('Removed shared quote indentation for comparison')
        decision['normalizations'] = changes
        decision['matched_source_sha256'] = source['sha256']
        decision['reference_record'] = source['sequence']
        if outcome(checks) == 'MODIFIED':
            # Only consider copies carried inside a separately verified reproduction
            # of an intervening ancestor. A fresh edit must survive in its own record.
            for enclosing in reversed(prior):
                # Require the same contiguous history, including intervening
                # source identities. An unrelated later selection is not a replay.
                prior_index = prior.index(enclosing)
                chain = doc.segments[prior_index:len(prior) + 1]
                if any(getattr(left, k) and getattr(right, k) and
                       getattr(left, k).end != getattr(right, k).start
                       for left, right in zip(chain, chain[1:]) for k in ('plain', 'html')):
                    continue
                if not enclosing['verified']:
                    continue
                carrier = next((r for r in rows if r['sequence'] == enclosing['matched_sequence']), None)
                if not carrier or not carrier.get('matchable'):
                    continue
                matches = [x for x in carrier['_interpretation'].segments if x.source is source]
                if len(matches) != 1:
                    continue
                old = matches[0]
                carried = carrier['_interpretation'].segments
                if (carried.index(old) != len(chain) - 2 or
                        any(a.source is not b.source or not a.source for a, b in zip(chain[1:], carried))):
                    continue
                copy = carrier['_evidence'][old.identifier]
                if outcome(compare_evidence(copy, ref)[0]) != 'MODIFIED':
                    continue
                replay, steps = compare_evidence(q, copy)
                if outcome(replay) == 'EQUIVALENT' and not unsafe_header(carrier['_interpretation'], old):
                    decision.update(reference_record=carrier['sequence'], reference_segment=old.identifier,
                                    reference_sha256=carrier['sha256'], original_layers=checks,
                                    normalizations=steps)
                    checks = replay
                    decision['original_normalizations'] = changes
                    reason = 'Unchanged reproduction of an earlier edited segment'
                    break
        if q.text and q.text != ref.text and q.text in ref.text:
            blocked = 'Selected partial quotation retained'
    checks['relationship'] = {'result': 'EQUIVALENT' if source else 'UNCERTAIN', 'reason': seg.identification}
    if blocked:
        checks['safeguards'] = {'result': 'UNCERTAIN', 'reason': blocked}
    result = outcome(checks)
    if blocked:
        result = 'UNCERTAIN'
        reason = blocked
    elif result != 'EQUIVALENT':
        reason = '; '.join(k + ' ' + v['reason'] for k, v in checks.items() if v['result'] in {'MODIFIED', 'UNCERTAIN'})
    else:
        reason += '. All available comparison layers agree'
    # Separate the evidence from the user's policy. A manual action must
    # remain distinguishable from a verified match in the decision log.
    preserve = (row['message_id'] in config.PRESERVE_MESSAGE_IDS or row['sha256'] in config.PRESERVE_SOURCE_SHA256
                or seg.identifier in config.PRESERVE_SEGMENTS)
    manual = seg.identifier in config.MANUAL_OMIT_SEGMENTS and not blocked and not preserve and enabled
    remove = enabled and not preserve and (manual or result == 'EQUIVALENT')
    decision.update(layers=checks, outcome=result, verified=result == 'EQUIVALENT', reason=reason,
                    approved=remove, manual_override='preserve' if preserve else 'omit' if manual else None)
    if manual:
        decision['manual_authorization'] = dict(config.MANUAL_OMIT_AUTHORIZATIONS.get(seg.identifier, {}))
        if not decision['manual_authorization']:
            decision['manual_authorization_status'] = 'Legacy segment override; reviewer metadata not supplied'
    if not enabled:
        decision['policy'] = 'Automatic omission disabled'
    if remove:
        if seg.plain:
            raw = doc.plain.raw[seg.plain.start:seg.plain.end]
            decision.update(removed_content=raw, removed_content_sha256_utf8=sha(raw.encode()),
                            representation='Decoded text with original line endings')
        if seg.html:
            fragment = doc.html.project([(seg.html.start, seg.html.end)])
            decision.update(removed_html_reserialized=fragment, removed_html_sha256_utf8=sha(fragment.encode()),
                            html_location='Parser-reserialized DOM selection with ancestor and stylesheet context')
    return decision


@dataclass(frozen=True)
class RetainedMessage:
    """The two reading views produced by one common set of approved decisions."""
    plain: str | None
    html: str | None


def surviving_content(doc: Document, spans: list[tuple[int, int]]) -> list:
    """Check preserved leaves and their resolved styles after reparsing a projection."""
    skip = {i for start, stop in spans for i in range(start, stop)}
    cache, features, items = {}, Features(), []
    for i, node in enumerate(doc.leaves):
        if i in skip or (not node.name and not str(node).strip()):
            continue
        anchor = node.find_parent('a', href=True)
        value = (node.name, sorted(node.attrs.items())) if node.name else str(node)
        style = effective_style(node if node.name else node.parent, doc, features, cache)
        items.append((value, anchor['href'] if anchor else None, style))
    return items


def evaluate_message_segments(row: MessageRow, rows: list[MessageRow], enabled: bool=True) -> tuple[list[QuotationDecision], list[QuotationDecision]]:
    """Update the row with synchronized views; return applied omissions, then all decisions."""
    doc = prepare(row, rows)
    decisions, cuts = [], {'plain': [], 'html': []}
    for seg in doc.segments:
        decision = decide(row, rows, seg, decisions, enabled)
        decisions.append(decision)
        if decision['approved']:
            for key in cuts:
                part = getattr(seg, key)
                if part:
                    cuts[key].append((part.start, part.end))
    def retained(key):
        """Project one decoded representation using exactly the approved cut ranges."""
        document = getattr(doc, key)
        return document.project(cuts[key], exclude=True) if document else None
    error = ''
    try:
        result = RetainedMessage(retained('plain'), retained('html'))
        if cuts['html'] and (surviving_content(doc.html, cuts['html']) !=
                             surviving_content(html_document(result.html), [])):
            error = 'Retained HTML content or styles changed during projection'
        if cuts['plain']:
            check = doc.plain.raw
            for start, stop in reversed(cuts['plain']):
                check = check[:start] + check[stop:]
            if check != result.plain:
                error = 'Retained text does not match original outside cuts'
    except ValueError as exc:
        error = 'Could not synchronize retained bodies: ' + str(exc)
    if error:
        # Roll back both views together. Otherwise the saved text and the
        # HTML used for the PDF could tell different versions of the exchange.
        result = RetainedMessage(doc.plain.raw if doc.plain else None, doc.html.raw if doc.html else None)
        row['warnings'].append(error)
    row['_retained'] = result
    row['reading_body'] = result.plain if result.plain is not None else html_visible(result.html or '')
    row['quotation_decisions'] = decisions
    for d in decisions:
        if d['approved'] and error:
            d.update(application_error=error, reason=d['reason'] + '. Retained: ' + error)
            for key in list(d):
                if key.startswith('removed_'):
                    del d[key]
        elif d['approved']:
            d.update(action='omit', applied=True)
        elif d['outcome'] == 'UNCERTAIN':
            row['warnings'].append(f"Segment {d['segment_id'].split(':')[1]}: {d['reason']}")
    return [d for d in decisions if d['applied']], decisions
