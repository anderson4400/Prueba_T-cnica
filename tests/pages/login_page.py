import re

from playwright.sync_api import Page, expect


class LoginPage:
    def __init__(self, page: Page):
        self.page = page
        self.username = page.get_by_test_id("username")
        self.password = page.get_by_test_id("password")
        self.submit = page.get_by_test_id("login-submit")

    def login(self, username: str, password: str) -> None:
        self.page.goto("/login")
        self.username.fill(username)
        self.password.fill(password)
        self.submit.click()
        expect(self.page).to_have_url(re.compile(r"/transfers$"))
