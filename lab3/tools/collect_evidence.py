"""Measure source transparently and preserve reproducible build evidence."""

import ast
import io
import json
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import tokenize

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "evidence"
OUTPUT.mkdir(exist_ok=True)
rows = []
for path in sorted((ROOT / "code" / "shiji").glob("*.py")) + [ROOT / "code/run.py"]:
    source = path.read_text(encoding="utf-8")
    docs = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if node.body and isinstance(node.body[0], ast.Expr):
                value = node.body[0].value
                if isinstance(value, ast.Constant) and isinstance(value.value, str):
                    docs.update(range(value.lineno, value.end_lineno + 1))
    active = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in (tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE,
                              tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER):
            active.update(range(token.start[0], token.end[0] + 1))
    rows.append({"file": str(path.relative_to(ROOT)).replace("\\", "/"),
                 "physical": len(source.splitlines()), "effective": len(active - docs)})
metrics = {"files": rows, "physical": sum(row["physical"] for row in rows),
           "effective": sum(row["effective"] for row in rows),
           "business_effective_without_desktop": sum(row["effective"] for row in rows
                                                      if not row["file"].endswith("desktop.py")),
           "excluded": "tests, demo.py, report/tools, dependencies, blank lines, comments, docstrings",
           "python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
           "platform": platform.platform()}
assert metrics["business_effective_without_desktop"] > 1500
(OUTPUT / "metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
subprocess.run([sys.executable, "-m", "compileall", "-q", str(ROOT / "code")], check=True)
(OUTPUT / "compile.txt").write_text("python -m compileall -q lab3/code\nexit_code=0\n", encoding="utf-8")
print(json.dumps(metrics, ensure_ascii=False, indent=2))
