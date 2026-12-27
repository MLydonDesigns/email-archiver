# SPDX-License-Identifier: AGPL-3.0-only
"""Dictionary contracts shared by preservation, comparison and rendering.

The dictionaries intentionally retain their existing serialized keys. Records
are enriched in place by the workflow: MIME loading establishes the core fields,
relationship analysis adds parent information, and rendering/auditing adds paths
and findings. Only completed stages may rely on their corresponding fields.
"""
from __future__ import annotations

from email.message import EmailMessage
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from .decisions import RetainedMessage
    from .evidence import Evidence
    from .segments import Interpretation


class SourceInfo(TypedDict):
    """Identity of the preserved original EML shared by all records derived from it."""
    original_filename: str
    slugified_filename: str
    bytes: int
    sha256: str
    id: str
    sequence: str


class _MimePartIdentity(TypedDict):
    """Identity and parser metadata established for every MIME part."""

    mime_path: str
    content_type: str
    disposition: str | None
    filename: str | None
    attachment_or_inline_resource: bool
    content_id: str | None
    charset: str | None
    headers: list[list[str]]
    defects: list[str]


class MimePart(_MimePartIdentity, total=False):
    """Containers have no saved payload path or digest."""

    representation: str
    bytes: int
    sha256: str
    saved_as: str
    embedded_records: list[str]


class Attachment(MimePart):
    """A saved resource with its owning record and archive-relative path."""

    record_id: str
    archive_path: str


class _MimeRecordIdentity(TypedDict):
    """Fields established before traversing a complete record."""

    record_id: str
    mime_path_in_source: str
    record_representation: str
    record_representation_sha256: str
    record_representation_bytes: int
    source: SourceInfo
    generated_utc: str
    mime_parts: list[MimePart]
    warnings: list[str]


class MimeRecord(_MimeRecordIdentity, total=False):
    """A complete record, including later body selection and compiler findings."""

    primary_body_mime_path: str | None
    display_body_mime_path: str | None


class FilenameMetadata(TypedDict):
    """Portable filename components and the evidence for selecting the sender label."""
    slug: str
    filename_date: str
    filename_time: str
    subject_slug: str
    sender_slug: str
    sender_slug_basis: str | None
    sender_address: str | None
    applied_sender_alias: str | None
    naming_warnings: list[str]


class LayerCheck(TypedDict):
    """One independent historical-equivalence finding and its explanation."""
    result: str
    reason: str


class _DecisionIdentity(TypedDict):
    """Evidence identity and policy fields established at the start of a decision."""

    segment_id: str
    source_sequence: str
    source_sha256: str
    source_message_id: str | None
    source_mime_path: str | None
    matched_sequence: str | None
    matched_message_id: str | None
    locations: dict[str, dict]
    manual_override: str | None
    normalizations: list[str]
    action: str
    candidate: bool
    verified: bool
    applied: bool


class QuotationDecision(_DecisionIdentity, total=False):
    """An evolving evidence and policy record; the audit adds rendered findings."""

    manual_authorization: dict[str, str]
    manual_authorization_status: str
    original_normalizations: list[str]
    approved: bool
    outcome: str
    reason: str
    layers: dict[str, LayerCheck]
    original_layers: dict[str, LayerCheck]
    matched_source_sha256: str
    reference_record: str
    reference_segment: str
    reference_sha256: str
    policy: str
    removed_content: str
    removed_content_sha256_utf8: str
    representation: str
    removed_html_reserialized: str
    removed_html_sha256_utf8: str
    html_location: str
    application_error: str
    category: str
    review_required: bool


# "from" is a persisted key and a Python keyword. Retain its original spelling.
_MessageHeaders = TypedDict("_MessageHeaders", {"from": str, "to": str, "subject": str})


class LoadedMessage(FilenameMetadata, _MessageHeaders):
    """Fields established by source preservation, before history evaluation."""

    sequence: str
    filename: str
    name: str
    sha256: str
    bytes: int
    original_path: str
    _mime_dir: str
    records: list[MimeRecord]
    attachments: list[Attachment]
    msg: EmailMessage
    body: str
    html_body: str | None
    body_path: str | None
    display_body_path: str | None
    body_type: str | None
    matchable: bool
    message_id: str | None
    reply_ids: list[str]
    references: list[str]
    date_utc: str | None
    date_original: str
    warnings: list[str]


class MessageRow(LoadedMessage, total=False):
    """A loaded message plus optional fields established by later build stages.

    The underscore-prefixed fields and decoded body views are transient. The
    manifest conversion excludes them explicitly and preserves public keys.
    """

    auto_numbered: bool
    source_relative_path: str
    parent_id: str | None
    parent_sequence: str | None
    graph_uncertain: bool
    reply_sequences: list[str]
    _interpretation: Interpretation
    _evidence: dict[str | None, Evidence]
    _retained: RetainedMessage
    reading_body: str
    quotation_decisions: list[QuotationDecision]
    _retained_plain_path: str | None
    _retained_html_path: str | None
    retained_body_fingerprints: dict
    signature_images: list[dict]
    typst_application_verified: int
    volume_start_page: int
    volume_end_page: int
    omitted_quote: bool
    matched_sequence: str | None
    master_pdf_path: str | None


class FileEntry(TypedDict):
    """One published file identified by its archive-relative path, byte count and digest."""
    path: str
    bytes: int
    sha256: str
