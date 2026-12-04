import itertools
import json
import os
import random
import sqlite3
import uuid
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from locust import HttpUser, between, events, task

load_dotenv()
SLOS = json.loads((Path(__file__).parent / "slos.json").read_text())
P95_LIMIT_MS = int(os.getenv("SLO_P95_MS", SLOS["p95_ms"]))
LOAD_USERS = int(os.getenv("LOAD_USERS", "50"))
_user_ids = itertools.count()
TRANSFERS = "/api/v1/transfers"


def db_scalar(sql: str) -> int:
    conn = sqlite3.connect(f"{Path(os.environ['DB_PATH']).resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchone()[0] or 0
    finally:
        conn.close()


def money_in_system() -> int:
    return db_scalar("SELECT (SELECT SUM(balance_cents) FROM accounts)"
                     " + (SELECT COALESCE(SUM(fee_cents), 0) FROM transfers)")


class BankUser(HttpUser):
    host = os.getenv("TARGET_HOST", "http://localhost:8000")
    wait_time = between(0.2, 1.0)

    def on_start(self):
        n = next(_user_ids) % LOAD_USERS + 1
        self.account = f"LD-{n:04d}"
        self.peer = f"LD-{n % LOAD_USERS + 1:04d}"
        resp = self.client.post("/api/v1/auth/login", json={"username": f"load_user_{n}",
                                                             "password": os.environ["SEED_PASSWORD"]})
        self.auth = {"Authorization": f"Bearer {resp.json()['access_token']}"}

    def transfer_body(self) -> dict:
        amount = Decimal(random.randint(100, 50_000)).scaleb(-2)
        return {"from_account": self.account, "to_account": self.peer, "amount": str(amount), "currency": "DOP"}

    def post_transfer(self, body: dict, key: str, name: str):
        headers = {**self.auth, "Idempotency-Key": key}
        with self.client.post(TRANSFERS, json=body, headers=headers, name=name, catch_response=True) as resp:
            if resp.status_code != 201:
                resp.failure(f"Esperado 201, recibido {resp.status_code}")
            return resp

    @task(65)
    def get_balance(self):
        self.client.get(f"/api/v1/accounts/{self.account}", headers=self.auth, name="/api/v1/accounts/[id]")

    @task(25)
    def transfer(self):
        self.post_transfer(self.transfer_body(), str(uuid.uuid4()), TRANSFERS)

    @task(5)
    def retry_with_same_key(self):
        body, key = self.transfer_body(), str(uuid.uuid4())
        original = self.post_transfer(body, key, f"{TRANSFERS} [original]")
        with self.client.post(TRANSFERS, json=body, headers={**self.auth, "Idempotency-Key": key},
                              name=f"{TRANSFERS} [retry]", catch_response=True) as replay:
            if replay.status_code != 201 or replay.text != original.text:
                replay.failure("El reintento idempotente no devolvió el resultado original")

    @task(5)
    def classify(self):
        self.client.post("/api/v1/ai/classify-transfer", name="/api/v1/ai/classify-transfer",
                         json={"description": "Pago factura de luz", "amount": "1500.00"})


@events.test_start.add_listener
def snapshot(environment, **_):
    environment.money_at_start = money_in_system()


@events.quitting.add_listener
def slo_gate(environment, **_):
    total = environment.stats.total
    p95 = total.get_response_time_percentile(0.95) or 0
    checks = {
        f"p95 {p95:.0f} ms < {P95_LIMIT_MS} ms": p95 < P95_LIMIT_MS,
        f"error rate {total.fail_ratio:.2%} < {SLOS['max_error_rate']:.0%}": total.fail_ratio < SLOS["max_error_rate"],
        "requests > 0": total.num_requests > 0,
        "sin saldos negativos": db_scalar("SELECT COUNT(*) FROM accounts WHERE balance_cents < 0") == 0,
        "sin débitos duplicados por Idempotency-Key": db_scalar(
            "SELECT COUNT(*) FROM (SELECT idempotency_key FROM transfers GROUP BY 1 HAVING COUNT(*) > 1)") == 0,
        "una idempotency_key por transferencia": db_scalar(
            "SELECT (SELECT COUNT(*) FROM transfers) - (SELECT COUNT(*) FROM idempotency_keys)") == 0,
        "conservación del dinero (saldos + comisiones)": money_in_system() == environment.money_at_start,
    }
    for name, ok in checks.items():
        print(f"[SLO GATE] {'PASS' if ok else 'FAIL'} {name}")
    if not all(checks.values()):
        environment.process_exit_code = 1
