"""Android ADB 4G public-IP rotation helpers."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable

import requests


from config_manager import get_app_dir

ADB_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"


def find_adb_path() -> str | None:
    candidates = [get_app_dir() / "platform-tools" / "adb.exe"]
    found = shutil.which("adb")
    if found:
        candidates.append(Path(found))
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        root = Path(local_app_data)
        candidates.extend((root / "Android" / "Sdk" / "platform-tools" / "adb.exe",
                          root / "Android" / "platform-tools" / "adb.exe"))
    return str(next((p for p in candidates if p.is_file()), candidates[0])) if any(p.is_file() for p in candidates) else None


def install_adb_local(progress_cb: Callable[[str], None] = print) -> tuple[bool, str]:
    target = get_app_dir() / "platform-tools"
    temp_zip = None
    try:
        target.mkdir(parents=True, exist_ok=True)
        fd, temp_zip = tempfile.mkstemp(suffix=".zip", dir=str(target.parent))
        os.close(fd)
        request = urllib.request.Request(ADB_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=30) as response, open(temp_zip, "wb") as output:
            total = int(response.headers.get("Content-Length", 0))
            downloaded = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                output.write(chunk)
                downloaded += len(chunk)
                progress_cb(f"Đang tải ADB: {downloaded / total:.0%}" if total else f"Đã tải {downloaded:,} byte")
        with zipfile.ZipFile(temp_zip) as archive:
            member = next((n for n in archive.namelist() if n == "platform-tools/adb.exe"), None)
            if not member:
                return False, "Gói tải về không chứa platform-tools/adb.exe."
            archive.extractall(target.parent)
        adb = target / "adb.exe"
        if not adb.is_file():
            return False, "Giải nén ADB không thành công."
        p = subprocess.run([str(adb), "version"], capture_output=True, text=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if p.returncode:
            return False, p.stderr.strip() or "Không chạy được adb version."
        return True, p.stdout.strip().splitlines()[0]
    except (OSError, zipfile.BadZipFile, urllib.error.URLError, subprocess.SubprocessError) as e:
        return False, f"Cài ADB thất bại: {e}"
    finally:
        if temp_zip and os.path.exists(temp_zip):
            os.remove(temp_zip)


def _run_adb(args: list[str], timeout: int = 15) -> tuple[bool, str, str, int]:
    adb = find_adb_path()
    if not adb:
        return False, "", "Không tìm thấy adb.exe.", -1
    try:
        p = subprocess.run([adb, *args], capture_output=True, text=True, timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode == 0, p.stdout.strip(), p.stderr.strip(), p.returncode
    except FileNotFoundError:
        return False, "", "ADB chưa được cài hoặc chưa có trong PATH.", -1
    except subprocess.TimeoutExpired:
        return False, "", "Lệnh ADB hết thời gian chờ.", -1


def check_adb_device() -> tuple[str, str]:
    if not find_adb_path():
        return "NO_ADB", "Không tìm thấy adb.exe. Hãy cài ADB hoặc kiểm tra PATH."
    ok, out, err, _ = _run_adb(["devices"])
    if not ok:
        return "NO_ADB", err or "Không chạy được ADB."
    rows = [line.split() for line in out.splitlines()[1:] if line.split()]
    ready = [r[0] for r in rows if len(r) >= 2 and r[1] == "device"]
    unauthorized = [r[0] for r in rows if len(r) >= 2 and r[1] == "unauthorized"]
    offline = [r[0] for r in rows if len(r) >= 2 and r[1] == "offline"]
    if ready:
        return "READY", f"Đã kết nối thiết bị Android: {', '.join(ready)}"
    if unauthorized:
        return "UNAUTHORIZED", f"Thiết bị {', '.join(unauthorized)} đang unauthorized; hãy chấp nhận USB debugging trên điện thoại."
    if offline:
        return "NO_DEVICE", f"Thiết bị {', '.join(offline)} đang offline; hãy rút/cắm lại cáp và bật USB debugging."
    return "NO_DEVICE", "Chưa thấy thiết bị Android ở trạng thái device; kiểm tra cáp, USB debugging và driver."


def get_public_ip(timeout: int = 8) -> str | None:
    for url in ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://v4.ident.me"):
        try:
            value = requests.get(url, timeout=timeout).text.strip()
            if value and len(value) <= 64 and not any(c.isspace() for c in value):
                return value
        except requests.RequestException:
            continue
    return None


def get_public_ipv6(timeout: int = 4) -> str | None:
    try:
        value = requests.get("https://api6.ipify.org", timeout=timeout).text.strip()
        if value and ":" in value and len(value) <= 64 and not any(c.isspace() for c in value):
            return value
    except requests.RequestException:
        pass
    return None


def _netsh(args: list[str], timeout: int = 8) -> tuple[bool, str, str]:
    try:
        p = subprocess.run(["netsh", *args], capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="ignore",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode == 0, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return False, "", str(exc)


def list_windows_wifi_profiles() -> list[str]:
    ok, out, _ = _netsh(["wlan", "show", "profiles"])
    if not ok: return []
    found = []
    for line in out.splitlines():
        if "Profile" not in line or ":" not in line: continue
        value = line.split(":", 1)[1].strip()
        if value and value.lower() != "<none>" and value not in found: found.append(value)
    return found


def get_current_wifi_ssid() -> str | None:
    ok, out, _ = _netsh(["wlan", "show", "interfaces"])
    if not ok: return None
    for line in out.splitlines():
        match = re.match(r"^\s*SSID\s*:\s*(.+)$", line, re.IGNORECASE)
        if match and match.group(1).strip(): return match.group(1).strip()
    return None


def connect_windows_wifi(ssid: str, log_cb: Callable[[str], None] = print, stop_event=None, max_wait: float = 25.0) -> bool:
    target = (ssid or "").strip()
    if not target: return True
    end = time.monotonic() + max_wait
    while time.monotonic() < end:
        if stop_event is not None and stop_event.is_set(): return False
        if get_current_wifi_ssid() == target:
            log_cb(f"[WIFI] Đã kết nối đúng Wi-Fi: {target}"); return True
        ok, out, err = _netsh(["wlan", "connect", f"name={target}", f"ssid={target}"])
        combined = f"{out} {err}".lower()
        if any(x in combined for x in ("no profile", "is not found")):
            log_cb(f"[WIFI] Chưa có profile Wi-Fi '{target}' trên Windows — hãy kết nối Wi-Fi này 1 lần trước để Windows lưu mật khẩu.")
            return False
        if _sleep_interruptible(0.8, stop_event): return False
    cur = get_current_wifi_ssid()
    if cur == target:
        log_cb(f"[WIFI] Đã kết nối đúng Wi-Fi: {target}"); return True
    log_cb(f"[WIFI] Không kết nối được Wi-Fi '{target}' sau {int(max_wait)}s (hiện tại: {cur or 'chưa kết nối'}).")
    return False


def _is_android_hotspot_active() -> bool:
    ok, out, _, _ = _run_adb(["shell", "dumpsys", "tethering"], timeout=6)
    if not ok:
        return False
    return bool(re.search(r"(?:wlan|softap|ap_br_)\S*\s*-\s*TetheredState", out, re.IGNORECASE))


def _keep_hotspot_on_during_airplane(log_cb: Callable[[str], None] = print) -> bool:
    ok, out, err, _ = _run_adb(["shell", "settings", "get", "global", "airplane_mode_radios"], timeout=6)
    if not ok:
        log_cb(f"[ĐỔI IP 4G] Không đọc được airplane_mode_radios: {err}")
        return False
    radios = [x.strip() for x in out.split(",") if x.strip()]
    if "wifi" not in radios:
        return True
    new_value = ",".join(x for x in radios if x != "wifi")
    ok, _, err, _ = _run_adb(["shell", "settings", "put", "global", "airplane_mode_radios", new_value], timeout=6)
    if not ok:
        log_cb(f"[ĐỔI IP 4G] Không giữ được Wi-Fi khi bật máy bay: {err}")
        return False
    ok, verify, _, _ = _run_adb(["shell", "settings", "get", "global", "airplane_mode_radios"], timeout=6)
    if ok and "wifi" not in [x.strip() for x in verify.split(",")]:
        log_cb("[ĐỔI IP 4G] Đã cấu hình giữ Wi-Fi/Hotspot khi bật máy bay.")
        return True
    log_cb("[ĐỔI IP 4G] Android không xác nhận được cấu hình giữ Wi-Fi.")
    return False


def _enable_android_hotspot(log_cb: Callable[[str], None] = print) -> bool:
    for args in (["shell", "cmd", "connectivity", "start-tethering", "wifi"], ["shell", "cmd", "tethering", "start-tethering", "wifi"]):
        ok, out, err, _ = _run_adb(args)
        combined = f"{out} {err}".lower()
        if ok and not any(x in combined for x in ("unknown command", "securityexception", "permission denial", "exception", "inaccessible", "failed")):
            log_cb("[ĐỔI IP 4G] Đã bật lại điểm phát sóng Wi-Fi qua ADB."); return True
    log_cb("[ĐỔI IP 4G] Không tự bật được điểm phát sóng qua ADB (máy có thể chặn quyền không root) — hãy kiểm tra Hotspot trên ĐT hoặc dùng USB Tethering.")
    return False


def _sleep_interruptible(seconds: float, stop_event=None) -> bool:
    return bool(stop_event.wait(seconds)) if stop_event is not None else (time.sleep(seconds) or False)


def _beep_alert() -> None:
    try:
        import winsound
        winsound.Beep(1000, 300)
    except Exception:
        try:
            import winsound
            winsound.MessageBeep()
        except Exception:
            pass


def _wait_interruptible(seconds: float, stop_event=None, skip_event=None) -> str | None:
    end = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < end:
        if stop_event is not None and stop_event.is_set():
            return "stop"
        if skip_event is not None and skip_event.is_set():
            return "skip"
        time.sleep(min(0.2, max(0.0, end - time.monotonic())))
    return None


def wait_for_manual_ip_change(
    used_ips: set[str],
    log_cb: Callable[[str], None] = print,
    status_cb: Callable[[str, str], None] | None = None,
    stop_event=None,
    skip_event=None,
    poll_interval: float = 3.0,
) -> tuple[bool, str | None]:
    current_ip = get_public_ip(timeout=6)
    if current_ip:
        used_ips.add(current_ip)
    log_cb(f"[ĐỔI IP] IP hiện tại: {current_ip or 'Không xác định'}; hãy đổi IP trên điện thoại.")
    _beep_alert()

    while True:
        if stop_event is not None and stop_event.is_set():
            return False, None
        if skip_event is not None and skip_event.is_set():
            log_cb("[ĐỔI IP] Người dùng chọn bỏ qua, chạy tiếp với IP hiện tại")
            return True, current_ip

        new_ip = get_public_ip(timeout=6)
        if stop_event is not None and stop_event.is_set():
            return False, None
        if skip_event is not None and skip_event.is_set():
            log_cb("[ĐỔI IP] Người dùng chọn bỏ qua, chạy tiếp với IP hiện tại")
            return True, new_ip or current_ip
        if new_ip is None:
            if status_cb:
                status_cb("Đang mất mạng (đang đổi IP)... chờ kết nối lại", "#b45309")
        elif new_ip in used_ips:
            current_ip = new_ip
            if status_cb:
                status_cb(f"IP {new_ip} đã dùng trong phiên này — hãy đổi sang IP khác!", "#dc2626")
        else:
            used_ips.add(new_ip)
            log_cb(f"[ĐỔI IP] Phát hiện IP mới sạch: {new_ip} -> Tự động chạy tiếp!")
            if status_cb:
                status_cb(f"Đã có IP mới sạch: {new_ip}", "#16a34a")
            return True, new_ip
        outcome = _wait_interruptible(poll_interval, stop_event, skip_event)
        if outcome == "stop":
            return False, None
        if outcome == "skip":
            log_cb("[ĐỔI IP] Người dùng chọn bỏ qua, chạy tiếp với IP hiện tại")
            return True, current_ip


def _poll_public_ip(max_wait: float, stop_event=None, old_ip: str | None = None) -> str | None:
    endpoints = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://v4.ident.me")
    end = time.monotonic() + max_wait
    index = 0
    while time.monotonic() < end:
        if stop_event is not None and stop_event.is_set():
            return None
        try:
            value = requests.get(endpoints[index % len(endpoints)], timeout=2.5).text.strip()
            if value and len(value) <= 64 and not any(c.isspace() for c in value) and (old_ip is None or value != old_ip):
                return value
        except requests.RequestException:
            pass
        index += 1
        if _sleep_interruptible(min(0.5, max(0, end - time.monotonic())), stop_event):
            return None
    return None


def rotate_android_4g_ip(log_cb: Callable[[str], None] = print, stop_event=None, wifi_ssid: str = "") -> tuple[bool, str | None, str | None]:
    target_ssid = (wifi_ssid or "").strip()
    ipv6 = get_public_ipv6()
    if ipv6:
        log_cb(f"[ERROR] Phát hiện IPv6 công khai ({ipv6}) đang bật — dừng chạy để tránh lộ IP / lỗi code_exchange_failed. Hãy tắt IPv6 trên card mạng rồi chạy lại.")
        return False, None, None
    status, message = check_adb_device()
    if status != "READY":
        log_cb(f"[ĐỔI IP 4G] {message}")
        return False, None, None
    if target_ssid and not _is_android_hotspot_active():
        _enable_android_hotspot(log_cb)
        _sleep_interruptible(1.5, stop_event)
        if not _is_android_hotspot_active():
            log_cb("[ĐỔI IP 4G] Điểm phát sóng đang tắt và không tự bật được qua ADB — hãy bật Hotspot trên ĐT trước.")
            return False, None, None
    if target_ssid and get_current_wifi_ssid() != target_ssid and not connect_windows_wifi(target_ssid, log_cb=log_cb, stop_event=stop_event, max_wait=8.0):
        return False, None, None
    old_ip = get_public_ip(timeout=3)
    log_cb(f"[ĐỔI IP 4G] IP hiện tại: {old_ip or 'N/A'}")
    _keep_hotspot_on_during_airplane(log_cb)
    airplane_ok = False
    try:
        ok, _, err, _ = _run_adb(["shell", "cmd", "connectivity", "airplane-mode", "enable"])
        if ok:
            airplane_ok = True
            if _sleep_interruptible(2.0, stop_event): return False, old_ip, None
        else:
            log_cb(f"[ĐỔI IP 4G] Máy không hỗ trợ airplane-mode qua ADB ({err}); chuyển sang tắt/bật 4G (svc data)...")
    finally:
        if airplane_ok:
            ok, _, err, _ = _run_adb(["shell", "cmd", "connectivity", "airplane-mode", "disable"])
            if not ok: log_cb(f"[ĐỔI IP 4G] Không tắt airplane mode: {err}")
    if airplane_ok:
        if target_ssid:
            _sleep_interruptible(0.8, stop_event)
            if not _is_android_hotspot_active():
                _enable_android_hotspot(log_cb)
                _sleep_interruptible(1.5, stop_event)
            if not _is_android_hotspot_active():
                log_cb("[ĐỔI IP 4G] Hotspot bị tắt sau airplane mode; dừng để tránh chuyển sang Wi-Fi khác.")
                return False, old_ip, None
            if get_current_wifi_ssid() != target_ssid and not connect_windows_wifi(target_ssid, log_cb=log_cb, stop_event=stop_event, max_wait=8.0):
                return False, old_ip, None
        new_ip = _poll_public_ip(15, stop_event, old_ip)
        if new_ip and (not target_ssid or get_current_wifi_ssid() == target_ssid):
            log_cb(f"[ĐỔI IP 4G] {old_ip or 'N/A'} -> {new_ip}")
            return True, old_ip, new_ip
    if target_ssid and not _is_android_hotspot_active():
        log_cb("[ĐỔI IP 4G] Hotspot đã tắt; không fallback để tránh Windows nhảy sang Wi-Fi khác.")
        return False, old_ip, None
    ok, _, err, _ = _run_adb(["shell", "svc", "data", "disable"])
    if ok and not _sleep_interruptible(2.0, stop_event): ok, _, err, _ = _run_adb(["shell", "svc", "data", "enable"])
    if not ok: return False, old_ip, None
    if target_ssid and (not _is_android_hotspot_active() or not connect_windows_wifi(target_ssid, log_cb=log_cb, stop_event=stop_event, max_wait=8.0)): return False, old_ip, None
    new_ip = _poll_public_ip(12, stop_event, old_ip)
    if new_ip and (not target_ssid or get_current_wifi_ssid() == target_ssid):
        log_cb(f"[ĐỔI IP 4G] {old_ip or 'N/A'} -> {new_ip}")
        return True, old_ip, new_ip
    return False, old_ip, new_ip
