"""Restricted Python execution in a subprocess (AST allowlist + rlimits + timeout + minimal env).

LIMITATION: this reduces risk for model-generated snippets but is NOT a hardened boundary for hostile code.
On Windows there are no rlimits (no `resource` module); only the AST allowlist and the timeout apply.
For untrusted multi-tenant use, run the worker in a container/gVisor/Firecracker sandbox without network access."""
import ast
import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from ..config import get_settings

ALLOWED_IMPORTS = {"math", "statistics", "json", "re", "itertools", "collections", "datetime", "decimal", "fractions", "random", "string"}
FORBIDDEN_NAMES = {"eval", "exec", "compile", "open", "__import__", "input", "breakpoint", "globals", "locals", "vars", "getattr", "setattr", "delattr", "memoryview"}

_RUNNER = textwrap.dedent('''
    import sys, json, builtins, io, contextlib
    try:
        import resource
    except ImportError:
        resource = None  # Windows: no rlimits, only the parent timeout applies
    mem, cpu = int(sys.argv[2]) * 1024 * 1024, int(sys.argv[3])
    if resource:
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu))
        resource.setrlimit(resource.RLIMIT_FSIZE, (1_000_000, 1_000_000))
        resource.setrlimit(resource.RLIMIT_NOFILE, (16, 16))
    ALLOWED = set(json.loads(sys.argv[4]))
    real_import = builtins.__import__
    def guarded(name, *a, **k):
        if name.split(".")[0] not in ALLOWED:
            raise ImportError(f"import of '{name}' is not allowed")
        return real_import(name, *a, **k)
    safe = {k: getattr(builtins, k) for k in dir(builtins) if k not in {"open","eval","exec","compile","input","breakpoint","__import__","globals","locals","vars","getattr","setattr","delattr","memoryview","help","exit","quit"}}
    safe["__import__"] = guarded
    code = open(sys.argv[1]).read()
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        exec(compile(code, "<sandbox>", "exec"), {"__builtins__": safe, "__name__": "__sandbox__"})
    sys.stdout.write(out.getvalue()[:20000])
''')


class SandboxError(Exception):
    pass


def check_code(code: str) -> None:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise SandboxError(f"syntax error: {exc.msg}") from exc
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in ALLOWED_IMPORTS:
                    raise SandboxError(f"import of '{alias.name}' is not allowed")
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "").split(".")[0] not in ALLOWED_IMPORTS:
                raise SandboxError(f"import from '{node.module}' is not allowed")
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            raise SandboxError(f"use of '{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute) and node.attr.startswith("__"):
            raise SandboxError("dunder attribute access is not allowed")


def _child_env() -> dict:
    # Windows cannot start a process with a completely empty environment (WinError 87).
    return {"SYSTEMROOT": os.environ.get("SYSTEMROOT", "")} if os.name == "nt" else {}


def run_python(code: str) -> dict:
    settings = get_settings()
    check_code(code)
    with tempfile.TemporaryDirectory() as tmp:
        script, runner = Path(tmp, "snippet.py"), Path(tmp, "runner.py")
        script.write_text(code)
        runner.write_text(_RUNNER)
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(runner), str(script), str(settings.sandbox_memory_mb), str(settings.sandbox_timeout_seconds), json.dumps(sorted(ALLOWED_IMPORTS))],
                capture_output=True, text=True, timeout=settings.sandbox_timeout_seconds + 2, cwd=tmp, env=_child_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise SandboxError("execution timed out") from exc
    if proc.returncode != 0:
        raise SandboxError((proc.stderr.strip().splitlines() or ["execution failed"])[-1][:300])
    return {"stdout": proc.stdout}