# SPDX-License-Identifier: AGPL-3.0-only
"""Classify historical decisions and flag retained material for human review.

These heuristics never authorize a cut. The independent source-cut and PDF
checks are mandatory gates in the rendering and verification subsystem.
"""
from __future__ import annotations

import re
import unicodedata
from bs4 import BeautifulSoup

from .html import SKIP_TAGS, image_key
from .models import MessageRow

def audit_text(text: str) -> str:
    """Normalize only layout whitespace and standard extraction ligatures.

    Preserve punctuation, currency, signs, capitalization and other symbols.
    This remains a heuristic comparison; a mismatch alone is inconclusive.
    """
    text = unicodedata.normalize('NFC', text)
    for glyph, letters in zip('ﬀﬁﬂﬃﬄﬅﬆ', ('ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st')):
        text = text.replace(glyph, letters)
    return ' '.join(text.split())


def review_retained(row: MessageRow, earlier: list[MessageRow]) -> list[str]:
    """Annotate decisions and flag suspicious retained history without mutating bodies."""
    plain, rich = row['reading_body'], row['_retained'].html
    decisions = row['quotation_decisions']
    issues = []
    soup = BeautifulSoup(rich or '', 'html.parser')
    if all(d['applied'] for d in decisions):
        marker = any(t.get_text(strip=True) for t in soup.select('blockquote, .gmail_attr, .moz-cite-prefix, .gmail_quote'))
        if marker or re.search(r'(?im)^\s*(?:>\s*\S|On .{1,250} wrote:\s*$|From:[^\n]+\n(?:Sent|Date):)', plain):
            issues.append('Review citation with no resolved attribution in retained content')
    # Compare authored text separately from the selected display alternative.
    # A discrepancy must remain visible to the native projection.
    current = row['_evidence'][None]
    if current.bridge is not None and current.bridge != current.text:
        issues.append('Authored MIME alternatives differ. Compare retained plain text with the HTML reading copy')
    if rich:
        for tag in soup.find_all(list(SKIP_TAGS)):
            tag.decompose()
        for image in soup.find_all('img'):
            _, alt = image_key(image)
            image.replace_with('[Image: ' + (alt or 'inline image; see archived resources') + ']')
    expected = (soup.body or soup).get_text(' ') if rich else plain
    normalized = audit_text(expected)
    authored = audit_text(current.text)
    earlier_text = {previous['sequence']: audit_text(previous['_evidence'][None].text) for previous in earlier}
    for sequence, candidate in earlier_text.items():
        if len(candidate) >= 100 and candidate in authored and candidate in normalized:
            issues.append('PotentialRedundancy: prior authored body ' + sequence + ' in current content')
    for decision, segment in zip(decisions, row['_interpretation'].segments, strict=True):
        material = row['_evidence'][segment.identifier]
        signature = audit_text(material.text)
        if decision['applied']:
            category = 'ManualOmission' if decision['manual_override'] else 'VerifiedOmitted'
        elif decision.get('application_error'):
            category = 'UnappliedOmission'
            issues.append('UnappliedOmission: ' + decision['application_error'])
        elif decision['outcome'] == 'MODIFIED':
            category = 'RetainedModified'
        elif decision['manual_override'] or decision.get('policy') or 'partial quotation' in decision['reason']:
            category = 'RetainedIntentionalQuotation'
        else:
            category = 'RetainedUncertain'
            if len(signature) > 40 and signature in earlier_text.values():
                issues.append('PotentialRedundancy: retained exact text of ' + str(decision['matched_sequence']))
        if not decision['applied'] and not material.text:
            issues.append('Attribution without a visible message body')
        decision['category'] = category
    if re.search(r'(?im)^(?:On .{1,250} wrote:|From:\s*[^:\n]+)$', expected.strip().split('\n')[-1]):
        issues.append('Check possible trailing attribution')
    if len(normalized) > max(4000, 4 * len(authored)) and not any(d['category'] == 'RetainedModified' for d in decisions):
        issues.append('Large retained history relative to current body')
    issues = list(dict.fromkeys(issues))
    for decision in decisions:
        decision['review_required'] = bool(issues or decision['outcome'] == 'UNCERTAIN' or decision['manual_override']
                                           or decision['category'] == 'RetainedModified')
    return issues
