# Email Correspondence Archiver

A local Python application that preserves original EML messages and their extracted attachments, and produces a single searchable, tagged chronological correspondence PDF. The PDF is a condensed reading copy; the original EML bytes remain authoritative. The application verifies source and attachment integrity, the projected message content, and the application of recorded historical omissions before publishing an archive.

## Installation

Use Python 3.10 or newer and an isolated virtual environment. The pinned Python dependencies, native Typst binding, five templates, and reviewed Liberation/DejaVu font resources are installed with the application. No separate typesetting program, system font installation, or network access during rendering is required.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
python -m pip check
```

On Linux or macOS, activate with `source .venv/bin/activate`. This is a release candidate (0.1.0rc1); the full operating-system and Python-version matrix must pass before claiming cross-platform qualification.

Run the application with the same Python environment used for installation. In PowerShell, these commands explicitly select the project environment even if an editor has selected a different interpreter:

```powershell
.\.venv\Scripts\python.exe -m pip install .
.\.venv\Scripts\python.exe email_archiver.py
```

An activated prompt does not change an explicitly named executable: `C:\Python314\python.exe email_archiver.py` uses that system Python, not `.venv`. In an editor, select `.venv\Scripts\python.exe` as the Python interpreter before using its Run button. The archiver reports the active interpreter if its qualified Typst binding is missing or has the wrong version.

## Build and verify

From a source checkout, put exported `.eml` messages in `emails/` or supply their directory explicitly. Keep input files unchanged after archiving. Choose a new input folder for a collection that has an older archive contract.

```powershell
email-archiver "C:\path\to\emails"
email-archiver --verify "C:\path\to\emails\outputs"
```

Equivalent source-checkout commands use `python email_archiver.py` in place of `email-archiver`. From Python, use `archiver.workflow.build_archive(input_dir)` and `archiver.storage.verify_archive(archive_dir)`. Build returns the archive path; verification returns `True` or raises a diagnostic error. CLI failures return exit code 2.

The output contains only:

```text
outputs/
  YYYY-MM-DD_ChainSubject_FullCorrespondence.pdf
  00 – Raw EML Files/
  01 - Attachments/
  manifest.json
```

The PDF name uses the latest valid source date in UTC and the normalized chain subject. The index uses physical page ranges, links and bookmarks. Unknown dates sort last; ambiguous collections use `MultipleSubjects`. The manifest records source identities, file hashes, recorded historical decisions and omission-range fingerprints, rendering resource identities and verification results. It contains private correspondence metadata and must be protected like the original mail.

## Updating a collection

Add new EML files alongside the original inputs and repeat the build. Existing sequence IDs remain stable. Modified or missing previously archived inputs are rejected. Byte-identical new exports are skipped during updates. An unchanged collection with unchanged settings is verified and left untouched. A successful update rotates the verified predecessor into `outputs-0001`, `outputs-0002`, and so on. Failed generation retains a private `.archive-stage-*` directory with an incomplete manifest. It never intentionally publishes an incomplete archive.

Configuration changes affecting documentary output require deliberate authorization:

```powershell
email-archiver "C:\path\to\emails" --authorize-config-rebuild
```

`--rebuild-unchanged` explicitly forces regeneration and also authorizes configuration changes. Review settings before using it. On Windows, close PDF viewers and Explorer preview panes if rotation is denied. Check permissions and retry; do not manually edit the manifest or rename its tracked files. A publication lock left by an interrupted process may require inspection after confirming no build is running.

**Contract:** schema 9.0, layout 3, native renderer contract 4. Earlier archive contracts are deliberately unsupported. Preserve them separately and rebuild from original EML files in a new input directory. Use the original software checkpoint if their old verifier is needed.

## Collection settings

`archiver/config.py` documents the available settings and defaults. For a source checkout, optional `local_config.json` beside `email_archiver.py` is loaded at startup. Use `local_config.example.json` as a template for private sender aliases, acronyms, signature-image decisions, preservation overrides and historical settings. Do not commit private configuration. The library supports changing settings before calling `build_archive`; settings are process-global, so do not change them during a build or run concurrent builds with different settings in one process. Pass an explicit input directory when using an installed package outside the checkout.

Installed users can select reviewed historical settings explicitly, without editing installed package files. For example, only when the collection justifies this timezone:

```powershell
email-archiver "C:\path\to\emails" --historical-policy outlook-v1 --historical-timezone America/New_York
```

These options override settings loaded at startup for the build. Repeat them on updates; changing interpretation settings for an existing archive requires rebuild authorization. Without an explicitly justified timezone, leave the timezone unset (use `--no-historical-timezone` to clear one loaded at startup): naive dates that cannot be corroborated are retained for review. Verification uses the settings recorded in the archive, not these options. The installed package searches for `local_config.json` beside its installed entry-point module, not in the input folder or current directory.

The equivalent Python invocation sets `config.HISTORICAL_EQUIVALENCE_POLICY` and `config.HISTORICAL_TIMEZONE` before calling `build_archive`. Importing the workflow first does not freeze these settings.

- `HISTORICAL_EQUIVALENCE_POLICY`: `legacy` (conservative default) or `outlook-v1` for reviewed Outlook formatting equivalence. These are historical interpretation policies, independent of the rendering system.
- `HISTORICAL_TIMEZONE`: optional IANA zone for interpreting naive historical dates under `outlook-v1`; use only when the source collection justifies it.
- `OMIT_VERIFIED_QUOTES`: controls redundant historical passages in the reading copy, never original EML bytes.
- `SIGNATURE_IMAGE_MODE`: hide, list or render reviewed signature images. Substantive images remain subject to the ordinary documentary checks.
- `PRESERVE_*`: overrides omission. Applied `MANUAL_OMIT_SEGMENTS` require a reviewer, ISO review date and reason in `MANUAL_OMIT_AUTHORIZATIONS`; blocking safeguards still apply.
- `SEQUENCE_PATTERN` and `SEQUENCE_WIDTH`: initial sequence allocation rules. Subsequent builds preserve the recorded identities. For chronologically assigned IDs when exported filenames contain incidental numeric suffixes, choose a pattern that matches only intentional sequence labels.
- `MASTER_SUBJECT_OVERRIDE`: explicit collection title, normalized into the master filename.
- `TYPST_FONT_DIR`: optional reviewed font set with a matching lock. `None` selects packaged fonts. System-font discovery remains disabled.

Uncertain or modified historical passages are retained unless an explicitly authorized and permitted manual decision applies. Warnings indicate items requiring review; `completed_with_warnings` is a valid verified archive status. Mandatory source, rendering and integrity failures prevent publication. The verifier reuses archived interpretation settings; it verifies the recorded cuts against the source and master, and does not claim to independently prove every historical-equivalence eligibility decision.

## Development and distribution

```powershell
python -m pip install . -r requirements-dev.txt
python -m pytest -q
```

Tests use synthetic correspondence. Mechanical publication tests replace the compiler and PDF auditor, while native tests exercise the actual compiler and semantic checks. The frozen synthetic bidi controls test physical PDF text reconstruction. Do not treat skipped native tests as a successful renderer qualification. If pytest's default temporary directory is inaccessible on Windows, choose a fresh dedicated `--basetemp` outside the repository.

The reviewed font resources are part of the application package, with their upstream licenses and SHA-256 inventory. `tools/prepare_font_resources.py` is a developer-only preparation tool for refreshing missing resources from pinned releases; ordinary package installations do not run it. Do not replace locked font files without explicitly reviewing the changed render behavior.

Prepare an offline wheelhouse on the intended OS, architecture and Python version:

```powershell
python tools/typst_wheelhouse.py prepare C:\path\to\new-wheelhouse
python tools/typst_wheelhouse.py verify C:\path\to\new-wheelhouse
python tools/typst_wheelhouse.py install C:\path\to\new-wheelhouse
```

The last command requires an activated virtual environment; it installs the exact recorded local wheels without an index. Prepare separate wheelhouses for different targets. Normal rendering is local; HTML is treated as document data, not executable code, and remote resources are not fetched.

See [ARCHITECTURE.md](ARCHITECTURE.md) for responsibilities, verification boundaries and maintenance constraints. The PDF tagging checks are not formal PDF/UA or PDF/A certification. File fingerprints are integrity checks against the manifest, not a digital signature authenticating the collection or its origin.

## License and contributions

Application source: AGPL-3.0-only; see [LICENSE](LICENSE). Packaged fonts retain their respective upstream redistribution licenses in `archiver/typst_rendering/font_resources`. Contributions should include tests for changed behavior and a Developer Certificate of Origin sign-off (`git commit -s`). Keep private mail, archive outputs, private settings and engineering review material out of commits.
