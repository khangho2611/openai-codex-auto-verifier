import os
import random
import re
import shutil
import tempfile
import time
from pathlib import Path

from patchright.sync_api import TimeoutError as PWTimeout
from patchright.sync_api import sync_playwright

try:
    import winsound

    HAS_SOUND = True
except ImportError:
    HAS_SOUND = False


PHONE_INPUT_SELECTOR = (
    'input[type="tel"], input[name="phone"], '
    'input[autocomplete="tel"], input[placeholder*="Phone" i]'
)

CODE_INPUT_SELECTOR = (
    'input[name="code"], input[autocomplete="one-time-code"], '
    'input[inputmode="numeric"]'
)

ANY_FORM_INPUT_SELECTOR = (
    'input[type="email"], input[name="email"], input[name="username"], '
    'input[type="password"], input[type="tel"], input[name="phone"], '
    'input[name="code"], input[autocomplete="one-time-code"], '
    'input[inputmode="numeric"], input[name="name"], input[name="fullName"], '
    'input[name="age"], input[type="number"]'
)

LOGIN_OTC_BTN_SELECTOR = (
    'button:has-text("Log in with a one-time code"), '
    'a:has-text("Log in with a one-time code")'
)

FIRST_NAMES = [
    "Alex", "David", "Chris", "Daniel", "Kevin", "Ryan", "Eric", "Jason",
    "Brian", "Justin", "Michael", "Andrew", "Lucas", "Nathan", "Ethan", "Liam",
]
LAST_NAMES = [
    "Miller", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
    "White", "Harris", "Martin", "Clark", "Lewis", "Walker", "Young", "King",
]


def beep():
    if HAS_SOUND:
        winsound.Beep(1000, 250)
        winsound.Beep(1400, 250)


def _random_profile() -> tuple[str, int, int, int, int]:
    """Tạo ngẫu nhiên Họ tên, Tuổi (19–29) và Ngày sinh tương ứng."""
    full_name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
    age = random.randint(19, 29)
    year = 2026 - age
    month = random.randint(1, 12)
    day = random.randint(1, 28)
    return full_name, age, month, day, year


def _ensure_openai_password(raw_password: str) -> str:
    """OpenAI yêu cầu mật khẩu tạo mới tối thiểu 12 ký tự."""
    pwd = (raw_password or "").strip()
    if len(pwd) >= 12:
        return pwd
    return f"{pwd}Oa#2026!"[:max(12, len(pwd) + 8)]


def _find_local_chrome_exe() -> str | None:
    """Tìm chrome.exe có sẵn trên Windows."""
    candidates = [
        Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", ""))
        / "Google"
        / "Chrome"
        / "Application"
        / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return None


class BrowserLaunchError(RuntimeError):
    """Lỗi khởi động trình duyệt (chưa đụng tới acc nên không đánh dấu Lỗi / Khóa)."""


class RunStoppedError(RuntimeError):
    """Người dùng bấm Dừng trong lúc tool đang chạy/tạm dừng."""


class BrowserRunner:
    def __init__(self, config, imap_reader, sms_client, gateway_client, service_id):
        self.cfg = config
        self.imap = imap_reader
        self.sms = sms_client
        self.gateway = gateway_client
        self.service_id = service_id

    def _check_stopped(self):
        return None

    @staticmethod
    def pause_for_manual(message: str):
        beep()
        print(f"\n[CẦN THAO TÁC TAY] {message}")
        input(">>> Xử lý xong trên trình duyệt thì bấm ENTER để tool chạy tiếp...")

    @staticmethod
    def _check_fatal_openai_error(body_lower: str):
        """Phát hiện lỗi acc OpenAI đã bị xóa/khóa vĩnh viễn để tự động ghi Lỗi / Khóa và nhảy sang acc kế tiếp."""
        fatal_markers = (
            "account_deactivated",
            "deleted or deactivated",
            "account has been deleted",
            "account has been deactivated",
            "account has been disabled",
            "account_suspended",
            "user_deactivated",
        )
        if any(m in body_lower for m in fatal_markers):
            raise RuntimeError("Tài khoản OpenAI đã bị xóa hoặc vô hiệu hóa (account_deactivated).")
        if any(
            m in body_lower
            for m in ("phone_suspended", "already linked to a suspended", "linked to a suspended account")
        ):
            raise RuntimeError(
                "SĐT ViOTP bị dính acc từng bị khóa (phone_suspended) — tự động bỏ qua acc này."
            )
        if "oops, an error occurred" in body_lower and "error_code:" in body_lower:
            m_code = re.search(r"error_code:\s*([a-z0-9_.-]+)", body_lower)
            code = m_code.group(1) if m_code else "unknown"
            raise RuntimeError(f"OpenAI báo lỗi ({code}) — tự động bỏ qua acc này.")

    @staticmethod
    def _extract_6_digit_from_text(text: str, exclude: set[str] | None = None) -> str | None:
        if not text:
            return None
        exclude = exclude or set()
        patterns = (
            r"(?:chatgpt\s*code\s*is|openai\s*code\s*is|code\s*is|verification\s*code|one[- ]time\s*code|log[- ]?in\s*code|mã\s*xác\s*minh)[^\d]{0,35}(?<!\d)(\d{6})(?!\d)",
            r"(?<!\d)(\d{6})(?!\d)",
        )
        for pat in patterns:
            for match in re.finditer(pat, text, flags=re.IGNORECASE):
                code = match.group(1)
                if code not in exclude:
                    return code
        return None

    @staticmethod
    def _is_visible(page, selector: str, timeout: int = 400) -> bool:
        try:
            return page.locator(selector).first.is_visible(timeout=timeout)
        except Exception:
            return False

    @staticmethod
    def _find_visible_phone_input(page, timeout: int = 1200):
        try:
            loc = page.locator(PHONE_INPUT_SELECTOR).first
            if loc.is_visible(timeout=timeout):
                return loc
        except Exception:
            pass
        return None

    @staticmethod
    def _find_login_otc_button(page, timeout: int = 500):
        try:
            btn = page.locator(LOGIN_OTC_BTN_SELECTOR).first
            if btn.is_visible(timeout=timeout):
                return btn
        except Exception:
            pass
        return None

    @staticmethod
    def _wait_for_transition(page, old_url: str, disappear_selector: str | None = None, timeout_sec: float = 8.0):
        """Chờ trang chuyển bước xong để không bấm đúp form."""
        end = time.time() + timeout_sec
        while time.time() < end:
            if (page.url or "") != old_url:
                page.wait_for_timeout(1200)
                return True
            if disappear_selector and not BrowserRunner._is_visible(page, disappear_selector, timeout=250):
                page.wait_for_timeout(1000)
                return True
            page.wait_for_timeout(400)
        return False

    @staticmethod
    def _click_exact_button(page, names: tuple[str, ...], allow_submit: bool = True) -> bool:
        """Bấm đúng nút Continue/Authorize/Verify, né các nút mạng xã hội và Try again."""
        banned = ("google", "apple", "microsoft", "phone", "one-time", "try again", "copy", "use another")
        if allow_submit:
            try:
                submit_btn = page.locator('button[type="submit"]').first
                if submit_btn.is_visible(timeout=600) and submit_btn.is_enabled():
                    txt = (submit_btn.inner_text() or "").strip().lower()
                    if not any(bad in txt for bad in banned):
                        submit_btn.click(timeout=3000)
                        return True
            except Exception:
                pass

        for name in names:
            try:
                btn = page.get_by_role("button", name=name, exact=True).first
                if btn.is_visible(timeout=600) and btn.is_enabled():
                    btn.click(timeout=3000)
                    return True
            except Exception:
                pass
        return False

    @staticmethod
    def _click_choose_account(page, email: str) -> bool:
        """Tự động bấm chọn tài khoản tương ứng trên màn hình auth.openai.com/choose-an-account (tránh bấm nhầm nút X)."""
        email_clean = (email or "").strip()

        if email_clean:
            try:
                email_el = page.get_by_text(re.compile(re.escape(email_clean), re.IGNORECASE)).first
                if email_el.is_visible(timeout=1000):
                    email_el.click(timeout=3000)
                    return True
            except Exception:
                pass

            local_part = email_clean.split("@")[0]
            try:
                local_el = page.get_by_text(re.compile(re.escape(local_part), re.IGNORECASE)).first
                if local_el.is_visible(timeout=800):
                    local_el.click(timeout=3000)
                    return True
            except Exception:
                pass

        try:
            card = page.locator('button:has-text("@"), [role="button"]:has-text("@")').first
            if card.is_visible(timeout=800):
                box = card.bounding_box()
                if box:
                    page.mouse.click(box["x"] + box["width"] * 0.35, box["y"] + box["height"] * 0.5)
                else:
                    card.click(timeout=3000)
                return True
        except Exception:
            pass

        return False

    @staticmethod
    def _select_vietnam_country(page) -> bool:
        """Tự động chuyển dropdown mã vùng quốc gia sang Vietnam (+84)."""
        try:
            body_text = page.inner_text("body")
            if "Vietnam (+84)" in body_text or "+84" in body_text:
                return True
        except Exception:
            pass

        try:
            sel = page.locator("select").first
            if sel.is_visible(timeout=800):
                for kw in ({"value": "VN"}, {"label": "Vietnam (+84)"}, {"label": "Vietnam"}):
                    try:
                        sel.select_option(**kw)
                        page.wait_for_timeout(400)
                        return True
                    except Exception:
                        pass
        except Exception:
            pass

        trigger_selectors = (
            '[role="combobox"]',
            'button:has-text("(+")',
            'button:has-text("United States")',
            '[aria-haspopup="listbox"]',
        )
        opened = False
        for sel in trigger_selectors:
            try:
                trig = page.locator(sel).first
                if trig.is_visible(timeout=800):
                    trig.click(timeout=3000)
                    page.wait_for_timeout(600)
                    opened = True
                    break
            except Exception:
                pass

        if not opened:
            return False

        try:
            search_box = page.locator(
                '[role="listbox"] input, [role="dialog"] input, input[placeholder*="Search" i]'
            ).first
            if search_box.is_visible(timeout=600):
                search_box.fill("Vietnam", timeout=2000)
                page.wait_for_timeout(400)
        except Exception:
            pass

        option_selectors = (
            '[role="option"]:has-text("Vietnam")',
            'li:has-text("Vietnam")',
            'button:has-text("Vietnam")',
            'div[role="menuitem"]:has-text("Vietnam")',
            'text="Vietnam (+84)"',
        )
        for opt_sel in option_selectors:
            try:
                opt = page.locator(opt_sel).first
                if opt.is_visible(timeout=1500):
                    opt.scroll_into_view_if_needed()
                    opt.click(timeout=3000)
                    page.wait_for_timeout(500)
                    return True
            except Exception:
                pass

        try:
            page.keyboard.type("Vietnam", delay=40)
            page.wait_for_timeout(300)
            page.keyboard.press("Enter")
            page.wait_for_timeout(500)
            if "Vietnam" in page.inner_text("body") or "+84" in page.inner_text("body"):
                return True
        except Exception:
            pass

        return False

    @staticmethod
    def _force_fill_input(page, loc, value: str) -> bool:
        """Điền giá trị vào ô input React cực nhanh (không chờ 30s) và kiểm tra chắc chắn đã nhận chữ/số."""
        try:
            current = (loc.input_value(timeout=800) or "").strip()
            if current:
                return True
        except Exception:
            pass

        # Cách 1: force click + fill
        try:
            loc.click(force=True, timeout=1500)
            loc.fill(value, timeout=1500)
            if (loc.input_value(timeout=800) or "").strip():
                return True
        except Exception:
            pass

        # Cách 2: focus + gõ từng ký tự
        try:
            loc.focus(timeout=1000)
            page.keyboard.press("Control+a")
            page.keyboard.type(value, delay=35)
            if (loc.input_value(timeout=800) or "").strip():
                return True
        except Exception:
            pass

        # Cách 3: gán trực tiếp qua React native value setter + bắn event input/change
        try:
            loc.evaluate(
                """(el, val) => {
                    el.focus();
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, val);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                value,
            )
            if (loc.input_value(timeout=800) or "").strip():
                return True
        except Exception:
            pass

        return False

    @staticmethod
    def _fill_random_name_and_birthday(page) -> bool:
        """
        Tự động điền nhanh Tên + Tuổi (19–29) cho màn hình 'How old are you?'
        hoặc Tên + Ngày sinh cho màn hình 'Tell us about you'.
        Khắc phục hoàn toàn lỗi treo 30s do floating label che ô Age.
        """
        full_name, age, month, day, year = _random_profile()
        age_str = str(age)
        name_loc = None
        name_filled = False
        age_or_bday_filled = False

        # Lấy danh sách tất cả ô <input> đang hiển thị trên form (loại trừ hidden/checkbox/radio/button)
        visible_inputs = []
        try:
            for el in page.locator("input").all():
                try:
                    if el.is_visible():
                        itype = (el.get_attribute("type") or "text").lower()
                        if itype not in ("hidden", "checkbox", "radio", "submit", "button"):
                            visible_inputs.append(el)
                except Exception:
                    pass
        except Exception:
            pass

        # TRƯỜNG HỢP CHUẨN NHẤT: màn hình 'How old are you?' có đúng 2 ô <input> (Ô 0: Full name, Ô 1: Age)
        if len(visible_inputs) >= 2:
            name_loc = visible_inputs[0]
            name_filled = BrowserRunner._force_fill_input(page, visible_inputs[0], full_name)
            age_or_bday_filled = BrowserRunner._force_fill_input(page, visible_inputs[1], age_str)

        # Nếu chưa điền được Full name (chỉ có 1 ô input hoặc giao diện khác)
        if not name_filled:
            if visible_inputs:
                name_loc = visible_inputs[0]
                name_filled = BrowserRunner._force_fill_input(page, visible_inputs[0], full_name)
            else:
                try:
                    loc = page.get_by_label("Full name", exact=False).first
                    if loc.is_visible(timeout=500):
                        name_loc = loc
                        name_filled = BrowserRunner._force_fill_input(page, loc, full_name)
                except Exception:
                    pass

        # Nếu ô thứ 2 là React Aria spinbutton (month/day/year - giao diện Birthday cũ)
        if not age_or_bday_filled:
            try:
                month_spin = page.locator(
                    '[role="spinbutton"][data-type="month"], [role="spinbutton"][aria-label*="month" i]'
                ).first
                day_spin = page.locator(
                    '[role="spinbutton"][data-type="day"], [role="spinbutton"][aria-label*="day" i]'
                ).first
                year_spin = page.locator(
                    '[role="spinbutton"][data-type="year"], [role="spinbutton"][aria-label*="year" i]'
                ).first
                if (
                    month_spin.is_visible(timeout=400)
                    and day_spin.is_visible(timeout=400)
                    and year_spin.is_visible(timeout=400)
                ):
                    month_spin.click(force=True, timeout=1500)
                    page.keyboard.type(f"{month:02d}")
                    day_spin.click(force=True, timeout=1500)
                    page.keyboard.type(f"{day:02d}")
                    year_spin.click(force=True, timeout=1500)
                    page.keyboard.type(f"{year:04d}")
                    age_or_bday_filled = True
            except Exception:
                pass

        # Nếu ô Age không phải <input> mà là custom combobox / button / div
        if not age_or_bday_filled:
            try:
                age_box = page.locator(
                    '[role="combobox"], button:has-text("Age"), [aria-label*="Age" i], div:text-is("Age")'
                ).first
                if age_box.is_visible(timeout=500):
                    age_box.click(force=True, timeout=1500)
                    page.wait_for_timeout(300)
                    opt = page.locator(f'[role="option"]:text-is("{age_str}"), li:text-is("{age_str}")').first
                    if opt.is_visible(timeout=500):
                        opt.click(force=True, timeout=1500)
                        age_or_bday_filled = True
                    else:
                        page.keyboard.type(age_str, delay=35)
                        age_or_bday_filled = True
            except Exception:
                pass

        # Fallback cuối cùng: từ ô Full name bấm Tab sang ô Age rồi gõ thẳng số tuổi
        if not age_or_bday_filled and name_loc is not None:
            try:
                name_loc.click(force=True, timeout=1500)
                page.wait_for_timeout(150)
                page.keyboard.press("Tab")
                page.wait_for_timeout(200)
                page.keyboard.type(age_str, delay=35)
                age_or_bday_filled = True
            except Exception:
                pass

        if name_filled and age_or_bday_filled:
            print(f"  -> Đã điền ngẫu nhiên hồ sơ: {full_name} | Tuổi: {age}")
            old_url = page.url or ""
            page.wait_for_timeout(350)
            BrowserRunner._click_exact_button(page, ("Continue", "Agree", "Finish", "Next"))
            BrowserRunner._wait_for_transition(page, old_url, timeout_sec=6.0)
            return True

        return False

    @staticmethod
    def _launch_persistent(p, user_data_dir: str):
        base_kwargs = {
            "user_data_dir": user_data_dir,
            "headless": False,
            "no_viewport": True,
            "args": ["--start-maximized"],
        }

        attempts = [("Microsoft Edge (msedge)", {"channel": "msedge"})]

        chrome_exe = _find_local_chrome_exe()
        if chrome_exe:
            attempts.append((f"Google Chrome ({chrome_exe})", {"executable_path": chrome_exe}))

        attempts.append(("Google Chrome (channel=chrome)", {"channel": "chrome"}))
        attempts.append(("Chromium mặc định", {}))

        last_err = None
        for label, extra in attempts:
            try:
                print(f"  -> Đang mở trình duyệt: {label}")
                return p.chromium.launch_persistent_context(**base_kwargs, **extra)
            except Exception as exc:
                last_err = exc
                print(f"  -> Không mở được {label}, thử phương án kế tiếp...")

        raise BrowserLaunchError(
            f"Không khởi động được trình duyệt nào (Edge/Chrome/Chromium). Chi tiết: {last_err}"
        )

    def _login_outlook(self, page, email: str, password: str, alias_email: str):
        print(f"  [1/4] Đăng nhập Outlook: {email}")
        page.goto("https://login.live.com/", wait_until="domcontentloaded")

        try:
            page.locator('input[type="email"]').fill(email, timeout=15000)
            page.locator('button[type="submit"], input[type="submit"]').first.click()
            page.wait_for_timeout(1500)

            page.locator('input[type="password"]').fill(password, timeout=15000)
            page.locator('button[type="submit"], input[type="submit"]').first.click()
            page.wait_for_timeout(2500)
        except PWTimeout:
            self.pause_for_manual("Không thấy ô đăng nhập Outlook hoặc dính Captcha. Tự đăng nhập giúp tao.")

        try:
            body_lower = page.inner_text("body").lower()
        except Exception:
            body_lower = ""

        if any(
            k in body_lower
            for k in (
                "your account has been locked",
                "tài khoản của bạn đã bị khóa",
                "account or password is incorrect",
                "mật khẩu của bạn không chính xác",
            )
        ):
            raise RuntimeError("Tài khoản Hotmail bị khóa hoặc sai mật khẩu.")

        if any(
            k in body_lower
            for k in ("protect your account", "bảo vệ tài khoản", "security info", "thông tin bảo mật")
        ):
            print(f"  -> Microsoft đòi email khôi phục, đang điền alias: {alias_email}")
            try:
                email_input = page.locator('input[type="email"], input[name="EmailAddress"]').first
                if email_input.is_visible(timeout=5000):
                    otp_request_ts = time.time()
                    email_input.fill(alias_email)
                    page.locator('button[type="submit"], input[type="submit"]').first.click()
                    print("  -> Đang đọc mã xác minh Microsoft qua Gmail IMAP...")
                    code = self.imap.poll_latest_otp(
                        sender_keywords=("microsoft", "accountprotection"),
                        since_ts=otp_request_ts,
                        target_alias=alias_email,
                        timeout=self.cfg.imap_timeout,
                        poll_interval=self.cfg.imap_poll_interval,
                    )
                    if code:
                        print(f"  -> Nhận được mã Microsoft: {code}")
                        page.locator('input[type="text"], input[type="tel"], input[name="iOttText"]').first.fill(code)
                        page.locator('button[type="submit"], input[type="submit"]').first.click()
                        page.wait_for_timeout(2500)
                    else:
                        self.pause_for_manual("Hết giờ chưa thấy mã Microsoft trong Gmail. Tự nhập mã giúp tao.")
            except Exception:
                self.pause_for_manual(
                    "Bước thêm email khôi phục khác giao diện chuẩn. Hoàn tất tay bước này rồi Tiếp tục."
                )

        try:
            stay_btn = page.locator('button:has-text("Yes"), input[value="Yes"], button:has-text("Có")').first
            if stay_btn.is_visible(timeout=4000):
                stay_btn.click()
                page.wait_for_timeout(2000)
        except Exception:
            pass

        page.goto("https://outlook.live.com/mail/0/", wait_until="domcontentloaded")
        page.wait_for_timeout(3000)

    def _snapshot_latest_openai_code(self, outlook_page) -> str | None:
        """Ghi nhớ mã OpenAI cũ nhất đang nằm sẵn trong Outlook để tránh đọc nhầm mã cũ."""
        try:
            mail_item = outlook_page.locator(
                'div[role="option"]:has-text("OpenAI"), div[role="option"]:has-text("ChatGPT")'
            ).first
            if mail_item.is_visible(timeout=1200):
                return self._extract_6_digit_from_text(mail_item.inner_text())
        except Exception:
            pass
        return None

    def _pull_openai_email_code(self, outlook_page, oa_page, used_codes: set[str]) -> bool:
        print("  -> Đang đợi mã xác minh OpenAI 6 số mới trong tab Outlook...")
        code = None
        for attempt in range(1, 16):
            self._check_stopped()
            outlook_page.bring_to_front()
            outlook_page.wait_for_timeout(4000)

            if attempt in (5, 10):
                try:
                    outlook_page.reload(wait_until="domcontentloaded")
                    outlook_page.wait_for_timeout(3000)
                except Exception:
                    pass

            try:
                mail_item = outlook_page.locator(
                    'div[role="option"]:has-text("OpenAI"), div[role="option"]:has-text("ChatGPT")'
                ).first
                if mail_item.is_visible(timeout=2000):
                    preview_code = self._extract_6_digit_from_text(mail_item.inner_text(), exclude=used_codes)
                    if preview_code:
                        code = preview_code
                        break

                    mail_item.click()
                    outlook_page.wait_for_timeout(1500)
                    body_text = outlook_page.inner_text("body")
                    code = self._extract_6_digit_from_text(body_text, exclude=used_codes)
                    if code:
                        break
            except Exception:
                pass

        oa_page.bring_to_front()
        if code:
            used_codes.add(code)
            print(f"  -> Đọc được mã OpenAI: {code}")
            old_url = oa_page.url or ""
            code_input = oa_page.locator(f'{CODE_INPUT_SELECTOR}, input[type="text"]').first
            code_input.fill("")
            code_input.fill(code)
            oa_page.wait_for_timeout(500)
            self._click_exact_button(oa_page, ("Continue", "Verify"))
            self._wait_for_transition(oa_page, old_url, disappear_selector=CODE_INPUT_SELECTOR, timeout_sec=10.0)
            return True

        self.pause_for_manual("Không tự đọc được mã OpenAI mới từ Outlook. Tự copy mã dán vào rồi bấm Tiếp tục.")
        return False

    def _verify_phone_on_page(self, page) -> str:
        """Đổi mã vùng sang Vietnam (+84), chọn Text Message rồi mới gọi ViOTP thuê số."""
        phone_input = self._find_visible_phone_input(page, timeout=5000)
        if phone_input is None:
            raise RuntimeError("Không thấy ô nhập SĐT trên trang OpenAI. Đã dừng để không trừ tiền ViOTP.")

        if self._select_vietnam_country(page):
            print("  -> Đã chuyển mã vùng sang Vietnam (+84).")
        else:
            self.pause_for_manual(
                "Không tự đổi được mã vùng sang Vietnam (+84). Chọn tay Vietnam (+84) rồi bấm Tiếp tục."
            )

        try:
            sms_tab = page.locator('button:has-text("Text Message"), [role="tab"]:has-text("Text Message")').first
            if sms_tab.is_visible(timeout=1000):
                sms_tab.click()
                page.wait_for_timeout(300)
        except Exception:
            pass

        self._check_stopped()
        rental = self.sms.request_number(self.service_id)
        rental_id = rental["id"]
        phone_digits = str(rental["phoneLocal"]).strip().lstrip("0")
        phone_with_zero = f"0{phone_digits}"
        print(f"  -> Đã thuê số Vinaphone: {phone_digits} (ID: {rental_id} | Ví còn: {rental.get('balance')}đ)")

        phone_input = self._find_visible_phone_input(page, timeout=3000)
        if phone_input is None:
            raise RuntimeError("Mất ô nhập SĐT sau khi thuê số ViOTP. Đã dừng bước này.")
        phone_input.fill("")
        phone_input.fill(phone_digits)
        page.wait_for_timeout(800)

        page_text = page.inner_text("body").lower()
        if "whatsapp" in page_text and "switched" in page_text:
            raise RuntimeError("OpenAI ép chuyển sang WhatsApp! Đã dừng để ViOTP tự hoàn tiền. Hãy đổi IP 4G.")

        self._click_exact_button(page, ("Send code", "Continue", "Next"))
        page.wait_for_timeout(1500)

        body_after_send = page.inner_text("body").lower()
        if "not valid" in body_after_send:
            phone_input = self._find_visible_phone_input(page, timeout=2000)
            if phone_input is not None:
                phone_input.fill("")
                phone_input.fill(phone_with_zero)
                page.wait_for_timeout(500)
                self._click_exact_button(page, ("Send code", "Continue", "Next"))
                page.wait_for_timeout(1500)
                body_after_send = page.inner_text("body").lower()

        if any(
            k in body_after_send
            for k in (
                "phone_suspended",
                "suspended account",
                "already linked to a suspended",
            )
        ):
            raise RuntimeError(
                f"SĐT {phone_digits} đã bị liên kết với acc bị khóa trước đó (phone_suspended). "
                "Không có OTP gửi đi nên ViOTP sẽ tự hoàn tiền; acc của bạn không bị mất, hãy chạy lại với số khác."
            )

        if any(
            k in body_after_send
            for k in (
                "already in use",
                "different phone number",
                "too many",
                "maximum number of",
                "unsupported phone",
            )
        ):
            raise RuntimeError(
                f"SĐT {phone_digits} đã được dùng trước đó trên OpenAI (Phone already in use). "
                "Không có OTP gửi đi nên ViOTP sẽ tự hoàn tiền sau khi đơn hết hạn."
            )

        print("  -> Đang đợi OTP SMS từ ViOTP (5s/lần)...")
        otp_res = self.sms.poll_otp(
            rental_id,
            poll_interval=self.cfg.otp_poll_interval,
            timeout=self.cfg.otp_timeout,
            stop_event=getattr(self, "_stop_event", None),
        )
        self._check_stopped()

        if otp_res["status"] != 1 or not otp_res.get("code"):
            raise RuntimeError("Hết giờ (4-7 phút) không có OTP, ViOTP đã hoàn tiền.")

        sms_code = otp_res["code"]
        print(f"  -> Nhận được OTP SMS: {sms_code}")
        old_url = page.url or ""
        otp_box = page.locator(CODE_INPUT_SELECTOR).first
        if not self._is_visible(page, CODE_INPUT_SELECTOR, timeout=1500):
            otp_box = page.locator('input[type="text"], input[type="tel"], input[name="code"]').first
        otp_box.fill(sms_code)
        page.wait_for_timeout(500)
        self._click_exact_button(page, ("Continue", "Verify"))
        self._wait_for_transition(page, old_url, timeout_sec=10.0)
        try:
            self._check_fatal_openai_error(page.inner_text("body").lower())
        except RuntimeError:
            raise
        except Exception:
            pass
        return phone_digits

    def _register_or_login_chatgpt(self, context, outlook_page, email: str, password: str, used_codes: set[str]) -> str | None:
        """
        Chặng 1: Đăng ký / đăng nhập trên chatgpt.com trước khi mở OAuth.
        """
        print("  [2/4] Tạo tài khoản / đăng nhập trên chatgpt.com trước để lấy phiên sạch...")
        oa_page = context.new_page()
        oa_page.goto("https://chatgpt.com/", wait_until="domcontentloaded")
        oa_page.wait_for_timeout(2500)

        try:
            entry_btn = oa_page.locator(
                'button:has-text("Log in"), a:has-text("Log in"), '
                'button:has-text("Sign up"), a:has-text("Sign up")'
            ).first
            if entry_btn.is_visible(timeout=4000):
                entry_btn.click()
                oa_page.wait_for_timeout(2000)
        except Exception:
            pass

        phone_local = None
        email_filled = False
        password_filled = False
        one_time_code_clicked = False
        email_code_submitted = False
        email_code_attempts = 0
        manual_paused_once = False
        idle_ticks = 0
        deadline = time.time() + 180

        while time.time() < deadline:
            self._check_stopped()
            current_url = oa_page.url or ""
            on_auth_domain = "auth.openai.com" in current_url or "/auth/" in current_url
            has_any_input = self._is_visible(oa_page, ANY_FORM_INPUT_SELECTOR, timeout=300)
            has_login_prompt = self._is_visible(
                oa_page,
                'button:has-text("Log in"), a:has-text("Log in"), button:has-text("Sign up"), a:has-text("Sign up")',
                timeout=300,
            )

            if "chatgpt.com" in current_url and not on_auth_domain and not has_any_input and not has_login_prompt:
                print("  -> Đã vào phiên ChatGPT thành công, chuyển sang lấy OAuth EasyCLIProxyAPI...")
                oa_page.wait_for_timeout(1500)
                return phone_local

            try:
                body_lower = oa_page.inner_text("body").lower()
            except Exception:
                body_lower = ""

            # 0. Kiểm tra lỗi chết acc vĩnh viễn (account_deactivated / deleted) -> bỏ qua ngay, không treo
            self._check_fatal_openai_error(body_lower)

            # 1. Nếu hiện ô SĐT ngay lúc tạo acc -> ver luôn
            if phone_local is None and self._find_visible_phone_input(oa_page, timeout=400) is not None:
                print("  -> Phát hiện màn hình xác minh SĐT trên ChatGPT, tiến hành thuê SIM Vina...")
                phone_local = self._verify_phone_on_page(oa_page)
                idle_ticks = 0
                continue

            # 2. Màn hình điền Tên & Tuổi / Ngày sinh
            if any(k in body_lower for k in ("how old are you", "tell us about you", "birthday", "full name", "date of birth")):
                if self._fill_random_name_and_birthday(oa_page):
                    idle_ticks = 0
                    continue

            # 3. Màn hình mật khẩu (tạo mới vs acc có sẵn)
            if self._is_visible(oa_page, 'input[type="password"]', timeout=300):
                is_create_password = any(
                    k in body_lower for k in ("create a password", "create your password", "set a password")
                )
                otc_blocked = (
                    "couldn't send you a one-time code" in body_lower
                    or "couldn’t send you a one-time code" in body_lower
                )

                if (is_create_password or otc_blocked) and not password_filled:
                    new_pwd = _ensure_openai_password(password)
                    print("  -> Tài khoản mới, tự đặt mật khẩu OpenAI (tối thiểu 12 ký tự) và bấm Continue...")
                    old_url = oa_page.url or ""
                    oa_page.locator('input[type="password"]').first.fill(new_pwd)
                    oa_page.wait_for_timeout(500)
                    self._click_exact_button(oa_page, ("Continue", "Sign up"))
                    password_filled = True
                    idle_ticks = 0
                    self._wait_for_transition(oa_page, old_url, disappear_selector='input[type="password"]', timeout_sec=8.0)
                    continue

                login_otc_btn = self._find_login_otc_button(oa_page, timeout=400)
                if login_otc_btn is not None and not one_time_code_clicked and not otc_blocked:
                    print("  -> Acc đã có sẵn OpenAI, bấm 'Log in with a one-time code' để lấy mã từ Outlook...")
                    old_url = oa_page.url or ""
                    login_otc_btn.click()
                    one_time_code_clicked = True
                    idle_ticks = 0
                    self._wait_for_transition(oa_page, old_url, disappear_selector='input[type="password"]', timeout_sec=8.0)
                    continue

                idle_ticks += 1
                if idle_ticks >= 8 and not manual_paused_once:
                    manual_paused_once = True
                    self.pause_for_manual("Đang kẹt ở màn hình mật khẩu OpenAI. Tự xử lý rồi bấm Tiếp tục.")
                    idle_ticks = 0
                oa_page.wait_for_timeout(1000)
                continue

            # 4. Màn hình nhập mã xác minh email 6 số
            code_box_visible = self._is_visible(oa_page, CODE_INPUT_SELECTOR, timeout=300)
            is_code_screen = code_box_visible or any(
                k in body_lower
                for k in (
                    "check your inbox",
                    "check your email",
                    "enter code",
                    "enter the code",
                    "verification code",
                    "verify your email",
                    "we sent a",
                    "kiểm tra hộp thư",
                )
            )
            if is_code_screen:
                code_has_error = any(k in body_lower for k in ("incorrect", "invalid", "expired", "wrong code"))
                if (not email_code_submitted or code_has_error) and email_code_attempts < 2:
                    email_code_attempts += 1
                    email_code_submitted = True
                    self._pull_openai_email_code(outlook_page, oa_page, used_codes)
                    idle_ticks = 0
                    continue
                idle_ticks += 1
                oa_page.wait_for_timeout(1000)
                continue

            # 5. Màn hình điền email
            email_selector = 'input[type="email"], input[name="email"], input[name="username"]'
            if self._is_visible(oa_page, email_selector, timeout=300):
                if not email_filled:
                    old_url = oa_page.url or ""
                    oa_page.locator(email_selector).first.fill(email)
                    oa_page.wait_for_timeout(500)
                    self._click_exact_button(oa_page, ("Continue",))
                    email_filled = True
                    idle_ticks = 0
                    self._wait_for_transition(oa_page, old_url, disappear_selector=email_selector, timeout_sec=8.0)
                    continue
                idle_ticks += 1
                if idle_ticks >= 10 and not manual_paused_once:
                    manual_paused_once = True
                    self.pause_for_manual("Dính Cloudflare/Captcha ở bước email. Tự xử lý rồi bấm Tiếp tục.")
                    idle_ticks = 0
                oa_page.wait_for_timeout(1000)
                continue

            idle_ticks += 1
            if idle_ticks >= 15 and not manual_paused_once:
                manual_paused_once = True
                self.pause_for_manual("Đang dừng trên trang đăng ký ChatGPT. Tự xử lý bước hiện tại rồi bấm Tiếp tục.")
                idle_ticks = 0

            oa_page.wait_for_timeout(1000)

        raise RuntimeError("Hết giờ đăng ký/đăng nhập ChatGPT trước khi mở OAuth.")

    def _oauth_sync_after_login(self, context, email: str, phone_local: str | None) -> str:
        """
        Chặng 2: Mở link OAuth EasyCLIProxyAPI sau khi đã có sẵn phiên đăng nhập OpenAI.
        Tự động bấm chọn tài khoản trên màn hình 'Choose an account', ver SĐT (+84) và Authorize.
        """
        print("  [3/4 -> 4/4] Mở OAuth EasyCLIProxyAPI với phiên đã đăng nhập...")
        oauth_page = context.new_page()
        captured = {"url": None, "direct_ok": False, "direct_status": None}

        def _is_callback_url(url: str) -> bool:
            return url.startswith(("http://localhost:1455", "http://127.0.0.1:1455")) and "code=" in url

        def on_request(req):
            if _is_callback_url(req.url):
                captured["url"] = req.url

        def on_response(resp):
            if _is_callback_url(resp.url):
                captured["url"] = resp.url
                captured["direct_status"] = resp.status
                if 200 <= resp.status < 300:
                    captured["direct_ok"] = True

        oauth_page.on("request", on_request)
        oauth_page.on("response", on_response)

        current_oauth_state = {"value": ""}

        def _open_fresh_oauth():
            fresh_url = self.gateway.get_oauth_url()
            m_state = re.search(r"[?&]state=([^&]+)", fresh_url)
            current_oauth_state["value"] = m_state.group(1) if m_state else ""
            oauth_page.goto(fresh_url, wait_until="domcontentloaded")
            oauth_page.wait_for_timeout(2000)

        _open_fresh_oauth()

        invalid_state_retries = 0
        last_click_ts = 0.0
        manual_paused_once = False
        idle_ticks = 0
        deadline = time.time() + 120

        while time.time() < deadline and not captured["url"]:
            self._check_stopped()
            current_url = oauth_page.url or ""
            if _is_callback_url(current_url):
                captured["url"] = current_url
                break

            try:
                body_lower = oauth_page.inner_text("body").lower()
            except Exception:
                body_lower = ""

            if "invalid_state" in body_lower or "session ended" in body_lower:
                if invalid_state_retries < 2:
                    invalid_state_retries += 1
                    print(f"  -> Làm mới link OAuth (lần {invalid_state_retries}/2)...")
                    _open_fresh_oauth()
                    idle_ticks = 0
                    continue
                raise RuntimeError("Vẫn gặp OAuth invalid_state sau 2 lần làm mới.")

            # Kiểm tra lỗi chết acc vĩnh viễn
            self._check_fatal_openai_error(body_lower)

            # 1. Tự bấm chọn tài khoản trên màn hình 'Choose an account to continue to Codex'
            if "choose-an-account" in current_url or "choose an account" in body_lower:
                if (time.time() - last_click_ts) >= 2.5:
                    old_url = current_url
                    if self._click_choose_account(oauth_page, email):
                        print(f"  -> Đã tự bấm chọn tài khoản: {email}")
                        last_click_ts = time.time()
                        idle_ticks = 0
                        self._wait_for_transition(oauth_page, old_url, timeout_sec=8.0)
                        continue

            # 2. Nếu luồng OAuth Codex bật màn hình đòi xác minh SĐT -> đổi +84 & thuê SIM ViOTP
            if phone_local is None and self._find_visible_phone_input(oauth_page, timeout=400) is not None:
                print("  [3/4] Phát hiện màn hình xác minh SĐT trong OAuth, tiến hành thuê SIM Vina...")
                phone_local = self._verify_phone_on_page(oauth_page)
                deadline = time.time() + 45
                idle_ticks = 0
                continue

            # 3. Nếu OAuth bất ngờ hỏi thêm Tên & Tuổi
            if any(k in body_lower for k in ("how old are you", "tell us about you", "full name")):
                if self._fill_random_name_and_birthday(oauth_page):
                    idle_ticks = 0
                    continue

            # 4. Bấm Authorize / Allow / Continue ở màn hình cấp quyền OAuth
            has_any_input = self._is_visible(oauth_page, ANY_FORM_INPUT_SELECTOR, timeout=250)
            if not has_any_input and (time.time() - last_click_ts) >= 2.5:
                clicked = self._click_exact_button(
                    oauth_page, ("Authorize", "Allow", "Continue", "Accept"), allow_submit=True
                )
                if clicked:
                    last_click_ts = time.time()
                    idle_ticks = 0
                    oauth_page.wait_for_timeout(1500)
                    continue

            idle_ticks += 1
            if idle_ticks >= 15 and not manual_paused_once:
                manual_paused_once = True
                self.pause_for_manual(
                    "Đang dừng trên tab OAuth (có thể dính Cloudflare/Captcha). Xử lý xong rồi bấm Tiếp tục."
                )
                idle_ticks = 0
                deadline = time.time() + 60
                continue

            oauth_page.wait_for_timeout(1000)

        if not captured["url"]:
            self.pause_for_manual("Chưa bắt được callback localhost:1455. Hoàn tất trên tab OAuth rồi bấm Tiếp tục.")
            if not captured["url"] and "code=" in (oauth_page.url or ""):
                captured["url"] = oauth_page.url

        if not captured["url"]:
            raise RuntimeError("Không bắt được callback URL chứa code & state cho EasyCLIProxyAPI.")

        def _wait_gateway_exchange(timeout_sec: float = 20.0) -> tuple[str, str]:
            end = time.time() + timeout_sec
            last_status, last_err = "", ""
            while time.time() < end:
                self._check_stopped()
                status, err = self.gateway.check_auth_status_detail(current_oauth_state["value"])
                if status:
                    last_status, last_err = status, err
                if status == "ok":
                    return "ok", ""
                if status == "error":
                    return "error", err
                if not status and self.gateway.has_codex_auth_email(email):
                    return "ok", ""
                oauth_page.wait_for_timeout(500)
            return last_status, last_err

        status, err = _wait_gateway_exchange(timeout_sec=18.0 if captured["direct_ok"] else 3.0)
        if status == "ok":
            print("  -> EasyCLIProxyAPI đã nhận callback và lưu token Codex thành công.")
        elif status == "error":
            raise RuntimeError(f"EasyCLIProxyAPI đổi token OAuth thất bại: {err or 'code_exchange_failed'}")
        elif captured["direct_ok"]:
            if not self.gateway.has_codex_auth_email(email):
                raise RuntimeError("EasyCLIProxyAPI nhận callback nhưng chưa tạo được file token Codex (có thể rớt mạng khi đổi token).")
            print("  -> EasyCLIProxyAPI đã lưu token Codex thành công.")
        else:
            try:
                res = self.gateway.submit_callback(captured["url"])
                print(f"  -> Nạp EasyCLIProxyAPI thành công: {res}")
            except Exception as exc:
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code == 409 or "409" in str(exc):
                    print(
                        "  -> EasyCLIProxyAPI báo 409 Conflict (callback đã được nhận tự động qua localhost:1455 trước đó)."
                    )
                else:
                    raise
            status2, err2 = _wait_gateway_exchange(timeout_sec=18.0)
            if status2 == "error":
                raise RuntimeError(f"EasyCLIProxyAPI đổi token OAuth thất bại: {err2 or 'code_exchange_failed'}")
            if status2 != "ok" and not self.gateway.has_codex_auth_email(email):
                raise RuntimeError("EasyCLIProxyAPI chưa lưu được file token Codex sau khi gửi callback.")

        return phone_local or "Không cần SĐT"

    def run_account(self, email: str, password: str, alias_email: str) -> dict:
        user_data_dir = tempfile.mkdtemp(prefix="oa_profile_")
        with sync_playwright() as p:
            context = self._launch_persistent(p, user_data_dir)
            outlook_page = context.pages[0] if context.pages else context.new_page()
            try:
                self._login_outlook(outlook_page, email, password, alias_email)
                used_codes: set[str] = set()
                old_code = self._snapshot_latest_openai_code(outlook_page)
                if old_code:
                    used_codes.add(old_code)

                phone_local = self._register_or_login_chatgpt(context, outlook_page, email, password, used_codes)
                final_phone = self._oauth_sync_after_login(context, email, phone_local)
                return {"status": "DONE", "phone": final_phone}
            finally:
                try:
                    context.close()
                except Exception:
                    pass
                time.sleep(0.5)
                shutil.rmtree(user_data_dir, ignore_errors=True)
