# SPDX-License-Identifier: AGPL-3.0-only
"""Shared synthetic messages and archive readers, without test-module imports."""
import json
from email.message import EmailMessage
from pathlib import Path

import email_archiver as archive


def message(path: Path, *, day: int = 1, identifier: str = 'first',
            reply: str | None = None, body: str = 'Original statement.',
            attachment: bool = False) -> Path:
    mail = EmailMessage()
    mail['From'] = 'Alice Example <alice@example.test>' if not reply else 'Bob Example <bob@example.test>'
    mail['To'] = 'reader@example.test'
    mail['Subject'] = 'Example topic' if not reply else 'Re: Example topic'
    mail['Date'] = f'{day} Jan 2025 12:00:00 +0000'
    mail['Message-ID'] = f'<{identifier}@example.test>'
    if reply:
        mail['In-Reply-To'] = f'<{reply}@example.test>'
    mail.set_content(body)
    if attachment:
        mail.add_attachment(b'\x00\xffpayload', maintype='application', subtype='octet-stream', filename='sample.bin')
    path.write_bytes(mail.as_bytes())
    return path


def build(folder: Path, **kwargs) -> Path:
    options = dict(omit_verified_quotes=True, rebuild_unchanged=False)
    options.update(kwargs)
    return archive.build_archive(folder, **options)


def manifest(root: Path) -> dict:
    return json.loads((root / 'manifest.json').read_text())


def chain(folder: Path, quoted: str = 'Original statement.') -> None:
    message(folder / 'one.eml')
    message(folder / 'two.eml', day=2, identifier='second', reply='first',
            body=f'Reply.\n\nOn Wed, Jan 1, 2025 at 12:00 PM Alice Example <alice@example.test> wrote:\n> {quoted}')


def decision(root: Path) -> dict:
    return manifest(root)['messages'][1]['quotation_decisions'][0]




def retained_view(root: Path, row: dict, kind: str = 'plain') -> str:
    """Inspect a real reconstructed view without storing extra archive artifacts."""
    from tempfile import TemporaryDirectory
    from archiver.typst_rendering.source_reconstruction import rehydrate
    with TemporaryDirectory() as temp:
        scratch = Path(temp)
        reconstructed = rehydrate(root, scratch, manifest(root))
        record = next(r for r in reconstructed['messages'] if r['sequence'] == row['sequence'])
        return (scratch / record['_retained_' + kind + '_path']).read_text(encoding='utf-8')


def projected_document(root: Path, row: dict) -> dict:
    """Return the audited documentary projection independently reconstructed from EML."""
    from tempfile import TemporaryDirectory
    from archiver.typst_rendering.source_reconstruction import rehydrate
    from archiver.typst_rendering.pipeline import prepare_collection
    with TemporaryDirectory() as temp:
        scratch = Path(temp)
        reconstructed = rehydrate(root, scratch / 'sources', manifest(root))
        collection = prepare_collection(scratch / 'sources', scratch / 'projection', reconstructed['messages'],
                                        reconstructed['effective_config'], reconstructed['omission_count'])
        return next(d['document'] for d in collection.documents if d['name'] == 'reading-' + row['sequence'])
