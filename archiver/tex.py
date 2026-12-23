# SPDX-License-Identifier: AGPL-3.0-only
"""TeX escaping, archival document styling and bounded XeLaTeX execution."""
from __future__ import annotations

from pathlib import Path

from tqdm.auto import tqdm
import re
import shutil
import subprocess
import sys
import unicodedata

from . import config
TEX_ESC = {'\\': r'\textbackslash{}', '{': r'\{', '}': r'\}', '$': r'\$', '&': r'\&', '#': r'\#', '%': r'\%', '_': r'\_', '^': r'\textasciicircum{}', '~': r'\textasciitilde{}', '<': r'\textless{}', '>': r'\textgreater{}'}

ARCHIVE_PREAMBLE = r'''\documentclass[11pt,letterpaper]{article}
\usepackage[letterpaper,top=1.05in,bottom=1.0in,left=1in,right=1in,headheight=15pt,headsep=16pt,footskip=30pt]{geometry}
\usepackage{fontspec}
\setmainfont{Liberation Serif}[Ligatures=NoCommon]
\setsansfont{Liberation Sans}[Ligatures=NoCommon]
\setmonofont{DejaVu Sans Mono}[Scale=0.83,Ligatures=NoCommon]
\usepackage{xcolor,fancyhdr,lastpage,needspace,enumitem,graphicx}
\usepackage[normalem]{ulem}
\setlist{itemsep=2pt,topsep=5pt,parsep=1pt,partopsep=0pt}
\usepackage[hidelinks,unicode]{hyperref}
\definecolor{muted}{gray}{0.35}
\pagestyle{fancy}
\fancyhf{}
\fancyhead[L]{\sffamily\footnotesize\bfseries EMAIL CORRESPONDENCE}
\fancyhead[R]{\sffamily\footnotesize \RecordID}
\fancyfoot[L]{\sffamily\footnotesize\color{muted} Archival Rendering\enspace|\enspace\RecordID}
\fancyfoot[R]{\sffamily\footnotesize Page \thepage\ of \pageref*{LastPage}}
\renewcommand{\headrulewidth}{0.45pt}
\renewcommand{\footrulewidth}{0.35pt}
\setlength{\parindent}{0pt}
\setlength{\parskip}{0pt}
\setlength{\emergencystretch}{3em}
\raggedright
\tracinglostchars=2
\newcommand{\recordfield}[2]{\par\smallskip\hangindent=1.40in\hangafter=1\noindent\makebox[1.40in][l]{\sffamily\small\bfseries #1}#2\par}
\newcommand{\recordsection}[1]{\par\needspace{4\baselineskip}\vspace{15pt}{\sffamily\large\bfseries #1\par}\vspace{4pt}\hrule\vspace{8pt}}
\newcommand{\recordnote}[1]{{\sffamily\small\color{muted}#1\par}\smallskip}
\newcommand{\parttitle}[1]{\par\needspace{5\baselineskip}\vspace{9pt}{\sffamily\bfseries #1\par}\smallskip}
'''


def display_safe(value: object) -> str:
    """Expose control and direction-changing characters as visible Unicode labels."""
    # Never silently remove control characters or directional overrides.
    return ''.join(c if c in '\n\r\t' or unicodedata.category(c) not in ('Cc', 'Cf', 'Cs')
                   else f'[U+{ord(c):04X}]' for c in str(value))


def archive_escape(value: object) -> str:
    """Escape untrusted text for TeX and allow line breaks within long identifiers."""
    # Escaping occurs on every untrusted string, including filenames and headers.
    value = display_safe(value).replace('\r\n', '\n').replace('\r', '\n').expandtabs(4)
    # Preserve multiple spaces visibly; normal single spaces permit wrapping.
    out = []
    for token in re.split(r'( +|\n)', value):
        if token == '\n':
            out.append(r'\space{}')
        elif token.startswith(' '):
            out.append(' ' if len(token) == 1 else r'\hspace*{0.25em}\allowbreak{}' * len(token))
        else:
            for i, c in enumerate(token):
                out.append(TEX_ESC.get(c, c))
                if len(token) > 30 and (i + 1) % 12 == 0:
                    out.append(r'\allowbreak{}')
    return ''.join(out)


def field(label: str, value: object) -> str:
    """Render one labelled metadata field with both its label and value escaped."""
    return r'\recordfield{' + archive_escape(label) + '}{' + archive_escape(value) + '}'


def para_lines(text: object, technical: bool = False) -> list[str]:
    """Keep source line boundaries in plain text and monospaced technical appendices."""
    # Render line boundaries; wrapping of long lines is a presentation change.
    out = [r'\begingroup\small\ttfamily' if technical else r'\begingroup\normalsize\setlength{\baselineskip}{14pt}']
    for line in display_safe(text).replace('\r\n', '\n').replace('\r', '\n').split('\n'):
        out.append(r'\noindent\strut ' + archive_escape(line) + r'\par' if line else r'\vspace{0.65\baselineskip}')
    out.append(r'\endgroup')
    return out


def compile_archive(tex: Path, record: dict) -> None:
    """Compile twice to resolve page references and collect typesetting warnings."""
    # Run beside the generated TeX so all intermediate files stay in staging.
    # The document contains external mail content, so shell escape stays off.
    engine = shutil.which('xelatex')
    if not engine:
        raise RuntimeError('XeLaTeX not on PATH; source saved.')
    for _ in range(2):
        proc = subprocess.run([engine, '-no-shell-escape', '-interaction=nonstopmode', '-halt-on-error', tex.name], cwd=tex.parent, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=config.COMPILE_TIMEOUT_SECONDS)
        if proc.returncode:
            raise RuntimeError('XeLaTeX failed:\n' + proc.stdout.decode(errors='replace')[-4000:])
    log = tex.with_suffix('.log').read_text(errors='replace')
    issues = [line for line in log.splitlines() if 'Missing character:' in line or 'Overfull \\hbox' in line or 'Overfull \\vbox' in line or 'undefined references' in line]
    record['typesetting_warnings'] = issues
    if issues:
        tqdm.write(f'WARNING: {record["record_id"]}: {len(issues)} typesetting issue(s); inspect manifest and record.log.', file=sys.stderr)
    for ext in ('.aux', '.out'):
        tex.with_suffix(ext).unlink(missing_ok=True)


