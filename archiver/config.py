# SPDX-License-Identifier: AGPL-3.0-only
"""User-editable settings and fixed archive compatibility contracts.

Edit this module for ordinary operation. Keep private address-to-alias
mappings in the optional, ignored local_config.json beside the entry point.
Settings are read by the implementation modules; change them before a build.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

# Collection and execution ----------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
INPUT_DIR = BASE_DIR / "emails"
OUTPUT_DIR = INPUT_DIR / "outputs"  # Required location; predecessors become outputs-0001, etc.
VERIFY_EXISTING: Path | str | None = None  # Set to an archive root for verification only.
RECURSIVE = False  # Include subfolders, excluding archives and staging directories.
REBUILD_UNCHANGED = False  # Force regeneration; also authorizes changes for compatibility.
AUTHORIZE_CONFIG_REBUILD = False  # Allow a rebuild when output settings change or are unknown.

# Rendering ------------------------------------------------------------------
MODE = "both"  # Typst uses both-mode preservation and publishes only the master. Other modes are legacy.
RENDERER = "xelatex"  # Explicit opt-in to typst during integration qualification.
TYPST_FONT_DIR: str | None = None  # None uses packaged fonts; optional reviewed font-directory override.
COMPILE_PDFS = True  # False keeps editable TeX; no rendered PDF validation.
CREATE_MASTER_PDF = True  # Effective only with compiled reading copies.
SHOW_PROGRESS = True
SHOW_READING_REVIEW_FLAGS = False  # Technical flags remain in the audit regardless.

SEQUENCE_WIDTH = 2
# Reading-copy policy --------------------------------------------------------
OMIT_VERIFIED_QUOTES = True  # False retains history; original bytes are always retained.
SIGNATURE_IMAGE_MODE = "list"  # hide, list (placeholder/inventory), render (local PNG/JPEG).
SIGNATURE_IMAGE_ALT_TEXTS: set[str] = set()  # Reviewed labels only.
SIGNATURE_IMAGE_SHA256: set[str] = set()  # Reviewed payload digests only.
# Preservation overrides manual omission. Use exact identifiers from the audit.
PRESERVE_MESSAGE_IDS: set[str] = set()
PRESERVE_SOURCE_SHA256: set[str] = set()
PRESERVE_SEGMENTS: set[str] = set()
MANUAL_OMIT_SEGMENTS: set[str] = set()  # Cannot override blocking safeguards.
MANUAL_OMIT_AUTHORIZATIONS: dict[str, dict[str, str]] = {}  # Optional reviewer/date/reason per ID.
NUMERIC_DATE_ORDER: str | None = None  # MDY/DMY only when localized dates are known.
HISTORICAL_EQUIVALENCE_POLICY = "legacy"  # Opt in to outlook-v1 after collection review.
HISTORICAL_TIMEZONE: str | None = None  # Explicit IANA zone for naive historical dates only.

# Advanced naming policy -----------------------------------------------------
# Existing sequence IDs come from the previous manifest, regardless of names.
SEQUENCE_PATTERN = r"(?:^|_)(\d+)$"  # First capture group is the initial sequence.
SEQUENCE_WIDTH = 2  # 2–8; choose 3 or 4 for a new growing collection.
FILENAME_TEMPLATE = "{date}_Seq-{sequence}_Sub-{subject}_From-{sender}"
MASTER_FILENAME_TEMPLATE = "Updated-{date}_Sub-{subject}_FullCorrespondence.pdf"  # Legacy XeLaTeX only.
MASTER_SUBJECT_OVERRIDE: str | None = None
SUBJECT_SLUG_MAX = 80  # Maximum characters in the subject component.
SENDER_SLUG_MAX = 48  # Maximum characters in the sender component.
SENDER_ALIASES: dict[str, str] = {}  # Private mappings are loaded below.
STRIP_REPLY_PREFIXES = True
STRIP_FORWARD_PREFIXES = True
# Generic defaults; add collection-specific spellings in local_config.json.
ACRONYMS = {
    "RFI", "HR", "FAQ", "PDF", "MOU", "MOA",
}

# Advanced resource limits ---------------------------------------------------
COMPILE_TIMEOUT_SECONDS = 180  # Per XeLaTeX pass, in seconds.
MAX_SOURCE_BYTES = 128 * 1024 * 1024  # Per original EML file, in bytes.
MAX_DOM_DEPTH = 120  # Maximum number of HTML ancestors.
MAX_DOM_NODES = 150000  # Maximum parsed HTML descendants.
MAX_HISTORY = 256  # Maximum historical segments / ancestor traversal.

# Compatibility contracts: do not edit ---------------------------------------
CONVERTER_VERSION = "0.0.0"
ARCHIVE_VERSION = "8.0"
LAYOUT_VERSION = 2  # Legacy XeLaTeX layout.
TYPST_LAYOUT_VERSION = 3  # Versioned native rendering contracts.
RAW_DIR = "00 – Raw EML Files"
INDIVIDUAL_DIR = "01 - Individual Emails"
SUPPORT_DIR = "02 - Archive Support"


# Explicit provenance and compatibility surface; keep this with the settings.
_SETTING_NAMES = frozenset({
    'ACRONYMS',
    'AUTHORIZE_CONFIG_REBUILD',
    'ARCHIVE_VERSION',
    'BASE_DIR',
    'COMPILE_PDFS',
    'RENDERER',
    'TYPST_FONT_DIR',
    'TYPST_LAYOUT_VERSION',
    'CONVERTER_VERSION',
    'COMPILE_TIMEOUT_SECONDS',
    'CREATE_MASTER_PDF',
    'FILENAME_TEMPLATE',
    'INDIVIDUAL_DIR',
    'INPUT_DIR',
    'LAYOUT_VERSION',
    'MANUAL_OMIT_SEGMENTS',
    'MANUAL_OMIT_AUTHORIZATIONS',
    'MASTER_FILENAME_TEMPLATE',
    'MASTER_SUBJECT_OVERRIDE',
    'MAX_DOM_DEPTH',
    'MAX_DOM_NODES',
    'MAX_HISTORY',
    'MAX_SOURCE_BYTES',
    'MODE',
    'NUMERIC_DATE_ORDER',
    'HISTORICAL_EQUIVALENCE_POLICY',
    'HISTORICAL_TIMEZONE',
    'OMIT_VERIFIED_QUOTES',
    'OUTPUT_DIR',
    'PRESERVE_MESSAGE_IDS',
    'PRESERVE_SEGMENTS',
    'PRESERVE_SOURCE_SHA256',
    'RAW_DIR',
    'REBUILD_UNCHANGED',
    'RECURSIVE',
    'SENDER_ALIASES',
    'SENDER_SLUG_MAX',
    'SEQUENCE_PATTERN',
    'SEQUENCE_WIDTH',
    'SHOW_PROGRESS',
    'SHOW_READING_REVIEW_FLAGS',
    'SIGNATURE_IMAGE_ALT_TEXTS',
    'SIGNATURE_IMAGE_MODE',
    'SIGNATURE_IMAGE_SHA256',
    'STRIP_FORWARD_PREFIXES',
    'STRIP_REPLY_PREFIXES',
    'SUBJECT_SLUG_MAX',
    'SUPPORT_DIR',
    'VERIFY_EXISTING',
})


def _load_private_settings(path: Path) -> dict[str, object]:
    """Read legacy address maps or the explicit, validated private settings object."""
    if not path.exists():
        return {}
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"Cannot read private configuration {path}: {exc}") from exc
    if not isinstance(values, dict):
        raise ValueError("local_config.json must contain an object mapping email addresses to aliases or named settings.")
    def aliases(value):
        return (isinstance(value, dict)
                and all(isinstance(k, str) and re.fullmatch(r'[^@\s]+@[^@\s]+', k)
                        and isinstance(v, str) and re.fullmatch(r'[A-Za-z0-9]+', v)
                        and len(v) <= SENDER_SLUG_MAX for k, v in value.items())
                and len({k.casefold() for k in value}) == len(value))
    if aliases(values):
        return {'SENDER_ALIASES': values}
    if any('@' in key for key in values):
        raise ValueError('Malformed legacy sender aliases: use email addresses and unique case-insensitive keys with ASCII alphanumeric labels')
    sets = {'ADDITIONAL_ACRONYMS', 'SIGNATURE_IMAGE_ALT_TEXTS', 'SIGNATURE_IMAGE_SHA256',
            'PRESERVE_MESSAGE_IDS', 'PRESERVE_SOURCE_SHA256', 'PRESERVE_SEGMENTS', 'MANUAL_OMIT_SEGMENTS'}
    result = {}
    for key, value in values.items():
        if key in sets:
            if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
                raise ValueError(f'Private setting {key} must be a list of nonempty strings')
            if key.endswith('SHA256') and not all(re.fullmatch(r'[0-9a-fA-F]{64}', x) for x in value):
                raise ValueError(f'Private setting {key} requires SHA-256 hex digests')
            result[key] = {x.lower() if key.endswith('SHA256') else x.upper() if key == 'ADDITIONAL_ACRONYMS' else x for x in value}
        elif key == 'SENDER_ALIASES' and aliases(value):
            result[key] = value
        elif key == 'SIGNATURE_IMAGE_MODE' and isinstance(value, str) and value in {'hide', 'list', 'render'}:
            result[key] = value
        elif key == 'RENDERER' and value in ('xelatex', 'typst'):
            result[key] = value
        elif key == 'TYPST_FONT_DIR' and (value is None or isinstance(value, str)):
            result[key] = value
        elif key == 'MASTER_SUBJECT_OVERRIDE' and (value is None or isinstance(value, str) and value.strip()):
            result[key] = value
        elif key == 'HISTORICAL_EQUIVALENCE_POLICY' and value in ('legacy', 'outlook-v1'):
            result[key] = value
        elif key == 'HISTORICAL_TIMEZONE' and (value is None or isinstance(value, str)):
            result[key] = value
        elif key == 'MANUAL_OMIT_AUTHORIZATIONS' and isinstance(value, dict):
            if not all(isinstance(record, dict) and set(record) == {'reviewer', 'review_date', 'reason'}
                       and all(isinstance(v, str) and v.strip() for v in record.values()) for record in value.values()):
                raise ValueError('Manual authorizations require reviewer, review_date and reason strings')
            from datetime import date
            for record in value.values():
                try:
                    date.fromisoformat(record['review_date'])
                except ValueError as exc:
                    raise ValueError('Manual review_date must be an ISO date (YYYY-MM-DD)') from exc
            result[key] = value
        else:
            raise ValueError(f'Unknown or malformed private setting: {key}')
    return result


def _load_private_aliases(path: Path) -> dict[str, str]:
    """Retain the historical helper for existing callers."""
    return _load_private_settings(path).get('SENDER_ALIASES', {})


for _key, _value in _load_private_settings(BASE_DIR / "local_config.json").items():
    if _key == 'ADDITIONAL_ACRONYMS':
        ACRONYMS.update(_value)
    else:
        globals()[_key] = _value


def validate(mode: str) -> None:
    """Reject invalid policy settings before any archive writes.

    A master requested with TeX-only or full mode remains deliberately disabled,
    as in the original converter. Naming collisions are checked with real sources.
    """
    if RENDERER not in ("xelatex", "typst"):
        raise ValueError("RENDERER must be xelatex or typst.")
    if HISTORICAL_EQUIVALENCE_POLICY not in ("legacy", "outlook-v1"):
        raise ValueError("HISTORICAL_EQUIVALENCE_POLICY must be legacy or outlook-v1.")
    if HISTORICAL_TIMEZONE is not None:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        if HISTORICAL_EQUIVALENCE_POLICY != "outlook-v1":
            raise ValueError("HISTORICAL_TIMEZONE requires outlook-v1 policy.")
        if not isinstance(HISTORICAL_TIMEZONE, str) or not HISTORICAL_TIMEZONE.strip():
            raise ValueError("HISTORICAL_TIMEZONE must be an IANA zone name or None.")
        try:
            ZoneInfo(HISTORICAL_TIMEZONE)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            raise ValueError("Invalid HISTORICAL_TIMEZONE.") from exc
    if SIGNATURE_IMAGE_MODE not in {"hide", "list", "render"}:
        raise ValueError("SIGNATURE_IMAGE_MODE must be hide, list, or render.")
    if NUMERIC_DATE_ORDER not in {None, "MDY", "DMY"}:
        raise ValueError("Unsupported numeric date order; use None, MDY, or DMY.")
    if mode not in {"full", "individual", "both"}:
        raise ValueError("MODE must be full, individual, or both.")
    if type(SEQUENCE_WIDTH) is not int or not 2 <= SEQUENCE_WIDTH <= 8:
        raise ValueError("SEQUENCE_WIDTH must be an integer between 2 and 8.")
    try:
        pattern = re.compile(SEQUENCE_PATTERN)
    except (TypeError, re.error) as exc:
        raise ValueError(f"Invalid SEQUENCE_PATTERN: {exc}") from exc
    if not pattern.groups:
        raise ValueError("SEQUENCE_PATTERN must have a capture group for the sequence number.")
    for name, limit in (
        ("MAX_SOURCE_BYTES", MAX_SOURCE_BYTES), ("MAX_DOM_DEPTH", MAX_DOM_DEPTH),
        ("MAX_DOM_NODES", MAX_DOM_NODES), ("MAX_HISTORY", MAX_HISTORY),
        ("SUBJECT_SLUG_MAX", SUBJECT_SLUG_MAX), ("SENDER_SLUG_MAX", SENDER_SLUG_MAX),
    ):
        if type(limit) is not int or limit <= 0:
            raise ValueError(f"{name} must be a positive integer.")
    if (type(COMPILE_TIMEOUT_SECONDS) not in (int, float)
            or not math.isfinite(COMPILE_TIMEOUT_SECONDS) or COMPILE_TIMEOUT_SECONDS <= 0):
        raise ValueError("COMPILE_TIMEOUT_SECONDS must be a positive, finite number of seconds.")


def effective_settings() -> dict[str, object]:
    """Return JSON-compatible copies of the settings and fixed layout constants."""
    from copy import deepcopy
    values = {}
    for name in sorted(_SETTING_NAMES):
        value = globals()[name]
        if isinstance(value, set):
            value = sorted(value)
        elif isinstance(value, Path):
            value = str(value)
        elif isinstance(value, dict):
            value = deepcopy(value)
        values[name] = value
    return values
