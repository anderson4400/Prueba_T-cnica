import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import ROUND_HALF_EVEN, Decimal

import httpx
import pytest

from tests.conftest import balance, transfer_count

TRANSFERS = "/api/v1/transfers"


def post_transfer(api, auth, body, key=None):
    return api.post(TRANSFERS, data=body, headers={**auth, "Idempotency-Key": key or str(uuid.uuid4())})


def test_transfer_happy_path_charges_exact_fee_and_persists(api, auth, user, db):
    body = {"from_account": user["dop"], "to_account": user["dop2"], "amount": "250.50", "currency": "DOP"}
    key = str(uuid.uuid4())

    resp = post_transfer(api, auth, body, key)

    assert resp.status == 201
    data = resp.json()
    amount = Decimal("250.50")
    fee = (amount * Decimal("0.0015")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    assert fee == Decimal("0.38")
    assert Decimal(data["fee"]) == fee
    assert Decimal(data["total_debited"]) == amount + fee
    assert balance(db, user["dop"]) == Decimal("1000.00") - amount - fee
    assert balance(db, user["dop2"]) == amount
    row = db.execute("SELECT * FROM transfers WHERE idempotency_key = ?", (key,)).fetchone()
    assert (row["id"], row["amount_cents"], row["fee_cents"]) == (data["id"], 25050, 38)


@pytest.mark.parametrize(
    ("amount", "to_key", "currency", "detail"),
    [
        ("0.99", "dop2", "DOP", "El monto debe estar entre 1.00 y 50000.00"),
        ("50000.01", "dop2", "DOP", "El monto debe estar entre 1.00 y 50000.00"),
        ("100.00", "dop", "DOP", "No se permite transferir a la misma cuenta"),
        ("100.00", "usd", "DOP", "Las cuentas deben tener la misma moneda"),
        ("100.00", "dop2", "USD", "Las cuentas deben tener la misma moneda"),
        ("10.5.0", "dop2", "DOP", None),
    ],
    ids=["below_min", "above_max", "same_account", "cross_currency", "currency_mismatch", "malformed_amount"],
)
def test_transfer_rejects_invalid_requests(api, auth, user, db, amount, to_key, currency, detail):
    body = {"from_account": user["dop"], "to_account": user[to_key], "amount": amount, "currency": currency}

    resp = post_transfer(api, auth, body)

    assert resp.status == 422
    if detail:
        assert resp.json()["detail"] == detail
    assert balance(db, user["dop"]) == Decimal("1000.00")
    assert transfer_count(db, user["dop"]) == 0


def test_idempotency_key_debits_only_once(api, auth, user, db):
    body = {"from_account": user["dop"], "to_account": user["dop2"], "amount": "100.00", "currency": "DOP"}
    key = str(uuid.uuid4())

    first = post_transfer(api, auth, body, key)
    replay = post_transfer(api, auth, body, key)
    conflict = post_transfer(api, auth, {**body, "amount": "200.00"}, key)

    assert (first.status, replay.status, conflict.status) == (201, 201, 409)
    assert replay.json() == first.json()
    assert replay.headers["idempotent-replayed"] == "true"
    assert db.execute("SELECT COUNT(*) FROM transfers WHERE idempotency_key = ?", (key,)).fetchone()[0] == 1
    assert db.execute("SELECT COUNT(*) FROM idempotency_keys WHERE key = ?", (key,)).fetchone()[0] == 1
    assert balance(db, user["dop"]) == Decimal("1000.00") - Decimal("100.00") - Decimal("0.15")


@pytest.mark.parametrize(
    ("headers", "status"),
    [({}, 401), ({"Authorization": "Bearer not-a-jwt"}, 401)],
    ids=["no_token", "invalid_token"],
)
def test_authorization_requires_valid_token(api, user, headers, status):
    body = {"from_account": user["dop"], "to_account": user["dop2"], "amount": "10.00", "currency": "DOP"}

    assert api.get(f"/api/v1/accounts/{user['dop']}", headers=headers).status == status
    assert post_transfer(api, headers, body).status == status


def test_authorization_blocks_foreign_account(api, auth, make_user, db):
    victim = make_user()
    body = {"from_account": victim["dop"], "to_account": victim["dop2"], "amount": "10.00", "currency": "DOP"}

    assert api.get(f"/api/v1/accounts/{victim['dop']}", headers=auth).status == 403
    assert post_transfer(api, auth, body).status == 403
    assert balance(db, victim["dop"]) == Decimal("1000.00")


def test_concurrent_transfers_never_overdraw(make_user, base_url, db):
    owner = make_user(dop="100.00")
    token = httpx.post(f"{base_url}/api/v1/auth/login",
                       json={"username": owner["username"], "password": owner["password"]}).json()["access_token"]
    body = {"from_account": owner["dop"], "to_account": owner["dop2"], "amount": "60.00", "currency": "DOP"}
    barrier = threading.Barrier(2)

    def send(_):
        barrier.wait()
        headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": str(uuid.uuid4())}
        return httpx.post(f"{base_url}{TRANSFERS}", json=body, headers=headers, timeout=15).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(send, range(2)))

    assert statuses == [201, 422]
    assert balance(db, owner["dop"]) == Decimal("100.00") - Decimal("60.00") - Decimal("0.09")
    assert transfer_count(db, owner["dop"]) == 1
