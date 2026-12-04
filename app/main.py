import hashlib
import hmac
import json
import os
import sqlite3
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal
from pathlib import Path
from typing import Annotated

import jwt
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.classifier import Classification, classify

STATIC = Path(__file__).parent / "static"
MIN_AMOUNT, MAX_AMOUNT = Decimal("1.00"), Decimal("50000.00")
FEE_RATE, CENT = Decimal("0.0015"), Decimal("0.01")
AMOUNT_PATTERN = r"^\d{1,8}(\.\d{1,2})?$"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL REFERENCES users(username),
    currency TEXT NOT NULL,
    balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0)
);
CREATE TABLE IF NOT EXISTS transfers (
    id TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    from_account TEXT NOT NULL REFERENCES accounts(id),
    to_account TEXT NOT NULL REFERENCES accounts(id),
    amount_cents INTEGER NOT NULL,
    fee_cents INTEGER NOT NULL,
    currency TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    key TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status_code INTEGER NOT NULL,
    response_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def to_cents(amount: Decimal) -> int:
    return int((amount * 100).to_integral_exact())


def from_cents(cents: int) -> Decimal:
    return Decimal(cents).scaleb(-2)


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or uuid.uuid4().hex
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()
    return f"{salt}${digest}"


def verify_password(password: str, stored: str) -> bool:
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(os.environ.get("DB_PATH", "data/bank.db"), timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    return db


def init_db() -> None:
    Path(os.environ.get("DB_PATH", "data/bank.db")).parent.mkdir(parents=True, exist_ok=True)
    db = connect()
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    password = os.environ["SEED_PASSWORD"]
    seed = [("qa_user_1", "DO-1001", "DOP", 100_000_00), ("qa_user_1", "US-1003", "USD", 5_000_00),
            ("qa_user_2", "DO-2002", "DOP", 50_000_00)]
    seed += [(f"load_user_{i}", f"LD-{i:04d}", "DOP", 10_000_000_00)
             for i in range(1, int(os.environ.get("LOAD_USERS", "0")) + 1)]
    for username, account_id, currency, cents in seed:
        if not db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
            db.execute("INSERT INTO users VALUES (?, ?)", (username, hash_password(password)))
        db.execute("INSERT OR IGNORE INTO accounts VALUES (?, ?, ?, ?)", (account_id, username, currency, cents))
    db.close()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title="Portal de Transferencias Inmediatas", lifespan=lifespan)


def current_user(authorization: Annotated[str | None, Header()] = None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Token requerido")
    try:
        return jwt.decode(authorization.removeprefix("Bearer "), os.environ["JWT_SECRET"], algorithms=["HS256"])["sub"]
    except jwt.PyJWTError:
        raise HTTPException(401, "Token inválido o expirado") from None


User = Annotated[str, Depends(current_user)]


class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=128)


class TransferIn(BaseModel):
    from_account: str = Field(max_length=32)
    to_account: str = Field(max_length=32)
    amount: str = Field(pattern=AMOUNT_PATTERN, description="Monto decimal como string, ej. '250.50'")
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class ClassifyIn(BaseModel):
    description: str = Field(min_length=1, max_length=500)
    amount: str = Field(pattern=AMOUNT_PATTERN)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse("/login")


@app.get("/login", include_in_schema=False)
def login_page() -> FileResponse:
    return FileResponse(STATIC / "login.html")


@app.get("/transfers", include_in_schema=False)
def transfers_page() -> FileResponse:
    return FileResponse(STATIC / "transfers.html")


@app.post("/api/v1/auth/login")
def login(body: LoginIn) -> dict:
    db = connect()
    try:
        row = db.execute("SELECT password_hash FROM users WHERE username = ?", (body.username,)).fetchone()
        if not row or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(401, "Credenciales inválidas")
        rows = db.execute("SELECT id FROM accounts WHERE owner = ? ORDER BY id", (body.username,))
        accounts = [r["id"] for r in rows]
    finally:
        db.close()
    claims = {"sub": body.username, "exp": datetime.now(UTC) + timedelta(minutes=30)}
    token = jwt.encode(claims, os.environ["JWT_SECRET"], algorithm="HS256")
    return {"access_token": token, "token_type": "bearer", "accounts": accounts}


@app.get("/api/v1/accounts/{account_id}")
def get_account(account_id: str, user: User) -> dict:
    db = connect()
    try:
        account = db.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not account:
            raise HTTPException(404, "Cuenta no encontrada")
        if account["owner"] != user:
            raise HTTPException(403, "La cuenta no pertenece al usuario")
        rows = db.execute(
            "SELECT * FROM transfers WHERE from_account = ? OR to_account = ? ORDER BY created_at DESC LIMIT 10",
            (account_id, account_id),
        ).fetchall()
    finally:
        db.close()
    return {
        "account_id": account_id,
        "currency": account["currency"],
        "balance": str(from_cents(account["balance_cents"])),
        "transfers": [transfer_out(r) for r in rows],
    }


def transfer_out(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "from_account": row["from_account"],
        "to_account": row["to_account"],
        "amount": str(from_cents(row["amount_cents"])),
        "fee": str(from_cents(row["fee_cents"])),
        "total_debited": str(from_cents(row["amount_cents"] + row["fee_cents"])),
        "currency": row["currency"],
        "status": "COMPLETED",
        "created_at": row["created_at"],
    }


@app.post("/api/v1/transfers", status_code=201)
def create_transfer(body: TransferIn, user: User, idempotency_key: Annotated[str | None, Header()] = None):
    try:
        key = str(uuid.UUID(idempotency_key or ""))
    except ValueError:
        raise HTTPException(400, "Idempotency-Key debe ser un UUID válido") from None
    amount = Decimal(body.amount)
    if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
        raise HTTPException(422, "El monto debe estar entre 1.00 y 50000.00")
    if body.from_account == body.to_account:
        raise HTTPException(422, "No se permite transferir a la misma cuenta")
    fee = (amount * FEE_RATE).quantize(CENT, rounding=ROUND_HALF_EVEN)
    request_hash = hashlib.sha256(body.model_dump_json().encode()).hexdigest()

    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        saved = db.execute("SELECT * FROM idempotency_keys WHERE key = ?", (key,)).fetchone()
        if saved:
            if saved["owner"] != user or saved["request_hash"] != request_hash:
                raise HTTPException(409, "Idempotency-Key ya usada con otra petición")
            db.execute("ROLLBACK")
            return JSONResponse(json.loads(saved["response_json"]), saved["status_code"],
                                headers={"Idempotent-Replayed": "true"})
        source = db.execute("SELECT * FROM accounts WHERE id = ?", (body.from_account,)).fetchone()
        target = db.execute("SELECT * FROM accounts WHERE id = ?", (body.to_account,)).fetchone()
        if not source or not target:
            raise HTTPException(404, "Cuenta no encontrada")
        if source["owner"] != user:
            raise HTTPException(403, "La cuenta no pertenece al usuario")
        if not source["currency"] == target["currency"] == body.currency:
            raise HTTPException(422, "Las cuentas deben tener la misma moneda")
        debit = to_cents(amount + fee)
        debited = db.execute(
            "UPDATE accounts SET balance_cents = balance_cents - ? WHERE id = ? AND balance_cents >= ?",
            (debit, source["id"], debit),
        ).rowcount
        if not debited:
            raise HTTPException(422, "Saldo insuficiente")
        db.execute("UPDATE accounts SET balance_cents = balance_cents + ? WHERE id = ?",
                   (to_cents(amount), target["id"]))
        now = datetime.now(UTC).isoformat()
        db.execute(
            "INSERT INTO transfers VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(uuid.uuid4()), key, source["id"], target["id"], to_cents(amount), to_cents(fee), body.currency, now),
        )
        result = transfer_out(db.execute("SELECT * FROM transfers WHERE idempotency_key = ?", (key,)).fetchone())
        db.execute("INSERT INTO idempotency_keys VALUES (?, ?, ?, ?, ?, ?)",
                   (key, user, request_hash, 201, json.dumps(result), now))
        db.execute("COMMIT")
        return result
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


@app.post("/api/v1/ai/classify-transfer")
def classify_transfer(body: ClassifyIn) -> Classification:
    return classify(body.description, Decimal(body.amount))
