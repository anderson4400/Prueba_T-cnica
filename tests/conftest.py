import os
import sqlite3
import uuid
from decimal import Decimal

import pytest
from dotenv import load_dotenv

from app.main import from_cents, hash_password

load_dotenv()
PASSWORD = os.environ["SEED_PASSWORD"]


@pytest.fixture(scope="session")
def base_url() -> str:
    return os.environ["BASE_URL"]


@pytest.fixture
def db():
    conn = sqlite3.connect(os.environ["DB_PATH"], timeout=15)
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


def new_account_id() -> str:
    return f"TS-{uuid.uuid4().int % 10**10:010d}"


@pytest.fixture
def make_user(db):
    """Crea un usuario único con cuentas propias: aislamiento total para ejecución en paralelo."""

    def _make(dop: str = "1000.00", usd: str = "500.00") -> dict:
        username = f"qa_{uuid.uuid4().hex[:12]}"
        accounts = {"dop": new_account_id(), "dop2": new_account_id(), "usd": new_account_id()}
        with db:
            db.execute("INSERT INTO users VALUES (?, ?)", (username, hash_password(PASSWORD)))
            for key, currency, amount in [("dop", "DOP", dop), ("dop2", "DOP", "0.00"), ("usd", "USD", usd)]:
                cents = int(Decimal(amount) * 100)
                db.execute("INSERT INTO accounts VALUES (?, ?, ?, ?)", (accounts[key], username, currency, cents))
        return {"username": username, "password": PASSWORD, **accounts}

    return _make


@pytest.fixture
def user(make_user) -> dict:
    return make_user()


@pytest.fixture
def api(playwright, base_url):
    context = playwright.request.new_context(base_url=base_url)
    yield context
    context.dispose()


@pytest.fixture
def auth(api, user) -> dict:
    resp = api.post("/api/v1/auth/login", data={"username": user["username"], "password": user["password"]})
    assert resp.status == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


def balance(db, account_id: str) -> Decimal:
    return from_cents(db.execute("SELECT balance_cents FROM accounts WHERE id = ?", (account_id,)).fetchone()[0])


def transfer_count(db, account_id: str) -> int:
    return db.execute("SELECT COUNT(*) FROM transfers WHERE from_account = ?", (account_id,)).fetchone()[0]
