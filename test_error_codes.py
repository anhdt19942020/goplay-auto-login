"""Regression checks for GoPlay error classification and store navigation.

Covers card-vs-transient error mapping, profile-update blocking detection,
path-only store URL matching, and boundary navigation/topup flows.
Run: python test_error_codes.py
"""
import os
import tempfile
from enums import CrossfirePackage, GameCode, GoPlayErrorCode as Code
from goplay_service import GoPlayError, GoPlayService

classify = lambda msg: GoPlayService._classify_topup_error(None, msg)

CASES = {
    "Thẻ đã được sử dụng hoặc không tồn tại": Code.PAYMENT_ERROR,
    "Thông tin serial hoặc mã thẻ không đúng định dạng.": Code.PAYMENT_ERROR,
    "Hệ thống đang bận. Vui lòng thử lại sau 15 phút": Code.UNKNOWN_ERROR,
    "Hệ thống lỗi khi xử lý mã thẻ không hợp lệ": Code.UNKNOWN_ERROR,
    "Xác thực captcha không thành công. Vui lòng thử lại": Code.CAPTCHA_REQUIRED,
    "Một thông báo chưa từng thấy": Code.UNKNOWN_ERROR,
    "": Code.UNKNOWN_ERROR,
    "Bạn cần cập nhật thông tin để tiếp tục tham gia trò chơi": Code.ACCOUNT_INFO_REQUIRED,
    "Hệ thống đang bận, vui lòng cập nhật thông tin sau": Code.UNKNOWN_ERROR,
}

URL_MATCH_CASES = [
    ("https://goplay.vn/cua-hang/CF", GameCode.CROSSFIRE, True),
    ("https://goplay.vn/cua-hang/CF/", GameCode.CROSSFIRE, True),
    ("https://goplay.vn/cua-hang/CF?tab=1", GameCode.CROSSFIRE, True),
    ("https://goplay.vn/cua-hang/cf", GameCode.CROSSFIRE, True),
    (
        "https://goplay.vn/sso/LoginSuccess?ReturnUrl=/cua-hang/CF&t=639322529196778559&isNewAccount=0",
        GameCode.CROSSFIRE,
        False,
    ),
    (
        "https://goplay.vn/users/tai-khoan/thong-tin.0.0?ReturnUrl=https://goplay.vn/cua-hang/CF",
        GameCode.CROSSFIRE,
        False,
    ),
    ("https://goplay.vn/sso/Login?ReturnUrl=%2Fcua-hang%2FCF&t=123", GameCode.CROSSFIRE, False),
    ("https://goplay.vn/cua-hang/CF2", GameCode.CROSSFIRE, False),
    ("", GameCode.CROSSFIRE, False),
    (None, GameCode.CROSSFIRE, False),
]

PROFILE_UPDATE_POPUP = "Bạn cần cập nhật thông tin để tiếp tục tham gia trò chơi"

NAV_FAILURE_CASES = [
    ("https://goplay.vn/cua-hang/CF", None, GameCode.CROSSFIRE, None),
    (
        "https://goplay.vn/sso/LoginSuccess?ReturnUrl=/cua-hang/CF&t=639322529196778559&isNewAccount=0",
        PROFILE_UPDATE_POPUP,
        GameCode.CROSSFIRE,
        (Code.ACCOUNT_INFO_REQUIRED, PROFILE_UPDATE_POPUP),
    ),
    (
        "https://goplay.vn/users/tai-khoan/thong-tin.0.0?ReturnUrl=https://goplay.vn/cua-hang/CF",
        None,
        GameCode.CROSSFIRE,
        (Code.ACCOUNT_INFO_REQUIRED, Code.ACCOUNT_INFO_REQUIRED.message),
    ),
    (
        "https://goplay.vn/sso/Login?ReturnUrl=%2Fcua-hang%2FCF&t=123",
        None,
        GameCode.CROSSFIRE,
        (Code.LOGIN_TIMEOUT, "SESSION_EXPIRED"),
    ),
    ("https://goplay.vn/sso/LoginError", None, GameCode.CROSSFIRE, (Code.LOGIN_TIMEOUT, "SESSION_EXPIRED")),
    ("https://goplay.vn/oauth/dang-nhap/tai-khoan", None, GameCode.CROSSFIRE, (Code.LOGIN_TIMEOUT, "SESSION_EXPIRED")),
    ("https://goplay.vn/sso/signin-goplay", None, GameCode.CROSSFIRE, (Code.LOGIN_TIMEOUT, "SESSION_EXPIRED")),
    (
        "https://goplay.vn/sso/LoginSuccess?ReturnUrl=/cua-hang/CF&t=secret",
        None,
        GameCode.CROSSFIRE,
        (Code.UNKNOWN_ERROR, "Không vào được trang nạp game (/sso/loginsuccess)"),
    ),
]


class _FakeElement:
    def __init__(self, text: str = "", attrs: dict | None = None):
        self.text = text
        self._attrs = attrs or {}

    def attr(self, name: str):
        return self._attrs.get(name)


class _FakeWait:
    def __init__(self, displayed_selectors: set[str]):
        self._displayed_selectors = displayed_selectors

    def ele_displayed(self, selector: str, timeout: float = 0, raise_err: bool = False) -> bool:
        return selector in self._displayed_selectors


class _FakePage:
    def __init__(self, url: str, elements: dict[str, _FakeElement], displayed: set[str] | None = None):
        self.url = url
        self._elements = elements
        self.wait = _FakeWait(displayed or set())
        self.get_calls: list[str] = []

    def get(self, url: str):
        self.get_calls.append(url)

    def ele(self, selector: str, timeout: float = 0):
        return self._elements.get(selector)


def _with_isolated_service(fake_page: _FakePage, current_account: str | None, session_dir: str) -> GoPlayService:
    svc = GoPlayService.__new__(GoPlayService)
    svc._session_dir = session_dir
    GoPlayService._page = fake_page
    GoPlayService._current_account = current_account
    return svc


def test_popup_classification():
    for message, expected in CASES.items():
        actual = classify(message)
        assert actual == expected, f"{message!r}: expected {expected.value}, got {actual.value}"


def test_url_path_matching():
    for url, game, expected in URL_MATCH_CASES:
        actual = GoPlayService._is_on_game_page(url, game)
        assert actual is expected, f"{url!r}: expected {expected}, got {actual}"


def test_navigation_failure_classification():
    for url, popup_text, game, expected in NAV_FAILURE_CASES:
        actual = GoPlayService._classify_navigation_failure(url, popup_text, game)
        assert actual == expected, f"{url!r}: expected {expected}, got {actual}"
    unknown = GoPlayService._classify_navigation_failure(
        "https://goplay.vn/sso/LoginSuccess?ReturnUrl=/cua-hang/CF&t=secret",
        None,
        GameCode.CROSSFIRE,
    )
    assert unknown is not None
    assert "secret" not in unknown[1] and "ReturnUrl" not in unknown[1]


def test_navigation_and_topup_boundaries():
    saved_page = GoPlayService._page
    saved_account = GoPlayService._current_account
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            login_success_url = "https://goplay.vn/sso/LoginSuccess?ReturnUrl=/cua-hang/CF&t=123&isNewAccount=0"
            blocking_elements = {
                "#goplayPopup": _FakeElement(attrs={"style": "display: flex;"}),
                "#goplayPopupMsg": _FakeElement(text=PROFILE_UPDATE_POPUP),
            }

            # 1. Must NOT skip navigate on ReturnUrl=/cua-hang/CF; must clear session and raise ACCOUNT_INFO_REQUIRED
            fake_page = _FakePage(login_success_url, blocking_elements)
            svc = _with_isolated_service(fake_page, "demo_user", tmpdir)
            session_file = svc._session_path("demo_user")
            with open(session_file, "w", encoding="utf-8") as f:
                f.write("{}")

            try:
                svc._navigate_to_game(GameCode.CROSSFIRE)
                raise AssertionError("Expected GoPlayError(ACCOUNT_INFO_REQUIRED)")
            except GoPlayError as err:
                assert err.code == Code.ACCOUNT_INFO_REQUIRED
                assert err.detail == PROFILE_UPDATE_POPUP
            assert fake_page.get_calls == ["https://goplay.vn/cua-hang/CF"]
            assert GoPlayService._current_account is None
            assert not os.path.exists(session_file)

            # 2. Must skip navigate when already on real store page with CSRF token present
            ready_page = _FakePage(
                "https://goplay.vn/cua-hang/CF",
                {'css:input[name="__RequestVerificationToken"]': _FakeElement(attrs={"value": "tok"})},
            )
            svc = _with_isolated_service(ready_page, "demo_user", tmpdir)
            svc._navigate_to_game(GameCode.CROSSFIRE)
            assert ready_page.get_calls == []

            # 3. topup() end-to-end boundary returns ACCOUNT_INFO_REQUIRED without re-login
            topup_page = _FakePage(login_success_url, blocking_elements)
            svc = _with_isolated_service(topup_page, "demo_user", tmpdir)
            login_calls: list[tuple[str, bool]] = []
            svc._ensure_browser = lambda: None
            svc._login = lambda acc, pw, force_fresh=False: login_calls.append((acc, force_fresh))
            svc._dump_debug = lambda *_args, **_kwargs: None

            result = svc.topup(
                GameCode.CROSSFIRE,
                "demo_user",
                "demo_pw",
                CrossfirePackage.GO_100,
                "12345678",
                "87654321",
            )
            assert result == {
                "success": False,
                "error_code": "ACCOUNT_INFO_REQUIRED",
                "message": PROFILE_UPDATE_POPUP,
                "detail": None,
            }
            assert login_calls == [("demo_user", False)]
    finally:
        GoPlayService._page = saved_page
        GoPlayService._current_account = saved_account


if __name__ == "__main__":
    test_popup_classification()
    test_url_path_matching()
    test_navigation_failure_classification()
    test_navigation_and_topup_boundaries()
    total = len(CASES) + len(URL_MATCH_CASES) + len(NAV_FAILURE_CASES) + 3
    print(f"OK {total} checks")

