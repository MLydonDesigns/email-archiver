# SPDX-License-Identifier: AGPL-3.0-only
"""Prepare historical decisions and transient documentary inputs for rendering."""
from pathlib import Path

from bs4 import BeautifulSoup

from . import config
from .common import progress
from .decisions import evaluate_message_segments
from .evidence import prepare
from .html import presentation_issue, signature_resources, style_map
from .layout import RETAINED_FOLDER
from .models import MessageRow
from .relationships import build_relationship_graph
from .review import review_retained


def save_retained_views(root: Path, row: MessageRow, plain: str, rich: str | None) -> None:
    """Write the exact decoded views in private scratch, never in final output."""
    retained = root / RETAINED_FOLDER
    retained.mkdir(parents=True, exist_ok=True)
    for kind, value, suffix in (('plain', plain, '.txt'), ('html', rich, '.html')):
        row['_retained_' + kind + '_path'] = None
        if value is not None:
            path = retained / (row['slug'] + suffix)
            path.write_bytes(value.encode('utf8'))
            row['_retained_' + kind + '_path'] = path.relative_to(root).as_posix()


def _record_presentation_findings(row: MessageRow) -> None:
    """Keep conservative HTML and signature review evidence before projection."""
    signature_items, _ = signature_resources(row)
    row['signature_images'] = [{'mime_path': x['mime_path'], 'sha256': x['sha256'],
                                'filename': x['filename'], 'reading_mode': config.SIGNATURE_IMAGE_MODE}
                               for x in signature_items]
    rich = row['_retained'].html
    if not rich:
        return
    soup = BeautifulSoup(rich, 'html.parser')
    styles = style_map(soup)
    warnings = set(styles[None])
    for tag in soup.find_all(True):
        issue = presentation_issue(tag, styles[id(tag)])
        if issue:
            warnings.add(issue)
        if tag.name in {'td', 'th'} and (tag.get('rowspan') or tag.get('colspan')):
            warnings.add('Table cell spans retained in source; simplified table rendering requires review')
    row['warnings'].extend(sorted(warnings))


def prepare_documents(root: Path, rows: list[MessageRow], *, omit_verified_quotes: bool) -> None:
    """Resolve history, evaluate cuts, and persist scratch views in chronology order.

    The relationship graph and comparison evidence require the full collection.
    All original bytes have already been preserved when this function runs.
    """
    build_relationship_graph(rows)
    for row in progress(rows, desc='Interpreting MIME alternatives', unit='email'):
        prepare(row, rows)
    by_id = {}
    for row in rows:
        if row['message_id']:
            by_id.setdefault(row['message_id'], []).append(row['sequence'])
    for row in progress(rows, desc='Evaluating historical quotations', unit='email'):
        row['reply_sequences'] = sorted({by_id[x][0] for x in row['reply_ids'] if len(by_id.get(x, [])) == 1}, key=int)
        applied, _ = evaluate_message_segments(row, rows, enabled=omit_verified_quotes)
        row['omitted_quote'] = bool(applied)
        row['matched_sequence'] = applied[0]['matched_sequence'] if applied else None
        save_retained_views(root, row, row['reading_body'], row['_retained'].html)
        _record_presentation_findings(row)
    rows.sort(key=lambda row: (row['date_utc'] is None, row['date_utc'] or '', int(row['sequence'])))
    for i, row in enumerate(rows):
        row['warnings'].extend(review_retained(row, rows[:i]))
