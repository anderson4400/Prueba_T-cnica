from decimal import ROUND_HALF_EVEN, Decimal

import pytest
from playwright.sync_api import Page, expect

from tests.conftest import balance, transfer_count
from tests.pages.login_page import LoginPage
from tests.pages.transfers_page import TransfersPage


@pytest.fixture
def transfers_page(page: Page, user) -> TransfersPage:
    LoginPage(page).login(user["username"], user["password"])
    transfers = TransfersPage(page)
    transfers.from_account.select_option(user["dop"])
    expect(transfers.balance).to_have_text("1000.00")
    return transfers


def test_successful_transfer_updates_balance_and_history(transfers_page, user, db):
    amount = Decimal("250.50")
    fee = (amount * Decimal("0.0015")).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)

    transfers_page.transfer(user["dop"], user["dop2"], str(amount))

    expect(transfers_page.toast).to_have_attribute("data-status", "success")
    expect(transfers_page.toast).to_contain_text(f"250.50 DOP + comisión {fee}")
    expect(transfers_page.balance).to_have_text(str(Decimal("1000.00") - amount - fee))
    expect(transfers_page.history_items).to_have_count(1)
    expect(transfers_page.history_items.first).to_contain_text(f"{user['dop']} → {user['dop2']}: 250.50 DOP")
    assert balance(db, user["dop2"]) == amount


@pytest.mark.parametrize(
    ("amount", "to_key", "message"),
    [
        ("0.99", "dop2", "El monto debe estar entre 1.00 y 50000.00"),
        ("50000.01", "dop2", "El monto debe estar entre 1.00 y 50000.00"),
        ("100.00", "dop", "No se permite transferir a la misma cuenta"),
        ("abc", "dop2", "Datos inválidos"),
    ],
)
def test_business_validation_shows_clear_error(transfers_page, user, db, amount, to_key, message):
    transfers_page.transfer(user["dop"], user[to_key], amount)

    expect(transfers_page.toast).to_have_attribute("data-status", "error")
    expect(transfers_page.toast).to_contain_text(message)
    expect(transfers_page.balance).to_have_text("1000.00")
    assert transfer_count(db, user["dop"]) == 0


@pytest.mark.parametrize("failure", ["http_500", "timeout"])
def test_backend_failure_never_shows_false_success(transfers_page, page: Page, user, db, failure):
    def fail(route):
        if failure == "http_500":
            route.fulfill(status=500, json={"detail": "Internal Server Error"})
        else:
            route.abort("timedout")

    page.route("**/api/v1/transfers", fail)
    transfers_page.transfer(user["dop"], user["dop2"], "100.00")

    expect(transfers_page.toast).to_have_attribute("data-status", "error")
    expect(transfers_page.toast).not_to_contain_text("completada")
    expect(transfers_page.submit).to_be_enabled()
    expect(transfers_page.balance).to_have_text("1000.00")
    assert transfer_count(db, user["dop"]) == 0
