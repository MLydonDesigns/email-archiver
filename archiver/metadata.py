# SPDX-License-Identifier: AGPL-3.0-only
"""Date interpretation, sender and subject naming, and chronology diagnostics."""
from __future__ import annotations

from datetime import datetime, timezone
from email.message import Message
from .models import FilenameMetadata, MessageRow
from email.utils import parsedate_to_datetime
import re
import unicodedata

from . import config

def get_date(msg: Message) -> datetime | None:
    """Return an unambiguous, timezone-aware Date header in UTC or leave it unknown."""
    try:
        # Parse the raw header to avoid silently repairing a malformed date.
        dates = [v for k, v in msg.raw_items() if k.lower() == 'date']
        if len(dates) != 1:
            return None
        d = parsedate_to_datetime(dates[0])
        return d.astimezone(timezone.utc) if d.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def header_value(msg: Message, name: str) -> str:
    """Join duplicate field values and keep the original spelling of source dates."""
    if name.lower() == 'date':
        return ' | '.join(v for k, v in msg.raw_items() if k.lower() == 'date')
    return ' | '.join(str(v) for v in msg.get_all(name, []))


def ascii_text(value: object) -> str:
    """Remove combining marks and unsupported characters for filename construction."""
    return unicodedata.normalize('NFKD', str(value)).encode('ascii', 'ignore').decode('ascii')


def slugify(value: object, limit: int | None = None) -> str:
    """UpperCamelCase, keeping recognized acronyms and existing internal capitals."""
    if limit is None:
        limit = config.SENDER_SLUG_MAX
    value = str(value).replace("’", "'").replace("'", "")
    words = re.findall(r'[A-Za-z0-9]+', ascii_text(value))
    result = []
    for word in words:
        if word.upper() in config.ACRONYMS:
            result.append(word.upper())
        elif word.isupper() and len(word) > 1:
            result.append(word.title())
        else:
            result.append(word[:1].upper() + word[1:])
    return ''.join(result)[:limit]


def personal_name_slug(display_name: str) -> tuple[str, str, str | None]:
    """Conservative Western-name heuristic; returns label and audit basis."""
    name = re.sub(r'\s+', ' ', display_name).strip()
    # Honor common organizational names without reversing their word order.
    if re.search(r'\b(?:union|committee|office|department|team|staff|support|administration|university|council|association|group|board|services|center|centre|inc|llc|mailing list|no[ -]?reply)\b', name, re.I):
        return slugify(name), 'organizational display name; original order', None
    suffix_re = r'(?i)\s*,?\s+((?:jr|sr|ii|iii|iv|ph\.?d|m\.?d|esq)\.?)$'
    suffixes = []
    while (m := re.search(suffix_re, name)):
        suffixes.insert(0, m.group(1))
        name = name[:m.start()].rstrip(' ,')
    if ',' in name:
        parts = [x.strip() for x in name.split(',')]
        if len(parts) == 2 and all(parts):
            return slugify(' '.join(parts + suffixes)), 'comma-form display name; LastFirst', None
        return slugify(display_name), 'ambiguous display name; original order', 'Ambiguous comma-form sender name; original order retained. Consider an explicit alias.'
    words = name.split()
    if len(words) < 2:
        return slugify(' '.join(words + suffixes)), 'single-token display name', None
    # Keep common surname particles attached to the final surname token.
    start = len(words) - 1
    particles = {'da', 'de', 'del', 'della', 'di', 'du', 'la', 'le', 'van', 'von', 'der', 'den', 'dos', 'das', 'bin', 'al', 'ten', 'ter'}
    while start > 1 and words[start - 1].casefold() in particles:
        start -= 1
    label = slugify(' '.join(words[start:] + words[:start] + suffixes))
    return label, 'display name; LastFirst heuristic', 'Sender name reordered using a heuristic; verify surname or configure an alias if necessary.'


def subject_slug(msg: Message) -> str:
    """Strip configured conversation prefixes and retain meaningful numeric ranges."""
    subject = header_value(msg, 'Subject').strip()
    prefixes = []
    if config.STRIP_REPLY_PREFIXES:
        prefixes.append(r're(?:\[\d+\])?')
    if config.STRIP_FORWARD_PREFIXES:
        prefixes.append(r'fw(?:d)?')
    if prefixes:
        subject = re.sub(r'^(?:\s*(?:(?:' + '|'.join(prefixes) + r')\s*:|\[(?:EXT|EXTERNAL)\])\s*)+', '', subject, flags=re.I)
    # Keep year ranges readable while using UpperCamelCase elsewhere.
    pieces = re.split(r'(?<=\d)[-–—](?=\d)', subject)
    label = '-'.join(slugify(piece, max(len(piece) * 2, config.SUBJECT_SLUG_MAX)) for piece in pieces)
    return label[:config.SUBJECT_SLUG_MAX].rstrip('-') or ('UnslugifiableSubject' if subject.strip() else 'NoSubject')


def filename_metadata(msg: Message, seq: str) -> FilenameMetadata:
    """UTC date and time from Date header; never filesystem times. Aliases override heuristics."""
    warnings = []
    date = get_date(msg)
    date_label = date.strftime('%Y-%m-%d') if date else 'UnknownDate'
    time_label = date.strftime('%H-%M-%SZ') if date else 'UnknownTime'
    if date is None:
        warnings.append('Date missing, ambiguous or timezone unknown; filename sorts after dated records.')
    sender_label, sender_address, sender_basis, applied_alias = 'UnknownSender', None, None, None
    aliases = {key.casefold(): value for key, value in config.SENDER_ALIASES.items()}
    for header in ('From', 'Sender'):
        fields = msg.get_all(header, [])
        if not fields:
            continue
        if len(fields) != 1 or getattr(fields[0], 'defects', ()):
            warnings.append(f'{header} header malformed or repeated; not used for filename.')
            continue
        addresses = getattr(fields[0], 'addresses', ())
        if len(addresses) != 1:
            if len(addresses) > 1:
                sender_label = 'MultipleSenders'
                warnings.append(f'{header} has multiple addresses; no arbitrary sender selected.')
                break
            continue
        address = addresses[0]
        sender_address = address.addr_spec
        alias = aliases.get(sender_address.casefold())
        if alias is not None:
            if not re.fullmatch(r'[A-Za-z0-9]+', alias) or len(alias) > config.SENDER_SLUG_MAX:
                raise ValueError(f'Invalid filename alias for {sender_address}: {alias!r}')
            sender_label, sender_basis, applied_alias = alias, header + ' explicit address alias', alias
        else:
            name_slug, basis, warning = personal_name_slug(address.display_name)
            address_slug = slugify(sender_address) if address.username and address.domain else ''
            if name_slug:
                sender_label, sender_basis = name_slug, header + ' ' + basis
                if warning:
                    warnings.append(warning)
            elif address_slug:
                sender_label, sender_basis = address_slug, header + ' address fallback'
            else:
                continue
        if header == 'Sender':
            warnings.append('Filename sender derived from Sender because From was unavailable or malformed.')
        break
    if sender_label == 'UnknownSender':
        warnings.append('No usable sender name or address; filename uses UnknownSender.')
    subject_label = subject_slug(msg)
    if subject_label == 'UnslugifiableSubject':
        warnings.append('Subject cannot be represented in ASCII; original subject retained in archive metadata.')
    name = config.FILENAME_TEMPLATE.format(date=date_label, time=time_label, subject=subject_label, sender=sender_label, sequence=seq)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', name) or len(name) > 180:
        raise ValueError(f'Unsafe or overlong filename stem: {name!r}')
    return {'slug': name, 'filename_date': date_label, 'filename_time': time_label, 'subject_slug': subject_label,
            'sender_slug': sender_label, 'sender_slug_basis': sender_basis,
            'sender_address': sender_address, 'applied_sender_alias': applied_alias,
            'naming_warnings': warnings}


def check_order(rows: list[MessageRow]) -> list[str]:
    """Check source order, duplicates and relationship dates before allowing omissions."""
    warnings = []
    by_id = {}
    for r in rows:
        if r['message_id']:
            by_id.setdefault(r['message_id'], []).append(r)
    by_hash = {}
    for r in rows:
        seq = r['sequence']
        if not r['date_utc']:
            r['warnings'].append('Date missing, ambiguous, or lacks a reliable timezone; sequence not independently verified.')
        if not r['message_id']:
            r['warnings'].append('Missing or ambiguous Message-ID.')
        elif len(by_id[r['message_id']]) > 1:
            r['warnings'].append('Duplicate Message-ID in input collection.')
            r['matchable'] = False
        for rid in set(r['reply_ids'] + r['references']):
            matches = by_id.get(rid, [])
            if not matches:
                r['warnings'].append('Referenced Message-ID absent from collection: ' + rid)
            elif len(matches) != 1:
                r['warnings'].append('Referenced Message-ID ambiguous: ' + rid)
            elif int(matches[0]['sequence']) >= int(seq):
                # A previously missing parent can arrive in a later import. Its
                # stable archive number then follows the reply, even though its
                # actual send time must precede it.
                parent = matches[0]
                if not (parent.get('auto_numbered') and parent['date_utc'] and r['date_utc']
                        and parent['date_utc'] < r['date_utc']):
                    r['warnings'].append('Referenced message is not earlier in assigned sequence: ' + rid)
                    r['matchable'] = False
        by_hash.setdefault(r['sha256'], []).append(r)
    for group in by_hash.values():
        if len(group) > 1:
            for r in group:
                r['warnings'].append('Identical source bytes also appear in sequence(s): ' + ', '.join(x['sequence'] for x in group if x is not r))
                r['matchable'] = False
    last_dated = None
    for i, r in enumerate(rows):
        if i and int(r['sequence']) != int(rows[i - 1]['sequence']) + 1:
            warnings.append(f'Sequence gap between {rows[i-1]["sequence"]} and {r["sequence"]}.')
        if r['date_utc']:
            if last_dated and r['date_utc'] < last_dated['date_utc']:
                r['warnings'].append('Timestamp is earlier than preceding sequence ' + last_dated['sequence'] + '; stable sequence order differs from chronological order.')
                if not r.get('auto_numbered'):
                    r['matchable'] = False
            last_dated = r
    dated = [r for r in rows if r['date_utc']]
    chronological = sorted(dated, key=lambda r: (r['date_utc'], int(r['sequence'])))
    alphabetical = sorted(dated, key=lambda r: r['slug'].casefold())
    if [r['sequence'] for r in alphabetical] != [r['sequence'] for r in chronological]:
        warnings.append('Alphabetical filenames differ from chronological order; consult the chronological index.')
    return warnings
