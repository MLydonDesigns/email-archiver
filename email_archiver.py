#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Run the archiver or import its historical public functions.
Edit archiver/config.py to configure normal execution.
"""
from __future__ import annotations
import sys
from types import ModuleType
from archiver import config

from archiver.audit import (
    audit_text,
    pdf_view,
    expected_visible,
    audit_resources,
    audit_reading,
    write_audits,
)
from archiver.common import (
    progress,
    safe_name,
    sha,
    utc_now,
    canonical,
    message_ids,
)
from archiver.decisions import (
    decide,
    RetainedMessage,
    FORWARD_MARK,
    surviving_content,
    evaluate_message_segments,
)
from archiver.evidence import (
    Equivalence,
    compare_plain,
    canonical_web_target,
    automatic_link_label,
    Features,
    inline_image,
    word_file_badge,
    effective_style,
    add_run,
    list_structure,
    html_features,
    html_comparison_features,
    links_agree,
    unquoted,
    plain_signature,
    reconcile_plain,
    Evidence,
    evidence,
    prepare,
    compare_evidence,
    location,
    unsafe_header,
    outcome,
)
from archiver.html import (
    BLOCK_TAGS,
    SKIP_TAGS,
    COLOR_NAMES,
    css_color,
    declarations,
    style_map,
    safe_href,
    latex_href,
    inline_plain,
    plain_rich_tex,
    image_key,
    signature_evidence,
    signature_resources,
    signature_display_map,
    rich_html_tex,
    html_visible,
)
from archiver.metadata import (
    get_date,
    header_value,
    ascii_text,
    slugify,
    personal_name_slug,
    subject_slug,
    filename_metadata,
    check_order,
)
from archiver.mime import (
    raw_header_block,
    decoded_text,
    part_defects,
    archive_record,
    load_message,
    decoded_text_from_entry,
)
from archiver.relationships import (
    build_relationship_graph,
    ancestor_rows,
    HistoricalAttribution,
    FIELD,
    PREFIX,
    TIME,
    folded,
    parse_stamp,
    parse_historical_attribution,
    attribution_matches,
    _zones,
    legal_offsets,
    possible_offsets,
    topic,
    resolve_attribution,
)
from archiver.render import (
    write_individual,
    write_index_tex,
    build_volume,
    write_csv_index,
    master_filename,
)
from archiver.segments import (
    Line,
    Region,
    Document,
    dom_leaves,
    html_document,
    plain_document,
    headers,
    regions,
    MessageSegment,
    Interpretation,
    include_outlook_dividers,
    interpret,
)
from archiver.storage import (
    create_archive_folders,
    publish_individual_pdf,
    write_json,
    file_manifest,
    verify_archive,
    ArchiveVersion,
    previous_archive,
    source_paths,
    ArchiveSource,
    collect_sources,
    publish_archive,
)
from archiver.tex import (
    ARCHIVE_PREAMBLE,
    TEX_ESC,
    display_safe,
    archive_escape,
    field,
    para_lines,
    compile_archive,
)
from archiver.workflow import (
    build_archive,
    ConfigurationConflict,
)


class _CompatibilityModule(ModuleType):
    """Legacy module-attribute access only; implementation modules never use this shim."""
    def __getattr__(self, name: str) -> object:
        if name in config._SETTING_NAMES:
            return getattr(config, name)
        raise AttributeError(name)

    def __setattr__(self, name: str, value: object) -> None:
        if name in config._SETTING_NAMES:
            setattr(config, name, value)
        else:
            super().__setattr__(name, value)

    def __dir__(self) -> list[str]:
        return sorted(set(super().__dir__()) | config._SETTING_NAMES)

sys.modules[__name__].__class__ = _CompatibilityModule

def main() -> None:
    """Verify an existing archive or build the configured collection."""
    if config.VERIFY_EXISTING is not None:
        verify_archive(config.VERIFY_EXISTING)
    else:
        build_archive(config.INPUT_DIR, config.OUTPUT_DIR)

if __name__ == "__main__":
    try:
        main()
    except ConfigurationConflict as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
