from flask import Blueprint, render_template, send_from_directory
from pathlib import Path
import ast
import hashlib
import json
import os
import subprocess
import threading
import time

bp = Blueprint("code_viewer", __name__, url_prefix="/code", template_folder="../templates")

@bp.get("/")
def index():
    return render_template("code_viewer/index.html")

@bp.get("/joint.min.js")
def joint_asset():
    return send_from_directory(Path(__file__).resolve().parent.parent / "static/code/vendor", "joint.min.js")


_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = {"key": None, "rows": [], "built": 0.0}


def _python_index(root):
    """Incrementally reuse a process-local index for active application Python."""
    roots = [root / "home", root / "src"]
    paths = []
    for base in roots:
        if not base.is_dir():
            continue
        for directory, names, files in os.walk(base, followlinks=False):
            names[:] = [n for n in names if n not in {"__pycache__", "venv", "node_modules", "htmlcov", "test-runs"}]
            for name in files:
                if name.endswith(".py"):
                    path = Path(directory) / name
                    try:
                        if not path.is_symlink() and path.stat().st_size <= 1_000_000:
                            paths.append(path)
                    except OSError:
                        pass
    paths.sort()
    signature = []
    for path in paths:
        try:
            st = path.stat()
            signature.append((str(path.relative_to(root)), st.st_size, st.st_mtime_ns, st.st_ino))
        except OSError:
            continue
    cache_key = hashlib.sha256(repr(signature).encode()).hexdigest()
    with _INDEX_LOCK:
        if _INDEX_CACHE["key"] == cache_key:
            return _INDEX_CACHE["rows"]
        cache_file = Path(os.environ.get("CODE_VIEWER_CACHE", "/tmp/bookadaptor-code-index.json"))
        try:
            disk = json.loads(cache_file.read_text(encoding="utf-8"))
            if disk.get("key") == cache_key and isinstance(disk.get("rows"), list):
                _INDEX_CACHE.update(key=cache_key, rows=disk["rows"], built=time.monotonic())
                return _INDEX_CACHE["rows"]
        except (OSError, ValueError, TypeError):
            pass
        records = {}
        for path in paths:
            try:
                rel = path.relative_to(root).as_posix()
                source = path.read_text(encoding="utf-8")
                tree = ast.parse(source, filename=rel)
            except (OSError, UnicodeError, SyntaxError, ValueError):
                continue
            parents = []
            class Visitor(ast.NodeVisitor):
                def visit_ClassDef(self, node):
                    parents.append(node.name); self.generic_visit(node); parents.pop()
                def visit_FunctionDef(self, node): self.function(node)
                def visit_AsyncFunctionDef(self, node): self.function(node)
                def function(self, node):
                    qual = ".".join([*parents, node.name]); ident = rel + "::" + qual
                    calls, stack = [], list(reversed(node.body))
                    while stack and len(calls) < 200:
                        child = stack.pop()
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                            continue
                        if isinstance(child, ast.Call):
                            try: label = ast.unparse(child.func)
                            except Exception: label = type(child.func).__name__
                            calls.append({"name": label, "line": child.lineno})
                        stack.extend(reversed(list(ast.iter_child_nodes(child))))
                    records[ident] = {"id": ident, "name": qual, "file": rel, "line": node.lineno,
                                      "end": getattr(node, "end_lineno", node.lineno), "calls": calls}
                    parents.append(node.name)
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): self.visit(child)
                    parents.pop()
            Visitor().visit(tree)
        by_name = {}
        for row in records.values(): by_name.setdefault(row["name"].split(".")[-1], []).append(row["id"])
        for row in records.values():
            for call in row["calls"]:
                matches = by_name.get(call["name"].split(".")[-1], [])
                call["targets"] = matches if len(matches) == 1 else []
                call["ambiguous"] = len(matches) > 1
        rows = sorted(records.values(), key=lambda r: (r["name"].lower(), r["id"]))
        _INDEX_CACHE.update(key=cache_key, rows=rows, built=time.monotonic())
        try:
            temporary = cache_file.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(json.dumps({"key": cache_key, "rows": rows}, separators=(",", ":")), encoding="utf-8")
            os.replace(temporary, cache_file)
        except OSError:
            pass
        return rows

@bp.get("/api/functions")
def functions():
    from flask import current_app, jsonify
    root = Path(current_app.config.get("POLISH_WORKSPACE") or Path(__file__).resolve().parents[2]).resolve()
    return jsonify(functions=_python_index(root))

@bp.get("/source")
def source():
    from flask import current_app, request, abort
    rel = request.args.get("file", "")
    try:
        root = Path(current_app.config.get("POLISH_WORKSPACE") or Path(__file__).resolve().parents[2]).resolve()
        path = (root / rel).resolve(strict=True)
        if root not in path.parents or path.is_symlink() or not path.is_file() or path.stat().st_size > 2_000_000:
            abort(404)
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError, ValueError):
        abort(404)
    from flask import Response
    import html
    line = max(1, min(int(request.args.get("line", "1")), len(text.splitlines()) or 1))
    escaped = html.escape(text)
    return Response(f"<!doctype html><meta charset=utf-8><title>Source</title><style>body{{margin:24px;font:14px ui-monospace,monospace}}pre{{white-space:pre-wrap}}</style><h2>{html.escape(rel)}:{line}</h2><pre>{escaped}</pre>", mimetype="text/html")
