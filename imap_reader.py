import email
import imaplib
import re
import time
from email.utils import parsedate_to_datetime


class ImapOtpReader:
    def __init__(self, gmail_user, app_password, host="imap.gmail.com", port=993):
        self.gmail_user = gmail_user
        self.app_password = app_password
        self.host = host
        self.port = port

    def check_connection(self):
        try:
            with imaplib.IMAP4_SSL(self.host, self.port, timeout=10) as c:
                c.login(self.gmail_user, self.app_password)
            return True, "IMAP connection OK"
        except Exception as e:
            return False, str(e)

    @staticmethod
    def _strip_html(raw_html: str) -> str:
        text = re.sub(r"<style[^>]*>.*?</style>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"<script[^>]*>.*?</script>", " ", text, flags=re.IGNORECASE | re.DOTALL)
        text = re.sub(r"<[^>]+>", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def extract_otp_6_digits(text: str) -> str | None:
        if not text:
            return None
        # Ưu tiên mã nằm gần từ khóa code / security / verification
        contextual = re.search(
            r"(?:security\s*code|verification\s*code|one[- ]time\s*code|mã\s*bảo\s*mật|mã\s*xác\s*minh|code)[^\d]{0,40}(?<!\d)(\d{6})(?!\d)",
            text,
            flags=re.IGNORECASE,
        )
        if contextual:
            return contextual.group(1)
        m = re.search(r"(?<!\d)(\d{6})(?!\d)", text)
        return m.group(1) if m else None

    @staticmethod
    def _get_msg_timestamp(msg) -> float | None:
        date_hdr = msg.get("Date")
        if not date_hdr:
            return None
        try:
            dt = parsedate_to_datetime(date_hdr)
            return dt.timestamp()
        except Exception:
            return None

    def poll_latest_otp(
        self,
        sender_keywords=("microsoft", "openai"),
        since_ts: float | None = None,
        target_alias: str | None = None,
        timeout: int = 120,
        poll_interval: int = 5,
    ) -> str | None:
        if since_ts is None:
            since_ts = time.time() - 60

        alias_lower = target_alias.strip().lower() if target_alias else None
        deadline = time.time() + timeout

        while time.time() < deadline:
            try:
                with imaplib.IMAP4_SSL(self.host, self.port, timeout=10) as c:
                    c.login(self.gmail_user, self.app_password)
                    c.select("INBOX")
                    _, data = c.search(None, "ALL")
                    msg_nums = data[0].split()[-25:] if data and data[0] else []

                    for num in reversed(msg_nums):
                        _, raw = c.fetch(num, "(RFC822)")
                        if not raw or not raw[0]:
                            continue
                        msg = email.message_from_bytes(raw[0][1])

                        # Bỏ qua mail cũ trước thời điểm yêu cầu OTP (tránh lấy nhầm OTP acc trước)
                        msg_ts = self._get_msg_timestamp(msg)
                        if msg_ts is not None and msg_ts < (since_ts - 20):
                            continue

                        sender = (msg.get("From") or "").lower()
                        if not any(k.lower() in sender for k in sender_keywords):
                            continue

                        # Nếu truyền vào alias cụ thể, kiểm tra header To/Delivered-To khớp alias đó
                        if alias_lower:
                            recipients = " ".join(
                                str(msg.get(h) or "")
                                for h in ("To", "Delivered-To", "X-Original-To", "Envelope-To")
                            ).strip().lower()
                            if recipients and alias_lower not in recipients:
                                continue

                        plain_parts = []
                        html_parts = []
                        for part in msg.walk() if msg.is_multipart() else [msg]:
                            ctype = part.get_content_type()
                            if ctype in ("text/plain", "text/html"):
                                payload = part.get_payload(decode=True)
                                if payload:
                                    decoded = payload.decode(errors="ignore")
                                    if ctype == "text/plain":
                                        plain_parts.append(decoded)
                                    else:
                                        html_parts.append(self._strip_html(decoded))

                        body = "\n".join(plain_parts) if plain_parts else "\n".join(html_parts)
                        code = self.extract_otp_6_digits(body)
                        if code:
                            return code
            except Exception:
                pass

            time.sleep(poll_interval)
        return None
