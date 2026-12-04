"""AI Harness gate: ruff + reglas AST contra falsos positivos + smoke rápido. Exit != 0 si algo falla."""

import argparse
import ast
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
DEFAULT_PATHS = ["app", "tests", "performance", "mcp_server", "scripts"]
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|API_KEY", re.IGNORECASE)
RULES = {
    "AH001": "wait_for_timeout prohibido: usa expect()/auto-wait de Playwright",
    "AH002": "sleep prohibido: espera un estado concreto, no tiempo fijo",
    "AH003": "verify=False prohibido: confía en la CA interna (SSL_CERT_FILE)",
    "AH004": "assert tautológico: 'x or <constante>' siempre es verdadero",
    "AH005": "float() prohibido para dinero: usa Decimal",
    "AH006": "XPath absoluto prohibido: usa get_by_test_id/get_by_role",
    "AH007": "Secreto hardcodeado: léelo de variables de entorno / OCI Vault",
    "AH008": "except que silencia errores o asserts: re-lanza o elimina el try",
    "AH009": "shell=True prohibido: pasa argumentos como lista",
}


class Checker(ast.NodeVisitor):
    def __init__(self, file: str):
        self.file = file
        self.found: set[tuple[int, str]] = set()

    def add(self, node: ast.AST, rule: str) -> None:
        self.found.add((node.lineno, rule))

    def visit_Call(self, node: ast.Call) -> None:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        rule = {"wait_for_timeout": "AH001", "sleep": "AH002", "float": "AH005"}.get(name)
        if rule:
            self.add(node, rule)
        for kw in node.keywords:
            value = kw.value.value if isinstance(kw.value, ast.Constant) else None
            if kw.arg == "verify" and value is False:
                self.add(node, "AH003")
            if kw.arg == "shell" and value is True:
                self.add(node, "AH009")
        self.generic_visit(node)

    def visit_Assert(self, node: ast.Assert) -> None:
        test = node.test
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
            if any(isinstance(v, ast.Constant) and v.value for v in test.values):
                self.add(node, "AH004")
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        if isinstance(node.value, str):
            if node.value.startswith(("xpath=/", "/html")):
                self.add(node, "AH006")
            if node.value.startswith("eyJ"):
                self.add(node, "AH007")

    def visit_Assign(self, node: ast.Assign) -> None:
        literal = isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) and node.value.value
        if literal and any(isinstance(t, ast.Name) and SECRET_NAME.search(t.id) for t in node.targets):
            self.add(node, "AH007")
        self.generic_visit(node)

    def visit_Try(self, node: ast.Try) -> None:
        guards_assert = any(isinstance(n, ast.Assert) for stmt in node.body for n in ast.walk(stmt))
        for handler in node.handlers:
            reraises = any(isinstance(n, ast.Raise) for n in ast.walk(handler))
            only_noise = all(isinstance(s, ast.Pass) or (isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
                             and getattr(s.value.func, "id", "") == "print") for s in handler.body)
            if (guards_assert and not reraises) or only_noise:
                self.add(handler, "AH008")
        self.generic_visit(node)


def python_files(paths: list[Path]) -> list[Path]:
    files = [f for p in paths for f in ([p] if p.is_file() else sorted(p.rglob("*.py")))]
    return [f for f in files if f.resolve() != SELF and ".venv" not in f.parts]


def display(path: Path) -> str:
    return path.resolve().relative_to(ROOT).as_posix() if path.resolve().is_relative_to(ROOT) else str(path)


def ast_rules(paths: list[Path]) -> list[dict]:
    violations = []
    for file in python_files(paths):
        checker = Checker(display(file))
        checker.visit(ast.parse(file.read_text(encoding="utf-8"), filename=str(file)))
        violations += [{"file": checker.file, "line": line, "rule": rule, "message": RULES[rule]}
                       for line, rule in sorted(checker.found)]
    return violations


def ruff(paths: list[Path]) -> list[dict]:
    proc = subprocess.run([sys.executable, "-m", "ruff", "check", "--output-format", "json", *map(str, paths)],
                          capture_output=True, text=True, cwd=ROOT, timeout=120)
    return [{"file": display(Path(v["filename"])), "line": v["location"]["row"], "rule": v["code"],
             "message": v["message"]} for v in json.loads(proc.stdout or "[]")]


def smoke() -> dict:
    proc = subprocess.run([sys.executable, "-m", "pytest", "tests/evals", "-q", "-o", "addopts=",
                           "-p", "no:cacheprovider"], capture_output=True, text=True, cwd=ROOT, timeout=300)
    return {"passed": proc.returncode == 0, "output": proc.stdout.strip().splitlines()[-1:]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", default=DEFAULT_PATHS)
    parser.add_argument("--skip-smoke", action="store_true")
    parser.add_argument("--format", choices=["json", "text"], default="text")
    args = parser.parse_args()
    paths = [p if p.is_absolute() else ROOT / p for p in map(Path, args.paths)]

    result = {"violations": ast_rules(paths), "ruff": ruff(paths), "smoke": None if args.skip_smoke else smoke()}
    smoke_ok = args.skip_smoke or result["smoke"]["passed"]
    result["passed"] = not result["violations"] and not result["ruff"] and smoke_ok

    if args.format == "json":
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        for v in result["violations"] + result["ruff"]:
            print(f"{v['file']}:{v['line']} [{v['rule']}] {v['message']}")
        if result["smoke"]:
            print(f"smoke: {'OK' if result['smoke']['passed'] else 'FAIL'} {result['smoke']['output']}")
        print("AI HARNESS GATE:", "PASSED" if result["passed"] else "FAILED")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
