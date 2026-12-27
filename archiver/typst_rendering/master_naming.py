# SPDX-License-Identifier: AGPL-3.0-only
"""Stable correspondence-volume names, independent of the build clock."""
from __future__ import annotations

from datetime import datetime, timezone
from email.message import Message
import re

from .. import config
from ..metadata import subject_slug


def latest_date(rows: list[dict]) -> str:
    """Use the last unambiguous source Date in UTC, never the build clock."""
    dates = [datetime.fromisoformat(row['date_utc'].replace('Z', '+00:00'))
             for row in rows if row.get('date_utc')]
    if any(d.tzinfo is None for d in dates):
        raise ValueError('Naive source date in archive inventory')
    return max(dates).astimezone(timezone.utc).date().isoformat() if dates else 'UnknownDate'


def chain_subject(rows: list[dict]) -> str:
    """Use resolved roots, preserving the application's normalized subject labels."""
    roots = [r for r in rows if not r.get('parent_id') or r.get('graph_uncertain')]
    ordinary = {r['subject_slug'] for r in rows if not re.match(r'^\s*automatic reply\s*:', r['subject'], re.I)}
    labels = set()
    for row in roots or rows:
        label = row['subject_slug']
        # An out-of-office message may have an unresolved parent. Normalize
        # its naming prefix only when the remaining label already exists in
        # this collection. This never creates a historical relationship.
        if (re.match(r'^\s*automatic reply\s*:', row['subject'], re.I)
                and label.startswith('AutomaticReply')
                and label[len('AutomaticReply'):] in ordinary):
            label = label[len('AutomaticReply'):]
        labels.add(label)
    return next(iter(labels)) if len(labels) == 1 else 'MultipleSubjects'


def master_name(rows: list[dict], subject: str) -> str:
    """Construct the portable dated master filename from source dates and a validated label."""
    if not re.fullmatch(r'[A-Za-z0-9-]{1,120}', subject):
        raise ValueError('Unsafe master subject label')
    return f'{latest_date(rows)}_{subject}_FullCorrespondence.pdf'


def master_subject(rows: list[dict]) -> str:
    """Apply an explicit collection title or derive the normalized subject from chain roots."""
    if config.MASTER_SUBJECT_OVERRIDE is None:
        return chain_subject(rows)
    msg = Message()
    msg['Subject'] = config.MASTER_SUBJECT_OVERRIDE
    return subject_slug(msg)
