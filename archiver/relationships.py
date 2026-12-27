# SPDX-License-Identifier: AGPL-3.0-only
"""Resolve message relationships and historical author/date attribution conservatively."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from email.utils import getaddresses, parsedate_to_datetime
from functools import lru_cache
from zoneinfo import ZoneInfo
from zoneinfo import available_timezones
import re
import unicodedata

from . import config
from .historical_policy import authorized_offset, historical_recipients
from .models import MessageRow

def build_relationship_graph(rows: list[MessageRow]) -> None:
    """Resolve only unique IDs; mark cycles and ambiguous edges as unsafe."""
    by_id = {}
    for row in rows:
        if row['message_id']:
            by_id.setdefault(row['message_id'], []).append(row)
    for row in rows:
        ids = row['reply_ids'] or row['references'][-1:]
        matches = by_id.get(ids[-1], []) if len(ids) == 1 else []
        parent = matches[0] if len(matches) == 1 and matches[0] is not row else None
        row['parent_id'] = parent['message_id'] if parent else None
        row['parent_sequence'] = parent['sequence'] if parent else None
        row['graph_uncertain'] = bool(ids and parent is None) or bool(row['message_id'] and len(by_id[row['message_id']]) != 1)
        if row['graph_uncertain']:
            row['warnings'].append('Relationship missing, malformed, duplicated, or ambiguous; history retained.')
    for row in rows:
        seen, node = set(), row
        while node and node.get('parent_id'):
            key = node['message_id']
            if key in seen:
                for member in rows:
                    if member['message_id'] in seen:
                        member['graph_uncertain'] = True
                        member['warnings'].append('Cycle in correspondence relationships; automatic omission disabled.')
                break
            seen.add(key)
            hits = by_id.get(node['parent_id'], [])
            node = hits[0] if len(hits) == 1 else None


def ancestor_rows(row: MessageRow, rows: list[MessageRow]) -> list[MessageRow]:
    """Follow unique parent links and stop at missing, cyclic or ambiguous evidence."""
    result, seen, node = [], set(), row
    while node.get('parent_id') and not node.get('graph_uncertain'):
        hits = [r for r in rows if r['message_id'] == node['parent_id']]
        if len(hits) != 1 or hits[0]['message_id'] in seen or hits[0].get('graph_uncertain'):
            break
        if len(result) >= config.MAX_HISTORY:
            row['warnings'].append('Ancestor traversal reached configured limit')
            break
        node = hits[0]
        seen.add(node['message_id'])
        result.append(node)
    return result


@dataclass(frozen=True)
class HistoricalAttribution:
    """Fields parsed from a quoted header, including the original displayed timestamp."""
    kind: str
    sender_name: str | None
    sender_address: str | None
    sent: datetime | None
    timestamp_precision: str | None
    timezone_explicit: bool
    subject: str | None
    recipients: str | None
    cc: str | None
    raw: str
    timestamp_text: str
    issue: str = ''


FIELD = re.compile(r'^\s*\*?(From|Sent|Date|To|Cc|Bcc|Subject)\*?\s*:\*?\s*(.*)$', re.I)


PREFIX = re.compile(r'^[ \t]*(?:>[ \t]?)+')


TIME = re.compile(r'\b\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?(?:\s*(?:[+-]\d{2}:?\d{2}|UTC|GMT|[ECMP][SD]T))?\b', re.I)


def folded(value: str) -> str:
    """Normalize Unicode and presentation whitespace while retaining case and punctuation."""
    return ' '.join(unicodedata.normalize('NFC', value).split())


def parse_stamp(value: str) -> datetime | None:
    """Client wall times stay naive unless an offset was actually supplied."""
    value = folded(value).replace(' at ', ' ').strip(' ,')
    if not TIME.search(value) or not re.search(r'\b\d{4}\b', value):
        return None
    # Ambiguous numeric dates require a configured interpretation.
    if re.search(r'\b\d{1,2}/\d{1,2}/\d{4}\b', value) and not config.NUMERIC_DATE_ORDER:
        return None
    try:
        from dateutil.parser import parse
        from dateutil.parser import UnknownTimezoneWarning
        import warnings
        zones = {'UTC': 0, 'GMT': 0, **{z: offset * 3600 for z, offset in
                 zip(('EST', 'EDT', 'CST', 'CDT', 'MST', 'MDT', 'PST', 'PDT'), (-5, -4, -6, -5, -7, -6, -8, -7))}}
        with warnings.catch_warnings():
            warnings.simplefilter('error', UnknownTimezoneWarning)
            result = parse(value, dayfirst=config.NUMERIC_DATE_ORDER == 'DMY', tzinfos=zones,
                           default=datetime(1, 1, 1))
        return result.replace(tzinfo=None) if value.endswith('-0000') else result
    except (ValueError, OverflowError, UnknownTimezoneWarning):
        return None


def parse_historical_attribution(raw: str) -> HistoricalAttribution:
    """Separate sender, recipients and time from Outlook fields or a citation line."""
    lines = [folded(PREFIX.sub('', line)) for line in raw.splitlines()]
    fields = {}
    last = issue = ''
    for line in lines:
        match = FIELD.fullmatch(line)
        if match:
            last = match[1].lower()
            if last in fields:
                issue = 'Repeated attribution field'
            fields[last] = match[2]
        elif last and line:
            fields[last] += ' ' + line
    sender = fields.get('from', '')
    stamp = fields.get('sent') or fields.get('date', '')
    kind = 'outlook' if sender else 'citation'
    if not sender:
        cite = re.fullmatch(r'On (.+?) wrote:', folded(' '.join(lines)), re.I)
        if cite:
            part = cite[1]
            tm = TIME.search(part)
            if tm:
                stamp, sender = part[:tm.end()], part[tm.end():].lstrip(', ')
            elif ',' in part:
                stamp, sender = part.split(',', 1)
            else:
                sender = part
    sender = re.sub(r'([^\s<>]+@[^\s<>]+)<mailto:\1>', r'\1', sender.strip(), flags=re.I)
    match = re.fullmatch(r'([^<>]*)<\s*([^<>\s]+@[^<>\s]+)\s*>', sender)
    if match:
        name, addr = match.groups()
    elif re.fullmatch(r'[^<>\s]+@[^<>\s]+', sender):
        name, addr = '', sender
    else:
        name, addr = sender, ''
    when = parse_stamp(stamp)
    if stamp and not when and (kind == 'outlook' or re.search(r'\d', stamp)):
        issue = 'Unrecognized or ambiguous historical date'
    precision = ('second' if re.search(r':\d\d:\d\d', stamp) else 'minute') if when else None
    return HistoricalAttribution(kind, name.strip(' "') or None, addr or None, when, precision,
                                 bool(when and when.tzinfo), fields.get('subject'), fields.get('to'),
                                 fields.get('cc'), raw, stamp, issue)


def attribution_matches(attribution: HistoricalAttribution | str, row: MessageRow) -> bool:
    """Match only the quoted author against the archived From field."""
    if isinstance(attribution, str):
        attribution = parse_historical_attribution(attribution)
    values = getaddresses([row['from']])
    if len(values) != 1:
        return False
    name, address = values[0]
    if attribution.sender_address:
        return attribution.sender_address.casefold() == address.casefold()
    def ordered(value):
        """Normalize recipient fields while retaining their order and address identity."""
        parts = folded(value).casefold().split(',')
        return ' '.join(x.strip() for x in reversed(parts)) if len(parts) == 2 else ' '.join(parts)
    return bool(name and attribution.sender_name and ordered(name) == ordered(attribution.sender_name))


@lru_cache(maxsize=1)
def _zones() -> tuple[ZoneInfo, ...]:
    """Cache the installed civil time zones used to test timestamps without offsets."""
    return tuple(ZoneInfo(k) for k in sorted(available_timezones()) if not k.startswith('right/'))


@lru_cache(maxsize=2048)
def legal_offsets(utc: datetime) -> frozenset[int]:
    """Consider all recorded civil zones at the source instant, including DST."""
    return frozenset(int(utc.astimezone(z).utcoffset().total_seconds()) for z in _zones())


def possible_offsets(attr: HistoricalAttribution, row: MessageRow) -> list[int]:
    """Return feasible minutes east of UTC, including client minute rounding."""
    try:
        candidate = datetime.fromisoformat(row.get('date_utc') or '')
    except ValueError:
        return []
    if not candidate.tzinfo or not attr.sent:
        return []
    utc = candidate.astimezone(timezone.utc).replace(tzinfo=None)
    times = [utc]
    if attr.timestamp_precision == 'minute':
        # Some clients truncate the displayed time. Others round to the
        # nearest minute, possibly crossing midnight or a month boundary.
        times = [utc.replace(second=0, microsecond=0)]
        if utc.second >= 30:
            times.append(times[0] + timedelta(minutes=1))
    delta = [(attr.sent.replace(tzinfo=None) - x).total_seconds() for x in times]
    if attr.timezone_explicit:
        exact = attr.sent.utcoffset().total_seconds()
        return [int(exact / 60)] if exact in delta else []
    offsets = legal_offsets(candidate.astimezone(timezone.utc))
    return [int(x / 60) for x in delta if x in offsets]


def topic(value: str) -> str:
    """Remove conventional reply and external-mail prefixes for subject comparison."""
    return re.sub(r'^(?:(?:re(?:\[\d+\])?|fwd?)\s*:\s*|\[(?:ext|external)\]\s*)+',
                  '', folded(value), flags=re.I)


def resolve_attribution(attr: HistoricalAttribution, candidates: list[MessageRow]) -> tuple[MessageRow | None, str]:
    """Identify an ancestor; a corroborated changed field is a separate issue."""
    if attr.issue:
        return None, attr.issue
    def subject_matches(p):
        """Require topic agreement when historical subject evidence is available."""
        return bool(attr.subject and p.get('subject') and topic(p['subject']) == topic(attr.subject))
    def time_matches(p):
        """Require compatible historical dates before resolving an attribution."""
        return bool(attr.sent and possible_offsets(attr, p))
    sender_matches = [p for p in candidates if attribution_matches(attr, p)]
    matches = [p for p in sender_matches if (not attr.subject or subject_matches(p))
               and (not attr.sent or time_matches(p))]
    if len(matches) == 1:
        evidence = 'explicit timestamp' if attr.timezone_explicit else 'possible timezone offsets'
        return matches[0], 'Unique graph ancestor by sender' + (' and ' + evidence if attr.sent else '')
    # Identification can survive one changed field if the graph and the other
    # fields identify a single record. Equivalence checks will still block cuts.
    corroborated = [p for p in candidates if sum((attribution_matches(attr, p),
                                                  subject_matches(p), time_matches(p))) >= 2]
    if not matches and len(corroborated) == 1:
        return corroborated[0], 'Unique graph ancestor with corroborated but conflicting attribution'
    if not sender_matches:
        return None, 'No unique graph ancestor with this From identity'
    if not matches:
        return None, 'Quoted subject or displayed time conflicts with archived sender records'
    return None, 'Ambiguous sender/time among sequences ' + ', '.join(p['sequence'] for p in matches)


def attribution_difference(attr: HistoricalAttribution, row: MessageRow) -> str:
    """Return a conservative reason when a supplied historical field differs.

    Graph resolution establishes identity first. Missing client fields are
    allowed; supplied recipient lists must match the original address set.
    An addressless recipient label is only accepted when uniquely identifiable
    by the original display name. Bcc is checked when explicitly represented.
    """
    def names(value):
        """Normalize display-name evidence independently of email addresses."""
        parts = folded(value).casefold().strip('"').split(',')
        return ' '.join(p.strip() for p in reversed(parts)) if len(parts) == 2 else ' '.join(parts)

    if not attribution_matches(attr, row):
        return 'Historical sender differs from source'
    if attr.sender_name and attr.sender_address:
        original_name, _ = getaddresses([row['from']])[0]
        if original_name and names(attr.sender_name) != names(original_name):
            return 'Historical sender display name differs from source'
    if attr.timestamp_text:
        offsets = possible_offsets(attr, row)
        if not offsets:
            return 'Historical timestamp differs or cannot be corroborated'
        if not attr.timezone_explicit:
            # A hypothetical civil timezone is useful for identification but
            # cannot on its own justify removing a changed wall time. The
            # original Date header supplies an actual known offset.
            try:
                original = parsedate_to_datetime(row['date_original'])
                offset = original.utcoffset()
            except (ValueError, TypeError, OverflowError):
                offset = None
            if (offset is None or offset.total_seconds() / 60 not in offsets) and not (
                config.HISTORICAL_EQUIVALENCE_POLICY == 'outlook-v1'
                and authorized_offset(attr, row, offsets, config.HISTORICAL_TIMEZONE)
            ):
                return 'Historical wall time requires an unrecorded timezone interpretation'
    if attr.subject is not None and topic(attr.subject) != topic(row['subject']):
        return 'Historical subject differs from source'
    for header, quoted in (('To', attr.recipients), ('Cc', attr.cc)):
        if quoted is None:
            continue
        original = getaddresses([str(v) for v in row['msg'].get_all(header, [])])
        # Outlook uses semicolons between recipients; email.getaddresses uses
        # RFC address lists. Normalize separators outside display-name quotes.
        if config.HISTORICAL_EQUIVALENCE_POLICY == 'outlook-v1':
            displayed = historical_recipients(quoted)
            if displayed is None:
                return f'Historical {header} recipients cannot be parsed unambiguously'
        else:
            displayed = getaddresses([re.sub(r';(?=(?:[^"]*"[^"]*")*[^"]*$)', ',', quoted)])
        original_names = {address.casefold(): name for name, address in original if address}
        remaining = set(original_names)
        if config.HISTORICAL_EQUIVALENCE_POLICY == 'outlook-v1' and len(original_names) != len(original):
            return f'Historical {header} source recipients contain duplicate or missing addresses'
        if any(not address or '@' not in address for _, address in original):
            return f'Historical {header} source recipients cannot be corroborated'
        for name, address in displayed:
            candidate = address.casefold()
            if candidate in remaining and name and original_names[candidate] and names(name) != names(original_names[candidate]):
                return f'Historical {header} recipient display name differs from source'
            if candidate not in remaining:
                # A supplied but different explicit address cannot be rescued
                # by a matching display name. Only an addressless label can.
                if '@' in address:
                    return f'Historical {header} recipient address differs from source'
                # An addressless Outlook recipient may be a full display name.
                label = name or address
                hits = {a.casefold() for n, a in original if n and names(n) == names(label)}
                if len(hits) != 1 or not hits <= remaining:
                    return f'Historical {header} recipients differ or cannot be corroborated'
                candidate = hits.pop()
            remaining.remove(candidate)
        if remaining or (quoted.strip() and not displayed):
            return f'Historical {header} recipients differ or cannot be corroborated'
    # Bcc is parsed from raw attribution but is not normally displayed by clients.
    if re.search(r'(?im)^\s*(?:>\s*)?\*?Bcc\*?\s*:', attr.raw):
        return 'Historical Bcc attribution requires review'
    return ''
