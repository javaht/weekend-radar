from __future__ import annotations

import ast
import json
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from typing import Any, Optional

ALLOWED_MODULES = frozenset(
    {
        "math",
        "statistics",
        "json",
        "collections",
        "datetime",
        "itertools",
        "functools",
        "re",
        "decimal",
        "fractions",
        "operator",
    }
)

_FORBIDDEN_NAMES = frozenset(
    {
        "open",
        "exec",
        "eval",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "breakpoint",
        "input",
        "memoryview",
        "type",
        "object",
        "super",
    }
)

_MAX_CODE_CHARS = 4000
_MAX_AST_NODES = 500
_MAX_STDOUT_CHARS = 4000
_MAX_RESULT_CHARS = 6000


@dataclass(frozen=True)
class SandboxResult:
    ok: bool
    stdout: str = ""
    result: Any = None
    error: str = ""
    error_code: Optional[str] = None
    elapsed_ms: int = 0
    code_lines: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "stdout": self.stdout,
            "result": self.result,
            "error": self.error,
            "error_code": self.error_code,
            "elapsed_ms": self.elapsed_ms,
            "code_lines": self.code_lines,
        }


def validate_sandbox_code(code: str) -> tuple[bool, str, str]:
    """Static AST security check before spawning the isolated Python subprocess."""
    src = (code or "").strip()
    if not src:
        return False, "SANDBOX_EMPTY_CODE", "沙箱代码不能为空。"
    if len(src) > _MAX_CODE_CHARS:
        return (
            False,
            "SANDBOX_CODE_TOO_LONG",
            f"代码长度超出上限（{len(src)} > {_MAX_CODE_CHARS} 字符）。",
        )
    try:
        tree = ast.parse(src, mode="exec")
    except SyntaxError as exc:
        return False, "SANDBOX_SYNTAX_ERROR", f"Python 语法错误：{exc.msg}（第 {exc.lineno} 行）"

    node_count = 0
    for node in ast.walk(tree):
        node_count += 1
        if node_count > _MAX_AST_NODES:
            return (
                False,
                "SANDBOX_CODE_TOO_COMPLEX",
                f"代码 AST 节点数超出安全上限（>{_MAX_AST_NODES}）。",
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".", 1)[0]
                if root_mod not in ALLOWED_MODULES:
                    return (
                        False,
                        "SANDBOX_FORBIDDEN_IMPORT",
                        f"禁止导入模块 '{alias.name}'，仅允许纯计算白名单库。",
                    )
        elif isinstance(node, ast.ImportFrom):
            mod_name = (node.module or "").split(".", 1)[0]
            if not mod_name or mod_name not in ALLOWED_MODULES:
                return (
                    False,
                    "SANDBOX_FORBIDDEN_IMPORT",
                    f"禁止从模块 '{node.module}' 导入，仅允许纯计算白名单库。",
                )
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                return (
                    False,
                    "SANDBOX_FORBIDDEN_ATTR",
                    f"禁止访问双下划线属性 '{node.attr}'。",
                )
        elif isinstance(node, ast.Name):
            if node.id in _FORBIDDEN_NAMES or node.id.startswith("__"):
                return (
                    False,
                    "SANDBOX_FORBIDDEN_CALL",
                    f"禁止使用危险内建符号或函数 '{node.id}'。",
                )
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in _FORBIDDEN_NAMES:
                return (
                    False,
                    "SANDBOX_FORBIDDEN_CALL",
                    f"禁止调用危险函数 '{node.func.id}'。",
                )

    return True, "", ""


_CHILD_RUNNER = r"""
import builtins
import io
import json
import sys
import traceback
from contextlib import redirect_stdout

ALLOWED_MODULES = {
    "math", "statistics", "json", "collections", "datetime",
    "itertools", "functools", "re", "decimal", "fractions", "operator",
}

def _apply_limits(cpu_sec):
    try:
        import resource
        for res_name, limit_val in (
            ("RLIMIT_CPU", (cpu_sec, cpu_sec)),
            ("RLIMIT_FSIZE", (0, 0)),
            ("RLIMIT_NOFILE", (32, 32)),
        ):
            res = getattr(resource, res_name, None)
            if res is not None:
                try:
                    resource.setrlimit(res, limit_val)
                except (ValueError, OSError):
                    pass
    except Exception:
        pass

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    root = (name or "").split(".", 1)[0]
    if level != 0 or root not in ALLOWED_MODULES:
        raise ImportError(f"Module '{name}' is not allowed in sandbox")
    return builtins.__import__(name, globals, locals, fromlist, level)

SAFE_BUILTINS = {
    "__import__": _safe_import,
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
    "enumerate": enumerate, "filter": filter, "float": float, "frozenset": frozenset,
    "int": int, "isinstance": isinstance, "len": len, "list": list, "map": map,
    "max": max, "min": min, "pow": pow, "print": print, "range": range,
    "reversed": reversed, "round": round, "set": set, "slice": slice,
    "sorted": sorted, "str": str, "sum": sum, "tuple": tuple, "zip": zip,
    "True": True, "False": False, "None": None,
}

def _to_json_safe(obj, depth=0):
    if depth > 6:
        return str(obj)
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, dict):
        return {str(k): _to_json_safe(v, depth + 1) for k, v in list(obj.items())[:100]}
    if isinstance(obj, (list, tuple, set)):
        return [_to_json_safe(x, depth + 1) for x in list(obj)[:100]]
    return str(obj)

def main():
    raw = sys.stdin.read()
    payload = json.loads(raw)
    code = payload.get("code", "")
    events = payload.get("events")
    ctx = payload.get("context")
    cpu_sec = max(1, int(payload.get("cpu_sec", 3)))
    _apply_limits(cpu_sec)

    env = {
        "__builtins__": SAFE_BUILTINS,
        "EVENTS": events if isinstance(events, list) else [],
        "CONTEXT": ctx if isinstance(ctx, dict) else {},
        "RESULT": None,
    }
    buf = io.StringIO()
    try:
        compiled = compile(code, "<sandbox>", "exec")
        with redirect_stdout(buf):
            exec(compiled, env, env)
        out_text = buf.getvalue()
        safe_result = _to_json_safe(env.get("RESULT"))
        sys.stdout.write(json.dumps({"ok": True, "stdout": out_text, "result": safe_result}, ensure_ascii=False))
    except Exception as exc:
        sys.stdout.write(json.dumps({
            "ok": False,
            "stdout": buf.getvalue(),
            "error_code": "SANDBOX_RUNTIME_ERROR",
            "error": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False))

if __name__ == "__main__":
    main()
"""


def run_sandboxed_python(
    code: str,
    *,
    events: list[dict[str, Any]] | None = None,
    context: dict[str, Any] | None = None,
    timeout_sec: float = 3.0,
) -> SandboxResult:
    """Validate and execute pure calculation Python code in an isolated subprocess."""
    src = (code or "").strip()
    lines = len(src.splitlines()) if src else 0
    valid, err_code, err_msg = validate_sandbox_code(src)
    if not valid:
        return SandboxResult(
            ok=False,
            error=err_msg,
            error_code=err_code,
            elapsed_ms=0,
            code_lines=lines,
        )

    eff_timeout = max(0.2, min(10.0, float(timeout_sec)))
    payload = json.dumps(
        {
            "code": src,
            "events": list(events or [])[:200],
            "context": dict(context or {}),
            "cpu_sec": max(1, int(eff_timeout) + 1),
        },
        ensure_ascii=False,
    )

    t0 = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="wr_sandbox_") as tmpdir:
            proc = subprocess.run(
                [sys.executable, "-I", "-c", _CHILD_RUNNER],
                input=payload,
                capture_output=True,
                text=True,
                timeout=eff_timeout,
                cwd=tmpdir,
                env={},
            )
    except subprocess.TimeoutExpired:
        elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
        return SandboxResult(
            ok=False,
            error=f"沙箱执行超时（>{eff_timeout:.1f}s），已强制终止。",
            error_code="SANDBOX_TIMEOUT",
            elapsed_ms=elapsed_ms,
            code_lines=lines,
        )
    except Exception as exc:
        elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
        return SandboxResult(
            ok=False,
            error=f"沙箱进程启动失败：{exc}",
            error_code="SANDBOX_INTERNAL_ERROR",
            elapsed_ms=elapsed_ms,
            code_lines=lines,
        )

    elapsed_ms = max(1, int((time.monotonic() - t0) * 1000))
    raw_out = (proc.stdout or "").strip()
    if not raw_out:
        err_detail = (proc.stderr or "").strip()[:300] or f"退出码 {proc.returncode}"
        return SandboxResult(
            ok=False,
            error=f"沙箱未返回结果：{err_detail}",
            error_code="SANDBOX_RUNTIME_ERROR",
            elapsed_ms=elapsed_ms,
            code_lines=lines,
        )

    try:
        parsed = json.loads(raw_out)
    except json.JSONDecodeError:
        return SandboxResult(
            ok=False,
            stdout=raw_out[:_MAX_STDOUT_CHARS],
            error="沙箱输出不是合法 JSON。",
            error_code="SANDBOX_RUNTIME_ERROR",
            elapsed_ms=elapsed_ms,
            code_lines=lines,
        )

    stdout_txt = str(parsed.get("stdout") or "")
    if len(stdout_txt) > _MAX_STDOUT_CHARS:
        stdout_txt = stdout_txt[:_MAX_STDOUT_CHARS] + "...(已截断)"

    if not parsed.get("ok"):
        return SandboxResult(
            ok=False,
            stdout=stdout_txt,
            error=str(parsed.get("error") or "沙箱执行失败"),
            error_code=str(parsed.get("error_code") or "SANDBOX_RUNTIME_ERROR"),
            elapsed_ms=elapsed_ms,
            code_lines=lines,
        )

    res_obj = parsed.get("result")
    try:
        res_serialized = json.dumps(res_obj, ensure_ascii=False)
        if len(res_serialized) > _MAX_RESULT_CHARS:
            res_obj = {"truncated": True, "preview": res_serialized[:_MAX_RESULT_CHARS]}
    except Exception:
        res_obj = str(res_obj)[:_MAX_RESULT_CHARS]

    return SandboxResult(
        ok=True,
        stdout=stdout_txt,
        result=res_obj,
        elapsed_ms=elapsed_ms,
        code_lines=lines,
    )
