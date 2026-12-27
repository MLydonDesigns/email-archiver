# SPDX-License-Identifier: AGPL-3.0-only
"""Verify the native archive contract independently of its saved pass flags.

No compiler or installed font set is required for verification. The contract
uses preserved originals and recorded decisions, not regenerated PDFs.
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf
from pypdf.errors import PdfReadError

from .. import config
from .compiler import QUALIFIED_BINDING, template_fingerprint
from .lineage import (CONTRACT_VERSION, EXPANDED_CONTRACT_VERSION, MASTER_CONTRACT_VERSION, SOURCES_FOLDER,
                      archive_path, digest, json_digest, read_json)
from .pipeline import _prepare, _render_model, _tag_checks
from .pdf_audit import check_document, compact, ordered_match, passed, layout_violations
from .native_master import check_native_master
from .omission_certificate import certify
from .tag_audit import audit_tags


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _assets(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): digest(p.read_bytes())
            for p in root.rglob('*') if p.is_file()}


def _verify_index(path: Path, ranges: list[dict]) -> dict:
    with pymupdf.open(path) as pdf:
        text = compact(''.join(page.get_text() for page in pdf))
        expected = [v for row in ranges for v in (row['sequence'], row['date'], row['sender'], row['subject'],
                    str(row['start']) if row['start'] == row['end'] else f"{row['start']}–{row['end']}")]
        checks = {'standalone_index_page_count': len(pdf) == ranges[0]['start'] - 1,
                  'standalone_index_rows': ordered_match(text, expected),
                  'standalone_index_bounds': not layout_violations(pdf)}
    checks.update({'index_' + key: value for key, value in audit_tags(path)['checks'].items()})
    return checks


def _verify(root: Path, manifest: dict, inventory: dict) -> None:
    contract = manifest['renderer_artifacts']
    if type(contract['contract_version']) is int and contract['contract_version'] == MASTER_CONTRACT_VERSION:
        from .master_archive import verify_master_archive
        verify_master_archive(root, manifest, inventory)
        return
    support = root / config.SUPPORT_DIR
    sources = support / SOURCES_FOLDER
    relative = sources.relative_to(root).as_posix()
    version = contract['contract_version']
    _require(type(version) is int and version in (EXPANDED_CONTRACT_VERSION, CONTRACT_VERSION),
             'Unknown native rendering contract')
    expanded = version == EXPANDED_CONTRACT_VERSION
    if expanded:
        _require(contract['source_directory'] == relative, 'Incorrect expanded native source contract')
    else:
        _require('source_directory' not in contract and not sources.exists(),
                 'Compiler sources must not be retained in a compact native archive')
        _require(not (support / 'Verification' / 'converter.py').exists() and
                 not (support / 'Verification' / 'archiver').exists(),
                 'Converter snapshot in compact native archive')
    _require(not (support / 'LaTeX Sources').exists(), 'Legacy sources in native layout')
    expected_paths = {}
    for row in manifest['messages']:
        sequence = row['sequence']
        reading = 'reading-' + sequence
        _require(row.get('individual_tex_path') is None and row.get('full_tex_path') is None,
                 'Legacy TeX pointer in native layout')
        if expanded:
            _require(row['individual_source_path'] == f'{relative}/{reading}.render.json', 'Incorrect reading source pointer')
            _require(row['full_source_path'] == f'{relative}/complete-{sequence}-001.render.json', 'Incorrect complete source pointer')
        else:
            _require(row.get('individual_source_path') is None and row.get('full_source_path') is None,
                     'Compiler source pointer in compact native archive')
        expected_paths[reading] = row['individual_pdf_path']
        complete = support / 'Complete Records' / row['slug']
        for i, record in enumerate(row['records'], 1):
            key = f'complete-{sequence}-{i:03d}'
            expected_paths[key] = (complete / record['record_id'] / 'record.pdf').relative_to(root).as_posix()
    _require(contract['documents'] == expected_paths, 'Native document inventory differs from record inventory')
    _require(contract['index_pdf'] == (support / 'Volume_Index.pdf').relative_to(root).as_posix(), 'Incorrect native index pointer')
    _require(all(path in inventory for path in expected_paths.values()) and contract['index_pdf'] in inventory,
             'Missing native PDF artifact')
    paths = {name: archive_path(root, path) for name, path in expected_paths.items()}
    master = archive_path(root, manifest['master_pdf_path'])
    if expanded:
        saved_report = read_json(sources / 'report-private.json')
        _require(saved_report['status'] == 'qualified candidate; not published', 'Candidate was not qualified')
        _require(all(passed(entry) and not entry.get('compiler_warnings') for entry in saved_report['documents'].values()) and
                 passed(saved_report['master']) and not saved_report['master'].get('compiler_warnings'), 'Recorded rendering qualification is incomplete')
        environment = saved_report['environment']
        templates = saved_report['templates']
        font_lock = read_json(sources / 'font-lock.json')
        _require(font_lock['version'] == 1 and {entry['file']: entry['sha256'] for entry in environment['fonts']} == font_lock['files'],
                 'Font provenance disagrees with the recorded lock')
    else:
        runtime = read_json(support / 'Verification' / 'runtime_environment.json')
        _require(runtime['renderer'] == 'typst' and runtime['layout_version'] == config.TYPST_LAYOUT_VERSION,
                 'Incorrect native runtime provenance')
        environment = runtime['typst_environment']
        templates = runtime['typst_templates']
    _require(environment['font_policy'] == 'explicit directories' and environment['pdf_tags'] == 'required' and environment['typst'] == QUALIFIED_BINDING,
             'Uncontrolled native rendering environment')
    font_files = {entry['file']: entry['sha256'] for entry in environment['fonts']}
    _require(bool(font_files) and len(font_files) == len(environment['fonts']) and
             json_digest(font_files) == contract['font_fingerprint'] == manifest['settings']['typst_font_fingerprint'],
             'Font provenance disagrees with the recorded lock')
    _require(set(templates) == {'style.typ', 'content.typ', 'record.typ', 'document.typ',
                                'index-body.typ', 'index.typ', 'master.typ'}, 'Missing template provenance')
    if expanded:
        for name, expected in templates.items():
            _require(digest((sources / name).read_bytes()) == expected, 'Template fingerprint mismatch')
        _require(template_fingerprint(sources, environment['typst']) == contract['template_fingerprint'],
                 'Template fingerprint mismatch')
    _require(json_digest({'typst': environment['typst'], 'templates': templates}) == contract['template_fingerprint'] ==
             manifest['settings']['typst_template_fingerprint'], 'Template/binding fingerprint disagrees')
    # Re-project from the verified archive, not from the compiler's input JSON.
    with TemporaryDirectory(prefix='email-archiver-verify-') as temp:
        scratch = Path(temp)
        collection = _prepare(root, scratch, manifest, digest((root / 'manifest.json').read_bytes()))
        if expanded:
            saved_plan = read_json(sources / 'preparation.json')
            _require(saved_report['source_manifest_sha256'] == saved_plan['manifest_sha256'], 'Preparation source-manifest digest differs')
            _require(all(saved_plan[k] == collection.plan[k] for k in ('records', 'applied_omissions')),
                     'Recorded preparation differs from source inventory')
            _require(json_digest(read_json(sources / 'omission-lineage-private.json')) == json_digest(collection.lineage) and
                     json_digest(read_json(sources / 'cut-integrity-private.json')) == json_digest(collection.cuts),
                     'Historical lineage or cut reconstruction differs')
            _require(_assets(scratch / 'assets') == _assets(sources / 'assets'), 'Projected assets differ from source')
        else:
            fingerprint = json_digest({item['name']: json_digest(item['document']) for item in collection.documents})
            _require(fingerprint == contract['projection_sha256'], 'Native source projection fingerprint disagrees')
        assets = scratch / 'assets'
        reports = {}
        originals = {}
        models = {}
        for item in collection.documents:
            name, document = item['name'], item['document']
            if expanded:
                _require(json_digest(read_json(sources / (name + '.json'))) == json_digest(document), 'Source projection mismatch: ' + name)
                model, _ = _render_model(document)
                _require(json_digest(read_json(sources / (name + '.render.json'))) == json_digest(model), 'Render model mismatch: ' + name)
                models[name] = model
            actual = check_document(paths[name], document, assets)
            _tag_checks(paths[name], [document], actual)
            _require(passed(actual), 'Native documentary checks failed: ' + name)
            originals[name] = document
            reports[name] = actual
        _require(set(reports) == set(paths), 'Incomplete native document inventory')
        if expanded:
            _require(set(reports) == set(saved_report['documents']), 'Incomplete native report inventory')
        for row in manifest['messages']:
            _require(reports['reading-' + row['sequence']]['pages'] == row['individual_pages'], 'Incorrect standalone page count')
        ranges = [{'sequence': row['sequence'], 'subject': row['subject'], 'sender': row['from'] or '(not supplied)',
                   'date': row['date_original'] or '(not supplied)', 'start': row['volume_start_page'],
                   'end': row['volume_end_page']} for row in manifest['messages']]
        ordered = ['reading-' + row['sequence'] for row in ranges]
        if expanded:
            _require(json_digest(read_json(sources / 'master.json')) == json_digest({'ranges': ranges, 'documents': [models[n] for n in ordered]}),
                     'Native master source model differs from the manifest')
            _require(json.loads((sources / 'data.json').read_text(encoding='utf-8')) == ranges, 'Index source model differs')
        master_report = check_native_master(master, ranges, [originals[n] for n in ordered], assets)
        _tag_checks(master, [originals[n] for n in ordered], master_report)
        master_report['checks'].update(_verify_index(archive_path(root, contract['index_pdf']), ranges))
        _require(passed(master_report), 'Native master or index documentary checks failed')
        certificates = certify(collection.plan, collection.documents, {'documents': reports, 'master': master_report},
                               scratch, collection.lineage, collection.cuts, pdf_paths=paths, master_path=master)
        _require(certificates['summary']['pass'], 'Native omission application checks failed')
        if expanded:
            _require(json_digest(certificates) == json_digest(read_json(sources / 'omission-certificate-private.json')) and
                     certificates['summary'] == read_json(sources / 'omission-application-summary.json'), 'Native omission certificates disagree')
        else:
            _require(json_digest(certificates) == contract['omission_certificate_sha256'],
                     'Native omission certificate fingerprint disagrees')
        _require(certificates['summary']['application_verified'] == contract['omission_applications_verified'] == manifest['omission_count'],
                 'Native omission verification count disagrees')
        for row in manifest['messages']:
            _require(row['typst_application_verified'] == sum(d['applied'] for d in row['quotation_decisions']), 'Per-record omission count disagrees')


def verify_native_artifacts(root: Path, manifest: dict, inventory: dict, errors: list[str]) -> None:
    """Translate native contract violations into the existing verifier vocabulary."""
    try:
        _verify(root, manifest, inventory)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError, AttributeError, PdfReadError) as exc:
        errors.append(f'Native Typst verification failed: {exc}')
