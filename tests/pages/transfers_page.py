from playwright.sync_api import Page


class TransfersPage:
    def __init__(self, page: Page):
        self.page = page
        self.toast = page.get_by_role("alert")
        self.balance = page.get_by_test_id("balance")
        self.history_items = page.get_by_test_id("history-item")
        self.from_account = page.get_by_test_id("from-account")
        self.to_account = page.get_by_test_id("to-account")
        self.amount = page.get_by_test_id("amount")
        self.currency = page.get_by_test_id("currency")
        self.submit = page.get_by_test_id("submit-transfer")

    def transfer(self, from_account: str, to_account: str, amount: str, currency: str = "DOP") -> None:
        self.from_account.select_option(from_account)
        self.to_account.fill(to_account)
        self.amount.fill(amount)
        self.currency.select_option(currency)
        self.submit.click()
