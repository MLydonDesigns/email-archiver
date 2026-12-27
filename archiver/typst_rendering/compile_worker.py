# SPDX-License-Identifier: AGPL-3.0-only
"""Run a single trusted Typst template in an isolated child process."""
import json
import sys
import typst

if __name__=='__main__':
    source, output, options = sys.argv[1:]
    _, warnings=typst.compile_with_warnings(source,output=output,**json.loads(options))
    print(json.dumps([str(w) for w in warnings],ensure_ascii=True), flush=True)
