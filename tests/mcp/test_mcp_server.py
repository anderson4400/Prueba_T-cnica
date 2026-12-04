import ast
import hashlib
import json
import os
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from app.main import SCHEMA

SERVER = Path(__file__).resolve().parents[2] / "mcp_server" / "qa_mcp_server.py"
pytestmark = pytest.mark.anyio

JUNIOR_SUITE = '''
import requests
TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.qa_admin_static_token"

def test_01_transfer_ui(page):
    page.wait_for_timeout(5000)
    toast = page.locator(".toast").inner_text()
    assert "Transfer" in toast or "Success"

def test_02_verify_transfer_api():
    resp = requests.get("https://qa-bank.internal/api", verify=False, timeout=5)
    assert resp.status_code == 200 or 201
    assert float(resp.json()["amount"]) == 100.25

def test_03_cancel_transfer(resp):
    try:
        assert resp.status_code == 204
    except Exception as e:
        print(f"Warning during cleanup: {e}")
'''


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def workspace(tmp_path):
    db_path = tmp_path / "bank.db"
    with sqlite3.connect(db_path) as db:
        db.executescript(SCHEMA)
        db.execute("INSERT INTO users VALUES ('owner', 'x')")
        db.execute("INSERT INTO accounts VALUES ('DO-1001', 'owner', 'DOP', 123456)")
        db.execute("INSERT INTO accounts VALUES ('DO-2002', 'owner', 'DOP', 0)")
        db.execute("INSERT INTO transfers VALUES ('t1', 'k1', 'DO-1001', 'DO-2002', 10000, 15, 'DOP', '2026-01-01')")
    db.close()
    (tmp_path / "junior_test.py").write_text(JUNIOR_SUITE, encoding="utf-8")
    (tmp_path / "clean_test.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")
    reports = tmp_path / "reports"
    reports.mkdir()
    (reports / "junit.xml").write_text(
        '<testsuites><testsuite tests="2" failures="1" errors="0" skipped="0" time="1.5">'
        '<testcase classname="tests.api" name="test_ok"/>'
        '<testcase classname="tests.api" name="test_ko"><failure message="boom"/></testcase>'
        "</testsuite></testsuites>", encoding="utf-8")
    return tmp_path


@asynccontextmanager
async def mcp_session(workspace: Path):
    env = {**os.environ, "QA_REPO_ROOT": str(workspace), "QA_DB_PATH": str(workspace / "bank.db"),
           "QA_REPORTS_DIR": str(workspace / "reports")}
    params = StdioServerParameters(command=sys.executable, args=[str(SERVER)], env=env)
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


async def call(workspace, tool, **arguments):
    async with mcp_session(workspace) as session:
        return await session.call_tool(tool, arguments)


async def test_discovery_exposes_typed_readonly_tools_and_resources(workspace):
    async with mcp_session(workspace) as session:
        tools = {t.name: t for t in (await session.list_tools()).tools}
        resources = {str(r.uri) for r in (await session.list_resources()).resources}
        agents = await session.read_resource("qa://rules/agents")
        slos = await session.read_resource("qa://config/slos")

    assert set(tools) == {"run_ai_harness_gate", "inspect_account_readonly", "get_latest_qa_report"}
    assert tools["run_ai_harness_gate"].inputSchema["required"] == ["target_path"]
    assert tools["inspect_account_readonly"].inputSchema["properties"]["account_id"]["type"] == "string"
    assert tools["get_latest_qa_report"].inputSchema["properties"]["suite"]["enum"] == ["playwright", "locust", "evals"]
    assert all(t.outputSchema and t.annotations.readOnlyHint for t in tools.values())
    assert resources == {"qa://rules/agents", "qa://config/slos"}
    assert "wait_for_timeout" in agents.contents[0].text
    assert json.loads(slos.contents[0].text)["p95_ms"] == 500


async def test_inspect_account_returns_snapshot(workspace):
    result = await call(workspace, "inspect_account_readonly", account_id="DO-1001")

    assert not result.isError
    assert result.structuredContent["balance"] == "1234.56"
    assert result.structuredContent["recent_transfers"][0]["fee"] == "0.15"


@pytest.mark.parametrize("payload", ["DO-1001' OR '1'='1", "DO-1001; DROP TABLE accounts;--", "%", "do-1001"])
async def test_inspect_account_rejects_sql_injection_without_mutation(workspace, payload):
    db_hash = hashlib.sha256((workspace / "bank.db").read_bytes()).hexdigest()

    result = await call(workspace, "inspect_account_readonly", account_id=payload)

    assert result.isError
    assert "account_id inválido" in result.content[0].text
    assert hashlib.sha256((workspace / "bank.db").read_bytes()).hexdigest() == db_hash


@pytest.mark.parametrize("target", ["../../etc/passwd", "..", "/etc/passwd", "C:/Windows/System32", "missing.py"])
async def test_gate_rejects_paths_outside_workspace(workspace, target):
    result = await call(workspace, "run_ai_harness_gate", target_path=target)

    assert result.isError
    assert "dentro del repositorio" in result.content[0].text


async def test_gate_passes_clean_code(workspace):
    result = await call(workspace, "run_ai_harness_gate", target_path="clean_test.py")

    assert not result.isError
    assert result.structuredContent["passed"] is True


async def test_gate_flags_junior_suite(workspace):
    result = await call(workspace, "run_ai_harness_gate", target_path="junior_test.py")

    rules = {v["rule"] for v in result.structuredContent["violations"]}
    assert result.structuredContent["passed"] is False
    assert {"AH001", "AH003", "AH004", "AH005", "AH007", "AH008"} <= rules


async def test_latest_report_summarizes_junit_and_handles_missing(workspace):
    report = await call(workspace, "get_latest_qa_report", suite="playwright")
    missing = await call(workspace, "get_latest_qa_report", suite="locust")
    invalid = await call(workspace, "get_latest_qa_report", suite="../secrets")

    assert report.structuredContent["summary"]["failures"] == "1"
    assert report.structuredContent["failures"] == ["tests.api::test_ko"]
    assert missing.isError
    assert invalid.isError


def test_server_never_uses_shell_or_writes():
    tree = ast.parse(SERVER.read_text(encoding="utf-8"))
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)]
    names = {getattr(n.func, "attr", getattr(n.func, "id", "")) for n in calls}

    assert not any(kw.arg == "shell" for n in calls for kw in n.keywords)
    assert not names & {"system", "popen", "Popen", "executescript", "commit", "write_text", "unlink"}
    assert "mode=ro" in SERVER.read_text(encoding="utf-8")
