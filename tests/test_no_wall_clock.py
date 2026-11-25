"""Guard: only app/clock.py may read real time.

Everything else gets a Clock passed in. Reading the wall clock (or sleeping)
anywhere else would make tests timing-dependent and runs unrepeatable, which
breaks Hypothesis replay. This test turns the rule into a failing build.
"""

import ast
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent / "app"
ALLOWED = {APP_DIR / "clock.py"}

# (module or class name, attribute) pairs that read real time or wait on it.
FORBIDDEN_CALLS = {
    ("datetime", "now"),
    ("datetime", "utcnow"),
    ("datetime", "today"),
    ("date", "today"),
    ("time", "time"),
    ("time", "time_ns"),
    ("time", "monotonic"),
    ("time", "perf_counter"),
    ("time", "sleep"),
}
FORBIDDEN_IMPORTS = {
    "time": {"time", "time_ns", "monotonic", "perf_counter", "sleep"},
}


def find_violations(source: str) -> list[str]:
    violations = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            name = owner.attr if isinstance(owner, ast.Attribute) else getattr(owner, "id", None)
            if (name, node.func.attr) in FORBIDDEN_CALLS:
                violations.append(f"line {node.lineno}: {name}.{node.func.attr}()")
        if isinstance(node, ast.ImportFrom) and node.module in FORBIDDEN_IMPORTS:
            for alias in node.names:
                if alias.name in FORBIDDEN_IMPORTS[node.module]:
                    violations.append(f"line {node.lineno}: from {node.module} import {alias.name}")
    return violations


def test_no_wall_clock_outside_clock_module():
    problems = []
    for path in sorted(APP_DIR.rglob("*.py")):
        if path in ALLOWED:
            continue
        for violation in find_violations(path.read_text()):
            problems.append(f"{path.relative_to(APP_DIR.parent)} {violation}")
    assert not problems, "Use the injected Clock instead:\n" + "\n".join(problems)


def test_guard_catches_the_usual_suspects():
    # Proves the guard itself works, so a pass above means something.
    bad = """
import time
import datetime as dt
from datetime import datetime, date
from time import sleep
datetime.now()
dt.datetime.utcnow()
date.today()
time.time()
"""
    assert len(find_violations(bad)) == 5
