import tempfile
from pathlib import Path
from unittest.mock import patch
import email

import config_manager as cm
from browser_runner import RunStoppedError
from gateway_client import GatewayClient
from gui import GuiBrowserRunner
from sms_client import SmsClient

rows, skipped = cm.parse_account_records(
    "Email|Password|Status|Phone|Note\n"
    "one@example.com|pw1|Đã ver SĐT|+84912345678|ok\n"
    "two@example.com|pw2|Lỗi / Khóa||account_deactivated\n"
    "three@example.com|pw3|Chưa dùng\n"
    "[1] four@example.com|pw4|extra|clientid\n"
    "one@example.com|duplicate|pending\n"
    "header junk"
)
assert len(rows) == 4, rows
assert rows[0]["status"] == "DONE" and rows[0]["phone"] == "+84912345678", rows[0]
assert rows[1]["status"] == "DEACTIVATED", rows[1]
assert rows[2]["status"] == "PENDING", rows[2]
assert rows[3]["password"] == "pw4", rows[3]
assert skipped >= 2, skipped
assert cm.normalize_queue_status("RUNNING") == "PENDING"

with tempfile.TemporaryDirectory() as tmp:
    csv_path = Path(tmp) / "acc.csv"
    csv_path.write_text(
        "Email,Password,Status,Note\n"
        "five@example.com,pw5,ERROR,account_deactivated\n",
        encoding="utf-8",
    )
    loaded, _ = cm.load_account_records_from_file(csv_path)
    assert len(loaded) == 1 and loaded[0]["status"] == "DEACTIVATED", loaded

sms = SmsClient("tok")
responses = iter([{"status": None}, {"status": 1, "code": "654321"}])
with patch.object(sms, "_request", side_effect=lambda *a, **kw: next(responses)):
    res = sms.poll_otp(1, poll_interval=0, timeout=5)
    assert res == {"status": 1, "code": "654321"}, res

import threading
ev_sms = threading.Event()
ev_sms.set()
assert sms.poll_otp(1, poll_interval=1, timeout=5, stop_event=ev_sms) == {"status": 2, "code": None}
ev = threading.Event()
ev.set()
runner = GuiBrowserRunner(None, None, None, None, 1, stop_event=ev)
try:
    runner._check_stopped()
    raise AssertionError("Expected RunStoppedError")
except RunStoppedError:
    pass

gw = GatewayClient("http://127.0.0.1:8317", "123456")
class _FakeResp:
    ok = True
    def __init__(self, data): self._data = data
    def json(self): return self._data

with patch.object(gw.session, "get", return_value=_FakeResp({"status": "error", "error": "code_exchange_failed"})):
    assert gw.check_auth_status_detail("abc") == ("error", "code_exchange_failed")
with patch.object(gw.session, "get", return_value=_FakeResp({"files": [{"provider": "codex", "email": "User@Hotmail.com"}]})):
    assert gw.has_codex_auth_email("user@hotmail.com") is True
    assert gw.has_codex_auth_email("other@hotmail.com") is False

# 5. rotate_android_4g_ip hard-stops when IPv6 is detected
import ip_rotator
_orig_ipv6 = ip_rotator.get_public_ipv6
ip_rotator.get_public_ipv6 = lambda timeout=4: "2402:9d80::1"
try:
    assert ip_rotator.rotate_android_4g_ip(log_cb=lambda _m: None) == (False, None, None)
finally:
    ip_rotator.get_public_ipv6 = _orig_ipv6

print("ALL CHECKS PASSED")
