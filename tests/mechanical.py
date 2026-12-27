# SPDX-License-Identifier: AGPL-3.0-only
"""Substitutes for compilation and PDF checks; all source and transaction checks remain real."""
import pymupdf
from archiver.storage import write_json
from archiver.typst_rendering.compiler import QUALIFIED_BINDING
from archiver.typst_rendering.fonts import inventory

class MechanicalCompiler:
    """Test double for transaction wiring only; does not perform typesetting."""
    def __init__(self, directory):
        self.directory = directory

    def environment(self):
        return {'typst': QUALIFIED_BINDING, 'pdf_tags': 'required', 'font_policy': 'explicit directories',
                'fonts': [{'file': k, 'sha256': v} for k, v in inventory(self.directory).items()]}

    def smoke_test(self):
        pass

    def compile(self, folder, source, output):
        raise AssertionError('Test uses simulated compilation results')


def _placeholder(path, pages=1, title=None):
    with pymupdf.open() as pdf:
        for _ in range(pages):
            pdf.new_page(width=612, height=792).insert_text((72, 100), 'Transaction test only.')
        if title is not None:
            pdf.set_metadata({"title": title})
        pdf.save(path)


def _mechanical_checks():
    return {'pages': 1, 'checks': {'exact_rendered_body': True, 'tag_marked': True, 'tag_structure_tree': True}}


def _simulated_master(folder, collection, models, compiler, *, title=None):
    ranges = []
    for i, record in enumerate(collection.plan['records'], 2):
        ranges.append({'sequence': record['sequence'], 'subject': record['subject'],
                       'sender': record['from'] or '(not supplied)', 'date': record['date_original'] or '(not supplied)',
                       'start': i, 'end': i})
    write_json(folder / 'master.json', {'ranges': ranges, 'documents': [models['reading-' + r['sequence']] for r in ranges]})
    write_json(folder / 'data.json', ranges)
    _placeholder(folder / 'master.pdf', len(ranges) + 1, title)
    return {'pages': len(ranges) + 1, 'checks': _mechanical_checks()['checks'], 'ranges': ranges,
            'record_checks': {r['sequence']: _mechanical_checks()['checks'] for r in ranges}}


def _simulated_master_audit(path, ranges, documents, assets):
    return {'pages': len(ranges) + 1, 'checks': _mechanical_checks()['checks'], 'ranges': ranges,
            'record_checks': {r['sequence']: _mechanical_checks()['checks'] for r in ranges}}
