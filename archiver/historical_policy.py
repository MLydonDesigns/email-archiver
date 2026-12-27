# SPDX-License-Identifier: AGPL-3.0-only
"""Conservative historical attribution and inert client-markup comparisons.

These helpers supply evidence only; the decision engine owns omission authority.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
import re
from typing import TYPE_CHECKING
import unicodedata
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Comment, Tag
from .models import MessageRow

if TYPE_CHECKING:
    from .relationships import HistoricalAttribution


def authorized_offset(
    attr: HistoricalAttribution, row: MessageRow, offsets: list[int], zone_name: str | None,
) -> bool:
    """Corroborate an authorized local timestamp without guessing DST folds."""
    if not zone_name or attr.timezone_explicit or not attr.sent or attr.sent.tzinfo is not None:
        return False
    try:
        utc = datetime.fromisoformat(row['date_utc'])
        if utc.tzinfo is None:
            return False
        zone = ZoneInfo(zone_name)
        local = utc.astimezone(zone)
        wall = attr.sent
        possibilities: set[timedelta | None] = set()
        for fold in (0, 1):
            aware = wall.replace(tzinfo=zone, fold=fold)
            round_trip = aware.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
            if round_trip == wall:
                possibilities.add(aware.utcoffset())
        offset = local.utcoffset()
        return (offset is not None and len(possibilities) == 1 and offset in possibilities
                and offset.total_seconds() / 60 in offsets)
    except (ValueError, TypeError, KeyError, OverflowError):
        return False


_ADDRESS = r'[^\s<>@;,"()]+@[^\s<>@;,"()]+'
_MAILTO = re.compile(r'(' + _ADDRESS + r')<mailto:([^<>]+)>', re.I)
_ANGLE_ADDRESS = re.compile(r'([^<>]*)<\s*(' + _ADDRESS + r')\s*>')


def _recipient_chunks(value: str) -> list[str] | None:
    """Split Outlook semicolon lists without splitting quoted display names."""
    chunks = []
    start = 0
    quoted = escaped = False
    angle = 0
    for index, character in enumerate(value):
        if escaped:
            escaped = False
            continue
        if quoted and character == '\\':
            escaped = True
            continue
        if character == '"':
            quoted = not quoted
            continue
        if quoted:
            continue
        if character == '<':
            angle += 1
        elif character == '>':
            angle -= 1
        elif character == ';' and angle == 0:
            chunks.append(value[start:index].strip())
            start = index + 1
        if angle not in (0, 1):
            return None
    if quoted or angle or escaped:
        return None
    chunks.append(value[start:].strip())
    return chunks if all(chunks) else None


def historical_recipients(value: str) -> list[tuple[str, str]] | None:
    """Parse historical Outlook recipient fields or reject ambiguous syntax.

    Preserve duplicates and explicit addresses; bare labels remain subject to
    unique source-name matching. Redundant mailto annotations must agree.
    """
    if any(m[1].casefold() != m[2].casefold() for m in _MAILTO.finditer(value)):
        return None
    value = _MAILTO.sub(lambda m: m[1], value).strip()
    if not value:
        return []
    chunks = _recipient_chunks(value)
    if chunks is None:
        return None
    recipients = []
    for chunk in chunks:
        match = _ANGLE_ADDRESS.fullmatch(chunk)
        if match:
            name, address = match[1].strip(), match[2]
            if '@' in name and name.strip('"').casefold() != address.casefold():
                return None
            if any(character in name for character in '<>\r\n'):
                return None
            if name.startswith('"') and name.endswith('"'):
                pairs = getaddresses([chunk])
                if len(pairs) != 1 or pairs[0][1] != address:
                    return None
                name = pairs[0][0]
            elif '"' in name:
                return None
            recipients.append((name, address))
            continue
        if re.fullmatch(_ADDRESS, chunk):
            recipients.append(('', chunk))
            continue
        if len(chunks) > 1 and not any(character in chunk for character in '@<>:"'):
            recipients.append((chunk, ''))
            continue
        # A single ordinary RFC list can contain multiple angle addresses.
        if len(chunks) == 1:
            pairs = getaddresses([chunk])
            if pairs and all(re.fullmatch(_ADDRESS, address) for _, address in pairs):
                return pairs
            if not any(character in chunk for character in '@<>:";'):
                return [(chunk, '')]
        return None
    return recipients


# Deliberately exact declarations: conditional content outside these shapes
# remains subject to the original presentation safeguards.
_INERT_OFFICE_DEFAULTS = {
    '[if!mso]><style>v\\:*{behavior:url(#default#VML);}o\\:*{behavior:url(#default#VML);}'
    'w\\:*{behavior:url(#default#VML);}.shape{behavior:url(#default#VML);}</style><![endif]',
    '[ifgtemso9]><xml><o:shapedefaultsv:ext="edit"spidmax="1026"/></xml><![endif]',
    '[ifgtemso9]><xml><o:shapelayoutv:ext="edit"><o:idmapv:ext="edit"data="1"/>'
    '</o:shapelayout></xml><![endif]',
}


def benign_office_comments(soup: BeautifulSoup) -> bool:
    """Recognize only inert Office document-default comments in the head."""
    comments = [comment for comment in soup.find_all(string=lambda x: isinstance(x, Comment))
                if re.search(r'\[if\b', str(comment), re.I)]
    if not comments:
        return False
    for tag in soup.find_all(True):
        if ((tag.name.startswith(('v:', 'w:', 'o:')) and tag.name != 'o:p')
                or 'shape' in tag.get('class', [])):
            return False
    return all(comment.find_parent('head') is not None
               and re.sub(r'\s+', '', str(comment)) in _INERT_OFFICE_DEFAULTS for comment in comments)


_DIRECTION_CSS = re.compile(r'\b(?:direction|unicode-bidi)\s*:', re.I)
_BIDI_CLASSES = {'LRE', 'RLE', 'LRO', 'RLO', 'PDF', 'LRI', 'RLI', 'FSI', 'PDI', 'R', 'AL', 'AN'}


def benign_direction(tag: Tag) -> bool:
    """Recognize redundant LTR/auto only for a demonstrably LTR document."""
    if str(tag.get('dir', '')).strip().lower() not in ('ltr', 'auto'):
        return False
    root = tag
    while root.parent is not None:
        root = root.parent
    for element in root.find_all(True):
        if element.name in ('bdo', 'bdi') or str(element.get('dir', 'ltr')).strip().lower() not in ('ltr', 'auto'):
            return False
        if _DIRECTION_CSS.search(str(element.get('style', ''))):
            return False
        if element.name == 'style' and _DIRECTION_CSS.search(element.get_text()):
            return False
    text_views = [root.get_text(), *(str(element.get('alt', '')) for element in root.find_all('img'))]
    for text in text_views:
        if any(unicodedata.bidirectional(character) in _BIDI_CLASSES or character in '\u200e\u200f\u061c'
               for character in text):
            return False
    return True
