"""Servidor MCP de QA (stdio): tools de solo lectura / ejecución acotada para flujos SDET."""

import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel

REPO = Path(__file__).resolve().parents[1]
GATE = REPO / "scripts" / "ai_harness_gate.py"
ACCOUNT_ID = re.compile(r"[A-Z]{2}-\d{4,10}")
REPORT_FILES = {"playwright": "junit.xml", "evals": "evals-junit.xml", "locust": "locust_stats.csv"}
READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

mcp = FastMCP("qa-mcp")


class Violation(BaseModel):
    file: str
    line: int
    rule: str
    message: str


class GateResult(BaseModel):
    passed: bool
    violations: list[Violation]
    ruff: list[Violation]


class TransferRow(BaseModel):
    id: str
    from_account: str
    to_account: str
    amount: str
    fee: str
    created_at: str


class AccountSnapshot(BaseModel):
    account_id: str
    currency: str
    balance: str
    recent_transfers: list[TransferRow]


class QaReport(BaseModel):
    suite: str
    file: str
    modified_at: str
    summary: dict[str, str]
    failures: list[str]


def workspace() -> Path:
    return Path(os.environ.get("QA_REPO_ROOT", REPO)).resolve()


def money(cents: int) -> str:
    return str(Decimal(cents).scaleb(-2))


@mcp.tool(annotations=READ_ONLY)
def run_ai_harness_gate(target_path: str) -> GateResult:
    """Ejecuta el AI Harness gate (ruff + reglas AST) sobre una ruta relativa dentro del repositorio."""
    root = workspace()
    target = (root / target_path).resolve()
    if not target.is_relative_to(root) or not target.exists():
        raise ValueError("target_path debe ser una ruta existente dentro del repositorio")
    proc = subprocess.run([sys.executable, str(GATE), str(target), "--skip-smoke", "--format", "json"],
                          capture_output=True, stdin=subprocess.DEVNULL, text=True, cwd=root, timeout=120)
    return GateResult.model_validate(json.loads(proc.stdout))


@mcp.tool(annotations=READ_ONLY)
def inspect_account_readonly(account_id: str) -> AccountSnapshot:
    """Devuelve saldo y últimas 5 transferencias de una cuenta (SQLite en modo solo lectura)."""
    if not ACCOUNT_ID.fullmatch(account_id):
        raise ValueError("account_id inválido: formato esperado XX-0000")
    db_file = Path(os.environ.get("QA_DB_PATH", REPO / "data" / "bank.db")).resolve()
    conn = sqlite3.connect(f"{db_file.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only = ON")
        account = conn.execute("SELECT id, currency, balance_cents FROM accounts WHERE id = ?",
                               (account_id,)).fetchone()
        if not account:
            raise ValueError("Cuenta no encontrada")
        rows = conn.execute(
            "SELECT id, from_account, to_account, amount_cents, fee_cents, created_at FROM transfers "
            "WHERE from_account = ? OR to_account = ? ORDER BY created_at DESC LIMIT 5",
            (account_id, account_id),
        ).fetchall()
    finally:
        conn.close()
    return AccountSnapshot(
        account_id=account["id"],
        currency=account["currency"],
        balance=money(account["balance_cents"]),
        recent_transfers=[TransferRow(id=r["id"], from_account=r["from_account"], to_account=r["to_account"],
                                      amount=money(r["amount_cents"]), fee=money(r["fee_cents"]),
                                      created_at=r["created_at"]) for r in rows],
    )


@mcp.tool(annotations=READ_ONLY)
def get_latest_qa_report(suite: Literal["playwright", "locust", "evals"]) -> QaReport:
    """Resume el último reporte de la suite indicada desde el directorio de reportes configurado."""
    path = Path(os.environ.get("QA_REPORTS_DIR", REPO / "reports")).resolve() / REPORT_FILES[suite]
    if not path.is_file():
        raise ValueError(f"No hay reporte disponible para {suite}")
    if suite == "locust":
        rows = {row["Name"]: row for row in csv.DictReader(path.open(encoding="utf-8"))}
        total = rows["Aggregated"]
        summary = {k: total[k] for k in ("Request Count", "Failure Count", "Average Response Time", "95%")}
        failures = [name for name, row in rows.items() if name != "Aggregated" and row["Failure Count"] != "0"]
    else:
        suite_node = ET.parse(path).getroot()  # noqa: S314 - JUnit generado por nuestro propio CI
        suite_node = suite_node.find("testsuite") if suite_node.tag == "testsuites" else suite_node
        summary = {k: suite_node.get(k, "0") for k in ("tests", "failures", "errors", "skipped", "time")}
        failures = [f"{case.get('classname')}::{case.get('name')}" for case in suite_node.iter("testcase")
                    if case.find("failure") is not None or case.find("error") is not None]
    modified = datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat()
    return QaReport(suite=suite, file=path.name, modified_at=modified, summary=summary, failures=failures[:20])


@mcp.resource("qa://rules/agents", mime_type="text/markdown")
def agents_rules() -> str:
    """Contrato de reglas para agentes de IA (AGENTS.md)."""
    return (REPO / "AGENTS.md").read_text(encoding="utf-8")


@mcp.resource("qa://config/slos", mime_type="application/json")
def slos() -> str:
    """SLOs vigentes del SLO gate de Locust."""
    return (REPO / "performance" / "slos.json").read_text(encoding="utf-8")


if __name__ == "__main__":
    mcp.run()
