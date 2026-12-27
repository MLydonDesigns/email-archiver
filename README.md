# Email Archiver

A Python utility for creating complete, verifiable archives of email correspondence from exported `.eml` files, with chronological PDF reading copies that intelligently omit redundant historical correspondence.

The initial public software release is `v0.0.0`. Note to self: Archive schema version `8.0` and directory layout version `2` are independent of the software version. Future release notes will be published through GitHub Releases.

## Features

- Preserves original EML files, MIME payloads, attachments and inline resources.
- Generates complete email records and condensed reading PDFs.
- Identifies repeated correspondence through historical attribution and layered content comparison.
- Retains modified, ambiguous or unverifiable quotations.
- Assembles chronological correspondence volumes with indexes, bookmarks and page references.
- Supports incremental updates with stable sequence identifiers.
- Provides SHA-256 integrity verification, detailed audit records and reproducible converter snapshots.
- Verifies replacement archives before publication and preserves previous versions.

## Installation

Requires Python 3.10 or later.

```sh
python -m venv .venv
```

Activate the virtual environment:

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

```sh
# Linux
source .venv/bin/activate
```

Install the prepared application and its dependencies:

```sh
python -m pip install .
```

For developers applying the font-resource integration patch to an existing
checkout, run `python tools/prepare_font_resources.py` once before installation.
This fetches the pinned Liberation 2.1.5 and DejaVu 2.37 releases, checks their
SHA-256 hashes, and prepares the selected font files, upstream notices and
inventory lock. Review and include these resources in the source distribution.
Released wheels include these resources; ordinary users do not run the tool.
The renderer never downloads or installs fonts into the operating system.

Select `RENDERER = "typst"` for the native integration candidate. Leave
`TYPST_FONT_DIR = None` to use packaged resources. The legacy XeLaTeX renderer
remains the default during qualification and requires a separate TeX installation
when selected. Native Typst generation requires no TeX installation.

## Usage

1. Create an `emails/` directory beside `email_archiver.py`.
2. Place your exported `.eml` files inside it.
3. Review the settings in `archiver/config.py`.
4. Run:

```sh
python email_archiver.py
```

The archive is generated in `emails/outputs/` by default.

### Configuration

All application settings are documented in [`archiver/config.py`](archiver/config.py).

| Setting                    | Purpose                                          |
| -------------------------- | ------------------------------------------------ |
| `INPUT_DIR`                | Source email directory                           |
| `OUTPUT_DIR`               | Archive destination                              |
| `RECURSIVE`                | Discover emails in subdirectories                |
| `MODE`                     | `both`, `individual` or `full`                   |
| `COMPILE_PDFS`             | Enable PDF compilation                           |
| `CREATE_MASTER_PDF`        | Generate a chronological correspondence volume   |
| `OMIT_VERIFIED_QUOTES`     | Condense verified repeated correspondence        |
| `SIGNATURE_IMAGE_MODE`     | `hide`, `list` or `render`                       |
| `SEQUENCE_WIDTH`           | Number of digits in sequence identifiers         |
| `REBUILD_UNCHANGED`        | Force archive regeneration                       |
| `AUTHORIZE_CONFIG_REBUILD` | Authorize output-affecting configuration changes |
| `VERIFY_EXISTING`          | Verify an existing archive without rebuilding    |

Advanced settings control filenames, sender aliases, acronyms, date interpretation, manual quotation decisions and resource limits.

### Private configuration

Copy `local_config.example.json` to `local_config.json` to supply private sender aliases, additional acronyms, signature-image preferences and manual preservation or omission controls.

Local configuration overrides the corresponding public defaults. Additional acronyms extend the existing acronym set.

The file is excluded from Git tracking and should remain private.

## Incremental updates

To update an existing archive, add new EML files to the input directory and run the application again.

The converter verifies the existing archive, identifies new correspondence, preserves established sequence identifiers and regenerates the archive in chronological order.

- Unchanged collections are verified and left intact.
- New correspondence is processed automatically.
- Missing or modified original sources prevent updates.
- Additional byte-identical exports are skipped during updates.
- Conflicting Message-IDs are preserved and flagged.

Genuine output-affecting configuration changes require explicit authorization through `AUTHORIZE_CONFIG_REBUILD`. Use `REBUILD_UNCHANGED` to force regeneration even when the collection has not changed. Restore these settings to `False` afterward.

Replacement archives are generated and verified in staging before publication. Previous archives are retained as `outputs-0001`, `outputs-0002`, and so forth.

Maintain an independent backup of important collections.

## Archive structure

```text
outputs/
├── manifest.json
├── Updated-YYYY-MM-DD_Sub-Example_FullCorrespondence.pdf
├── 00 – Raw EML Files/
├── 01 - Individual Emails/
└── 02 - Archive Support/
    ├── Complete Records/
    ├── Attachments/
    ├── LaTeX Sources/
    ├── Volume_Index.tex
    ├── Volume_Index.pdf
    ├── Correspondence_Index.csv
    ├── Correspondence_Audit.csv
    └── Verification/
        ├── Retained Bodies/
        ├── Quotation_Decisions.json
        ├── omitted_content.json
        ├── Repetition_Audit.txt
        ├── Processing_Log.txt
        └── Converter and configuration snapshots
```

Generated files depend on the selected rendering mode.

## Quotation handling

The converter identifies historical correspondence through message relationships, sender identity, timestamps, subjects and attribution fields.

Equivalence analysis considers textual content, formatting, hyperlinks, inline resources and alternative MIME representations. Automatic omission requires sufficient evidence that the historical correspondence has already been preserved elsewhere in the collection.

Modified quotations, conflicting attribution and uncertain presentation are retained. Manual omission controls are available for individually reviewed segments, subject to integrity and attribution safeguards.

Complete records and original messages remain unaffected by reading-copy condensation.

## Verification

Verify an existing archive independently:

```sh
python -c "from email_archiver import verify_archive; verify_archive('emails/outputs')"
```

Verification checks file hashes, manifest consistency, source and attachment identities, omission records and PDF relationships where applicable.

Independent documentary auditing also examines retained content, generated PDFs, formatting, links and master-volume consistency during archive creation.

Review warnings are recorded in the audit files. Blocking integrity or documentary failures prevent publication.

Hash verification establishes consistency against a manifest. Authenticity, authorship, delivery, chain of custody and PDF/A conformance require independent evidence.

## Python API

```python
from pathlib import Path
from email_archiver import build_archive, verify_archive

archive = build_archive(Path("emails"))
verify_archive(archive)
```

The supported interfaces are `build_archive()`, `verify_archive()`, direct script execution and documented configuration settings.

## Development

The application is organized into modules with distinct archival responsibilities:

| Module             | Responsibility                                      |
| ------------------ | --------------------------------------------------- |
| `config.py`        | Application settings                                |
| `workflow.py`      | Archive-generation workflow                         |
| `storage.py`       | Filesystem operations, verification and publication |
| `metadata.py`      | Dates, filenames and sequence identities            |
| `mime.py`          | Message parsing and MIME preservation               |
| `relationships.py` | Historical attribution                              |
| `segments.py`      | Message segmentation                                |
| `evidence.py`      | Quotation equivalence                               |
| `decisions.py`     | Omission policy and retained content                |
| `html.py`          | HTML and CSS interpretation                         |
| `tex.py`           | LaTeX generation and compilation                    |
| `render.py`        | Document rendering and PDF assembly                 |
| `audit.py`         | Independent documentary checks                      |
| `models.py`        | Shared data contracts                               |
| `common.py`        | Shared utilities                                    |

Run the automated tests:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

Tests use synthetic correspondence. Compiled PDF integration tests require XeLaTeX.

## Security and privacy

Treat email content and attachments as untrusted. The converter does not retrieve remote resources and runs XeLaTeX with shell escape disabled.

Never commit private correspondence, generated archives, local configuration or converter snapshots containing effective private settings.

Report security vulnerabilities through GitHub's private vulnerability reporting feature. Use synthetic examples when reporting issues.

## Contributing

Bug reports, suggestions and pull requests are welcome. Changes should preserve archival integrity and include regression tests where appropriate.

Contributions are licensed under AGPL-3.0-only. Please sign off commits using `git commit -s` in accordance with the [Developer Certificate of Origin](https://developercertificate.org/).

## License

Email Archiver is licensed under the GNU Affero General Public License v3.0 (`AGPL-3.0-only`). See [LICENSE](LICENSE).

Third-party dependencies remain subject to their respective licenses. PyMuPDF is used under its AGPL licensing option.

The application license does not govern the ownership or confidentiality of user-supplied correspondence, attachments or generated archival documents.
