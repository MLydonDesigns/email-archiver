# SPDX-License-Identifier: AGPL-3.0-only
"""Bounded, isolated Typst compilation with a required tagging policy."""
from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
import json
import math
import re
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

import pymupdf

from .tag_audit import audit_tags
from .pdf_audit import passed
from .lineage import digest, json_digest

QUALIFIED_BINDING = '0.15.2'
WORKER = Path(__file__).with_name('compile_worker.py')


def template_fingerprint(templates: Path, binding: str = QUALIFIED_BINDING) -> str:
    """Identify the rendering template set and pinned native binding."""
    return json_digest({'typst': binding, 'templates': {
        path.name: digest(path.read_bytes()) for path in sorted(templates.glob('*.typ'))}})


class TypstCompilationError(RuntimeError):
    """The native compiler or its process protocol failed."""


@dataclass(frozen=True)
class TypstCompiler:
    """Compile trusted templates in a child process; never fall back to untagged PDFs.

    An omitted font directory selects the packaged, locked resource set.
    System font discovery is always disabled.
    """

    timeout: float = 300
    font_dirs: tuple[Path, ...] = ()
    max_data_bytes: int = 32 * 1024 * 1024
    max_pdf_bytes: int = 128 * 1024 * 1024
    max_pages: int = 500

    def __post_init__(self) -> None:
        """Validate resource limits and resolve explicit local font paths before any child process."""
        if type(self.timeout) not in (float, int) or not math.isfinite(self.timeout) or self.timeout <= 0:
            raise ValueError('Compiler timeout must be finite and positive')
        for limit in (self.max_data_bytes, self.max_pdf_bytes, self.max_pages):
            if type(limit) is not int or limit <= 0:
                raise ValueError('Compiler resource limits must be positive integers')
        from .fonts import load_font_lock
        paths = tuple(Path(p).resolve(strict=True) for p in self.font_dirs) if self.font_dirs else (load_font_lock().directory,)
        if any(not p.is_dir() for p in paths):
            raise ValueError('Font paths must be directories')
        object.__setattr__(self, 'font_dirs', paths)

    def environment(self) -> dict:
        """Report actual binding version and explicit font-file identities (if any)."""
        try:
            installed = version('typst')
        except PackageNotFoundError as exc:
            raise TypstCompilationError(
                f'The qualified typst binding is missing from the Python interpreter running this archive: {sys.executable}. '
                'Run the archiver with the Python environment where you installed it, or install the project '
                f'into this interpreter with "{sys.executable}" -m pip install <path-to-email-archiver-project>.'
            ) from exc
        if installed != QUALIFIED_BINDING:
            raise TypstCompilationError(
                f'Expected typst {QUALIFIED_BINDING}; found {installed} in {sys.executable}. '
                'Run the archiver with the Python environment where you installed it, or reinstall the project '
                f'into this interpreter with "{sys.executable}" -m pip install <path-to-email-archiver-project>.'
            )
        fonts = []
        for index, directory in enumerate(self.font_dirs):
            for path in sorted(directory.rglob('*')):
                if path.is_file() and path.suffix.lower() in {'.ttf', '.otf', '.ttc', '.otc'}:
                    fonts.append({'directory_index': index, 'file': path.relative_to(directory).as_posix(),
                                  'sha256': digest(path.read_bytes())})
        if not fonts:
            raise TypstCompilationError('No font files in supplied font directories')
        return {'typst': installed, 'pdf_tags': 'required', 'embedded_fonts': 'provided by pinned Typst binding', 'font_policy':
                'explicit directories', 'fonts': fonts,
                'timeout_seconds': self.timeout, 'max_data_bytes': self.max_data_bytes,
                'max_pdf_bytes': self.max_pdf_bytes, 'max_pages': self.max_pages}

    def compile(self, folder: Path, source: str, output: str) -> list[str]:
        """Compile a local trusted template, verify the worker reply and output limits."""
        folder = folder.resolve(strict=True)
        for name, suffix in ((source, '.typ'), (output, '.pdf')):
            if Path(name).name != name or Path(name).suffix != suffix:
                raise ValueError('Compiler inputs must be simple local filenames')
        source_path, pdf_path = folder / source, folder / output
        if not source_path.is_file() or source_path.is_symlink() or pdf_path.exists() or pdf_path.is_symlink():
            raise TypstCompilationError('Missing template or pre-existing PDF output')
        data_name = 'master.json' if source == 'master.typ' else 'document.json'
        data = folder / data_name
        if data.exists() and data.stat().st_size > self.max_data_bytes:
            raise TypstCompilationError('Document data exceeds configured limit')
        options = {'root': str(folder), 'pdf_tags': True,
                   'font_paths': [str(p) for p in self.font_dirs], 'ignore_system_fonts': True}
        try:
            result = subprocess.run(
                [sys.executable, '-I', str(WORKER), str(source_path), str(pdf_path), json.dumps(options)],
                cwd=folder, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=self.timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise TypstCompilationError('Typst worker could not finish') from exc
        if result.returncode:
            raise TypstCompilationError('Typst worker failed: ' + result.stderr[-8000:])
        try:
            warnings = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise TypstCompilationError('Invalid compiler warning response') from exc
        if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
            raise TypstCompilationError('Compiler warnings must be an array of strings')
        if not pdf_path.is_file() or pdf_path.is_symlink() or pdf_path.stat().st_size > self.max_pdf_bytes:
            raise TypstCompilationError('Compiler output missing or exceeds configured limit')
        try:
            with pymupdf.open(pdf_path) as pdf:
                if not 0 < len(pdf) <= self.max_pages:
                    raise TypstCompilationError('Compiler output exceeds page limit or is empty')
        except (ValueError, RuntimeError) as exc:
            raise TypstCompilationError('Invalid compiler PDF output') from exc
        return warnings

    def smoke_test(self) -> None:
        """Check the installed compiler, fonts, tagging and worker protocol before rendering."""
        self.environment()
        with TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'smoke.typ').write_text(
                '#set document(title: "Compiler smoke test")\n= Compiler smoke test\n'
                '#text(font: "Liberation Serif")[Serif] #text(font: "Liberation Sans")[Sans] #text(font: "DejaVu Sans Mono")[Mono]',
                encoding='utf-8',
            )
            warnings = self.compile(folder, 'smoke.typ', 'smoke.pdf')
            if warnings or not passed(audit_tags(folder / 'smoke.pdf')):
                raise TypstCompilationError('Compiler smoke test failed tagging or warning checks')
            with pymupdf.open(folder / 'smoke.pdf') as pdf:
                names = [re.sub(r'[^a-z0-9]', '', f[3].lower()) for page in pdf for f in page.get_fonts()]
            required = ('liberationserif', 'liberationsans', 'dejavusansmono')
            if any(not any(family in name for name in names) for family in required):
                raise TypstCompilationError('Compiler smoke test did not embed all required font families')
