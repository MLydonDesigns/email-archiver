# SPDX-License-Identifier: AGPL-3.0-only
"""Names of published folders and private, temporary documentary views."""
from pathlib import PurePosixPath

ATTACHMENTS_FOLDER = "01 - Attachments"
WORK_FOLDER = ".work"
MIME_FOLDER = f"{WORK_FOLDER}/mime"
RETAINED_FOLDER = f"{WORK_FOLDER}/retained"


def attachment_path(row: dict, item: dict) -> str:
    """Associate a payload with a stable message and embedded-record identity.

    Validate every path component before it is used for filesystem access.
    The MIME parser assigns the saved path; the original filename is not a
    directory name supplied by an email sender.
    """
    from .storage import _relative_file_path

    slug, record_id, saved = row['slug'], item['record_id'], item['saved_as']
    if any(not _relative_file_path(v) or '/' in v for v in (slug, record_id)):
        raise ValueError('Unsafe source record component')
    if not _relative_file_path(saved) or not PurePosixPath(saved).is_relative_to('parts'):
        raise ValueError('Unsafe saved MIME path')
    return (PurePosixPath(ATTACHMENTS_FOLDER) / slug / record_id / PurePosixPath(saved).name).as_posix()
