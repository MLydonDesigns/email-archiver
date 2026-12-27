# SPDX-License-Identifier: AGPL-3.0-only
"""Source inventory, stable numbering, manifest integrity and transactional publication."""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import replace
from email import policy
from email.message import Message
from email.parser import BytesParser
from pathlib import Path, PurePosixPath, PureWindowsPath
from tqdm.auto import tqdm
import json
import os
import re
import stat
import sys

from . import config
from .common import progress, sha, sha_file
from .metadata import get_date
from .models import FileEntry
from .layout import ATTACHMENTS_FOLDER, WORK_FOLDER

def create_archive_folders(root: Path) -> None:
    """Create the two published folders and the private generation workspace."""
    for name in (config.RAW_DIR, ATTACHMENTS_FOLDER, WORK_FOLDER):
        (root / name).mkdir()


def write_json(path: Path, obj: object) -> None:
    """Save Unicode and escaped control characters in a human-readable JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=True, indent=2) + '\n', encoding='utf-8')


def _linked(path: Path) -> bool:
    """Reject symbolic links and Windows reparse points, including junctions."""
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, 'st_file_attributes', 0)
                                     & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


def _safe_tree(root: Path):
    """Walk without descending through reparse points or special directories."""
    seen = set()
    def fail(error):
        """Propagate traversal errors rather than silently skipping unexamined filesystem entries."""
        raise error
    for current, directories, files in os.walk(root, onerror=fail, followlinks=False):
        for name in sorted(directories + files):
            path = Path(current) / name
            key = path.relative_to(root).as_posix()
            if not _relative_file_path(key) or key.casefold() in seen:
                raise RuntimeError(f'Unsafe or duplicate path: {key!r}')
            seen.add(key.casefold())
            if _linked(path) or not (path.is_dir() or path.is_file()) or (path.is_file() and path.stat().st_nlink > 1):
                raise RuntimeError(f'Unexpected linked archive member or non-regular file: {path}')
            yield path


def file_manifest(root: Path) -> list[FileEntry]:
    """Inventory every saved file except the manifest, which would otherwise hash itself."""
    result = []
    files = []
    for path in sorted(_safe_tree(root)):
        if path.is_symlink() or (not path.is_file() and not path.is_dir()):
            raise RuntimeError(f'Unexpected linked archive member or non-regular file: {path}')
        if path.is_file() and path != root / 'manifest.json':
            files.append(path)
    for p in progress(files, desc='Hashing archive files', unit='file'):
        result.append({'path': p.relative_to(root).as_posix(), 'bytes': p.stat().st_size,
                       'sha256': sha_file(p)})
    return result


def _relative_file_path(name: object) -> bool:
    """Only accept canonical, archive-relative POSIX paths on every platform."""
    if not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name:
        return False
    path = PurePosixPath(name)
    return (not path.is_absolute() and path.as_posix() == name and name != '.'
            and '..' not in path.parts and not PureWindowsPath(name).drive
            and all(not part.endswith(('.', ' ')) and not re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])', part.split('.')[0].rstrip())
                    and not any(ord(c) < 32 or c in '<>"|?*' for c in part) for part in path.parts))


def _verified_inventory(root: Path, entries: list[FileEntry], errors: list[str]) -> dict[str, FileEntry]:
    """Check every file once; never follow a linked archive member."""
    expected: dict[str, FileEntry] = {}
    canonical = set()
    for entry in progress(entries, desc='Verifying archive files', unit='file'):
        name = entry['path']
        if not _relative_file_path(name) or name.casefold() == 'manifest.json' or name.casefold() in canonical:
            errors.append(f'Unsafe or duplicate path: {name!r}')
            continue
        if (type(entry['bytes']) is not int or entry['bytes'] < 0
                or not isinstance(entry['sha256'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', entry['sha256'])):
            errors.append('Invalid file size or digest: ' + name)
            continue
        canonical.add(name.casefold())
        path = root / name
        expected[name] = entry
        if path.resolve() != path or any(_linked(parent) for parent in (path, *path.parents)
                                         if parent != root and root in parent.parents and parent.exists()):
            errors.append('Unsafe linked archive member: ' + name)
        elif (not path.is_file() or path.stat().st_size != entry['bytes']
              or sha_file(path) != entry['sha256']):
            errors.append('Missing or modified: ' + name)
    actual = set()
    for path in _safe_tree(root):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            errors.append('Linked archive member: ' + name)
        elif path.is_file() and name != 'manifest.json':
            actual.add(name)
    errors.extend('Unexpected file: ' + name for name in sorted(actual - expected.keys()))
    errors.extend('Listed path is not a regular archive file: ' + name
                  for name in sorted(expected.keys() - actual))
    return expected


def _check_fingerprint(path: str, digest: str, size: int | None,
                       inventory: dict[str, FileEntry], errors: list[str], label: str) -> None:
    """Compare metadata with an independently checked file inventory."""
    entry = inventory.get(path)
    if (entry is None or not isinstance(digest, str) or entry['sha256'] != digest
            or (size is not None and (type(size) is not int or entry['bytes'] != size))):
        errors.append(f'{label}: {path}')


def _verify_messages(manifest: dict, inventory: dict[str, FileEntry], errors: list[str]) -> None:
    """Validate message identity, original-file paths and contiguous master ranges."""
    master = manifest['master_pdf_path']
    if not _relative_file_path(master) or '/' in master or master not in inventory or not master.endswith('.pdf'):
        errors.append('Missing or incorrect master PDF path')
    source_paths_seen = set()
    input_paths_seen = set()
    sequences = set()
    last_page = None
    for row in manifest['messages']:
        sequence = row['sequence']
        if not isinstance(sequence, str) or not re.fullmatch(r'[0-9]{1,8}', sequence):
            errors.append(f'Invalid source sequence: {sequence!r}')
            continue
        if int(sequence) in sequences:
            errors.append('Duplicate source sequence: ' + sequence)
        sequences.add(int(sequence))
        input_path = row['source_relative_path']
        original_path = row['original_path']
        if not _relative_file_path(input_path) or not _relative_file_path(original_path):
            errors.append('Unsafe source path for sequence ' + sequence)
            continue
        if input_path.casefold() in input_paths_seen or original_path in source_paths_seen:
            errors.append('Duplicate source path for sequence ' + sequence)
        if PurePosixPath(input_path).name != row['filename']:
            errors.append('Source filename disagrees with relative path: ' + sequence)
        input_paths_seen.add(input_path.casefold())
        source_paths_seen.add(original_path)
        if original_path != f"{config.RAW_DIR}/{row['slug']}.eml" or row['name'] != row['slug']:
            errors.append('Incorrect EML pairing: ' + sequence)
        _check_fingerprint(original_path, row['sha256'], row['bytes'], inventory, errors, 'Source hash mismatch')
        if row['master_pdf_path'] != master:
            errors.append('Inconsistent master PDF path for record ' + sequence)
        first, end = row['volume_start_page'], row['volume_end_page']
        if (not all(type(n) is int for n in (first, end)) or first <= 1 or end < first
                or (last_page is not None and first != last_page + 1)):
            errors.append('Inconsistent master page range for record ' + sequence)
        last_page = end
        if not isinstance(row['records'], list) or not row['records']:
            errors.append('Missing MIME record for sequence ' + sequence)
        for item in row['attachments']:
            _check_fingerprint(item['archive_path'], item['sha256'], item['bytes'], inventory, errors, 'Attachment copy mismatch')
    raw_files = {name for name in inventory if PurePosixPath(name).parent.as_posix() == config.RAW_DIR}
    if raw_files != source_paths_seen:
        errors.append('Raw EML inventory does not correspond to the message inventory')


def _verify_decisions(manifest: dict, errors: list[str]) -> None:
    """Validate decision identity and policy invariants before reconstructing cuts."""
    rows = manifest['messages']
    decisions = [d for row in rows for d in row['quotation_decisions']]
    if len({d['segment_id'] for d in decisions}) != len(decisions):
        errors.append('Duplicate quotation decision identifiers')
    counts = {'omission_count': sum(d['applied'] for d in decisions),
              'retained_modified_count': sum(d['category'] == 'RetainedModified' for d in decisions),
              'uncertain_count': sum(d['outcome'] == 'UNCERTAIN' for d in decisions),
              'review_count': sum(d['review_required'] for d in decisions)}
    if any(type(manifest.get(key)) is not int or manifest[key] != value for key, value in counts.items()):
        errors.append('Recorded historical decision counts disagree')
    by_sequence = {row['sequence']: row for row in rows}
    for row in rows:
        applied = [d for d in row['quotation_decisions'] if d['applied']]
        if row['omitted_quote'] is not bool(applied) or row['matched_sequence'] != (applied[0]['matched_sequence'] if applied else None):
            errors.append('Manifest omission summary disagrees: ' + row['sequence'])
        for d in row['quotation_decisions']:
            if (d['source_sequence'] != row['sequence'] or d['source_sha256'] != row['sha256']
                    or d['source_message_id'] != row['message_id'] or type(d['applied']) is not bool
                    or (d['action'] == 'omit') != d['applied']
                    or (d['applied'] and (not d['approved'] or not (d['verified'] or d['manual_override'] == 'omit')))):
                errors.append('Inconsistent omission decision: ' + d['segment_id'])
            if d['applied']:
                ref = by_sequence.get(d['matched_sequence'])
                if not ref or ref['sha256'] != d.get('matched_source_sha256') or ref['message_id'] != d['matched_message_id']:
                    errors.append('Omission reference identity mismatch: ' + d['segment_id'])
                if 'removed_content' in d or 'removed_html_reserialized' in d:
                    errors.append('Unexpected duplicate omitted fragment: ' + d['segment_id'])


def _load_verified_manifest(root: Path) -> tuple[dict, str]:
    """Read once, verify this exact manifest, and return its SHA-256 for publication."""
    if not root.is_dir() or _linked(root) or root.resolve() != root:
        raise RuntimeError(f'Unsafe archive root: {root}')
    manifest_path = root / 'manifest.json'
    errors: list[str] = []
    try:
        if not manifest_path.is_file() or _linked(manifest_path) or manifest_path.stat().st_nlink > 1:
            raise RuntimeError(f'Verification failed: manifest must be a regular file: {manifest_path}')
        raw = manifest_path.read_bytes()
        manifest = json.loads(raw)
        if not isinstance(manifest, dict):
            raise ValueError('Expected a manifest object')
        schema, layout = manifest.get('schema_version'), manifest.get('layout_version')
        from .typst_rendering.lineage import MASTER_CONTRACT_VERSION
        if (schema != config.ARCHIVE_VERSION or type(layout) is not int or layout != config.LAYOUT_VERSION
                or manifest.get('renderer_artifacts', {}).get('contract_version') != MASTER_CONTRACT_VERSION):
            raise RuntimeError(f'Unsupported production archive contract: schema {schema!r}, layout {layout!r}. '
                               'Keep the existing archive and build from original EMLs in a new input folder.')
        if not manifest['files'] or not isinstance(manifest['messages'], list) or not manifest['messages']:
            raise ValueError('Expected non-empty message inventory and file inventory')
        if manifest['settings']['renderer'] != 'typst':
            raise ValueError('Invalid native renderer setting')
        if not isinstance(manifest.get('files'), list):
            raise ValueError('Expected a file inventory')
        if manifest.get('status') not in {'complete', 'completed_with_warnings'}:
            raise RuntimeError('Archive did not complete.')
        # Inspect the complete tree before hashing any declared path.
        list(_safe_tree(root))
        inventory = _verified_inventory(root, manifest['files'], errors)
        _verify_messages(manifest, inventory, errors)
        _verify_decisions(manifest, errors)
        if not errors:
            from .typst_rendering.master_archive import verify_master_archive
            from pypdf.errors import PdfReadError
            try:
                verify_master_archive(root, manifest, inventory)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError, PdfReadError) as exc:
                errors.append(f'Native Typst verification failed: {exc}')
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise RuntimeError(f'Verification failed: malformed manifest at {manifest_path}: {exc}') from exc
    if errors:
        raise RuntimeError('Verification failed:\n' + '\n'.join(errors))
    # Detect a manifest replaced during verification. This does not make the
    # entire directory transaction atomic against unrelated external writers.
    if manifest_path.is_symlink() or sha_file(manifest_path) != sha(raw):
        raise RuntimeError('Manifest changed during verification: ' + str(manifest_path))
    tqdm.write(f'Verified {len(inventory)} files against manifest. Status: {manifest["status"]}.')
    return manifest, sha(raw)


def verify_archive(folder: Path | str) -> bool:
    """Verify the production contract, raising on failure and returning True on success.

    Reconstruct source views under archived policy, check the actual master,
    and bind recorded cuts to its page ranges. This does not prove authorship,
    delivery, authenticity, formal PDF accessibility or historical eligibility.
    """
    root = Path(folder).absolute()
    if root.resolve() != root or _linked(root):
        raise RuntimeError(f'Unsafe linked archive root: {root}')
    _load_verified_manifest(root)
    return True


@dataclass(frozen=True)
class ArchiveVersion:
    """State needed to verify and back up the version read before a rebuild."""
    digest: str
    messages: list[dict]
    backup: Path
    effective: dict


def previous_archive(root: Path) -> ArchiveVersion | None:
    """Only rotate a verified production archive, never an unrelated directory or link."""
    if root.is_symlink() or root.resolve() != root or (root.exists() and _linked(root)):
        raise FileExistsError(f'Archive destination cannot be a link or junction: {root}')
    if not root.exists():
        return None
    try:
        manifest, digest = _load_verified_manifest(root)
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        raise FileExistsError(f'Cannot safely update {root}. Existing files left intact. {exc}') from exc
    number = 1
    backup = root.with_name(f'outputs-{number:04d}')
    while backup.exists() or backup.is_symlink():
        number += 1
        backup = root.with_name(f'outputs-{number:04d}')
    return ArchiveVersion(digest, manifest['messages'], backup, manifest['effective_config'])


def source_paths(folder: Path) -> list[Path]:
    """Prune archive trees before descent, including incomplete staging folders."""
    paths = []
    def fail(error):
        """Propagate traversal errors rather than silently skipping unexamined filesystem entries."""
        raise error
    for current, directories, files in os.walk(folder, onerror=fail):
        base = Path(current)
        resolved_base = base.resolve()
        directories[:] = [name for name in directories if config.RECURSIVE
                          and not re.fullmatch(r'outputs(?:-\d+)?', name, re.I)
                          and not name.startswith(('.email-archive-', '.v8-', '.archive-stage-'))
                          and not (base / name / 'manifest.json').is_file()
                          and not _linked(base / name)
                          and (base / name).resolve() == resolved_base / name]
        paths.extend(base / name for name in files if name.lower().endswith('.eml'))
    return sorted(paths)


def check_source_file(path: Path) -> None:
    """Reject links, special files and oversized source files before opening them."""
    if not path.is_file() or _linked(path) or path.stat().st_nlink > 1:
        raise ValueError(f'Source must be a regular, non-linked EML file: {path}')
    if path.stat().st_size > config.MAX_SOURCE_BYTES:
        raise ValueError('Source exceeds configured byte limit: ' + path.name)


def read_source_bytes(path: Path) -> bytes:
    """Read a source without exceeding its configured byte limit, even if it grew."""
    check_source_file(path)
    with path.open('rb') as stream:
        data = stream.read(config.MAX_SOURCE_BYTES + 1)
    if len(data) > config.MAX_SOURCE_BYTES:
        raise ValueError('Source exceeds configured byte limit: ' + path.name)
    return data


@dataclass(frozen=True)
class ArchiveSource:
    """Input fingerprint and header used to plan a stable sequence before rendering."""
    path: Path
    digest: str
    header: Message
    sequence: str = ''
    auto_numbered: bool = False


def collect_sources(input_dir: Path, previous: ArchiveVersion | None, *,
                    fingerprints: dict[Path, str] | None = None) -> list[ArchiveSource]:
    """Freeze prior IDs and assign additions; optionally capture every input digest.

    Include byte-identical exports skipped during updates in the digest map, so
    publication can detect a duplicate that becomes a different message.
    """
    old = {}
    if previous:
        for row in previous.messages:
            key = Path(row.get('source_relative_path') or row['filename'])
            if key in old or not re.fullmatch(r'\d+', row['sequence']):
                raise ValueError('Ambiguous archive source paths or sequence numbers')
            old[key] = row
    numbered = {}
    additions = []
    known = {row['sha256'] for row in old.values()}
    for path in progress(source_paths(input_dir), desc='Checking source emails', unit='email'):
        data = read_source_bytes(path)
        digest = sha(data)
        if fingerprints is not None:
            fingerprints[path] = digest
        key = path.relative_to(input_dir)
        prior = old.pop(key, None)
        if prior and digest != prior['sha256']:
            raise ValueError(f'Previously archived source changed: {key}. Restore its original bytes before updating.')
        # A second download can have a new filename and identical bytes.
        # Different bytes with the same Message-ID still need separate records.
        if previous and not prior and digest in known:
            tqdm.write(f'Skipping byte-identical copy: {key}')
            continue
        known.add(digest)
        msg = BytesParser(policy=policy.default).parsebytes(data, headersonly=True)
        msg.set_payload(None)  # The header-only parser also returns the unparsed body.
        source = ArchiveSource(path, digest, msg)
        # Exporter suffixes such as "-2" are not sequence assignments. Once
        # published, only the manifest assigns existing IDs, regardless of names.
        match = None if previous else re.search(config.SEQUENCE_PATTERN, path.stem)
        label = prior['sequence'] if prior else match.group(1) if match else ''
        if not label:
            additions.append(source)
            continue
        if not re.fullmatch(r'[0-9]{1,8}', label):
            raise ValueError(f'SEQUENCE_PATTERN captured a non-numeric sequence in {path.name}: {label!r}')
        number = int(label)
        if number in numbered:
            raise ValueError(f'Duplicate sequence {number}: {numbered[number].path.name}, {path.name}')
        numbered[number] = replace(source, sequence=label,
                                   auto_numbered=bool(prior and prior.get('auto_numbered')))
    if old:
        raise ValueError('Previously archived source missing. Restore before updating: ' + ', '.join(map(str, old)))
    if not numbered and not additions:
        raise ValueError('No .eml files found. Check INPUT_DIR.')
    width = max([config.SEQUENCE_WIDTH] + [len(s.sequence) for s in numbered.values()])
    if not previous:
        numbered = {n: replace(s, sequence=str(n).zfill(width)) for n, s in numbered.items()}
    def chronological(source):
        """Order new unnumbered sources by UTC date, then deterministic path tie-break."""
        date = get_date(source.header)
        return date is None, date, source.path
    additions.sort(key=chronological)
    start = max(numbered, default=-1) + 1
    if previous and additions and start + len(additions) - 1 >= 10 ** max(len(r['sequence']) for r in previous.messages):
        raise ValueError('Sequence capacity exceeded; explicit identity migration required.')
    for number, source in enumerate(additions, start):
        numbered[number] = replace(source, sequence=str(number).zfill(width), auto_numbered=True)
    return [numbered[n] for n in sorted(numbered)]


def publish_archive(staged: Path, current: Path, previous: ArchiveVersion | None) -> None:
    """Serialize the two same-directory renames and roll back a failed promotion."""
    lock = current.parent / '.email-archive-publish'
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise FileExistsError(f'Publication lock already exists: {lock}. Confirm no build is active before removing it.') from exc
    try:
        if previous:
            # Compilation may have taken minutes. Recheck both the manifest
            # and the inventoried files before moving the current directory.
            if current.resolve() != current or current.is_symlink():
                raise RuntimeError('The existing archive changed during generation. Re-run the update.')
            _, digest = _load_verified_manifest(current)
            if digest != previous.digest:
                raise RuntimeError('The existing archive changed during generation. Re-run the update.')
            if previous.backup.exists() or previous.backup.is_symlink():
                raise FileExistsError(f'Backup destination already exists: {previous.backup}')
            try:
                current.rename(previous.backup)
            except PermissionError as exc:
                raise PermissionError(f'Cannot rotate {current} to {previous.backup}. Close PDF viewers, Explorer previews and other handles; check directory permissions, then retry. Existing archive has not been moved by this operation.') from exc
        try:
            if current.exists() or current.is_symlink():
                raise FileExistsError(f'Archive destination appeared during processing: {current}')
            staged.rename(current)
        except BaseException:
            # If promotion failed after the backup rename, restore the last
            # verified folder unless another process has occupied its path.
            if previous and (current.exists() or current.is_symlink()):
                print(f'Rollback not attempted: destination {current} is occupied; predecessor at {previous.backup}, staging at {staged}', file=sys.stderr)
            elif previous:
                try:
                    previous.backup.rename(current)
                except OSError as rollback_error:
                    print(f'Rollback failed: {rollback_error}; predecessor at {previous.backup}, staging at {staged}', file=sys.stderr)
            raise
    finally:
        primary = sys.exc_info()[0] is not None
        try:
            lock.rmdir()
        except OSError as cleanup_error:
            print(f'Publication lock cleanup failed at {lock}: {cleanup_error}', file=sys.stderr)
            if not primary:
                raise
    if previous:
        tqdm.write(f'Previous archive preserved: {previous.backup}')
