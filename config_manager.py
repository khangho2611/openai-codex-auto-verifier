"""Persistent app configuration, account parsing, queue and result files."""
from __future__ import annotations
import csv, json, os, re, sys
from datetime import datetime
from pathlib import Path

DEFAULT_IP_MODE = "Thủ công thông minh (Chờ IP mới)"
QUEUE_FIELDS = ("email", "password", "status", "phone", "alias_email", "note", "updated_at")

def get_app_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent

def get_config_path() -> Path: return get_app_dir() / "config.json"
def get_output_dir() -> Path: return get_app_dir() / "output"
def get_queue_csv_path() -> Path: return get_output_dir() / "accounts_queue.csv"
def get_state_json_path() -> Path: return get_output_dir() / "accounts_state.json"
def get_excel_report_path() -> Path: return get_output_dir() / "accounts_report.xlsx"
def get_ngam_json_dir() -> Path: return get_output_dir() / "ngam_json"

def _env_defaults():
    try:
        from dotenv import load_dotenv
        load_dotenv(get_app_dir() / ".env")
    except Exception: pass
    try: alias = max(1, int(os.getenv("ALIAS_START_INDEX", "1")))
    except (TypeError, ValueError): alias = 1
    return {"viotp_api_key": os.getenv("VIOTP_API_TOKEN", "").strip(), "proxy_enabled": True,
            "proxy_url": os.getenv("CPA_BASE_URL", "http://127.0.0.1:8317").strip() or "http://127.0.0.1:8317",
            "proxy_api_key": os.getenv("CPA_MANAGEMENT_KEY", "").strip(), "browser_path": "",
            "ip_mode": DEFAULT_IP_MODE, "rotate_every_n": 1, "gmail_user": os.getenv("GMAIL_USER", "").strip(),
            "gmail_app_password": os.getenv("GMAIL_APP_PASSWORD", "").strip(), "alias_start_index": alias,
            "proxy_auth_dir": "", "raw_aging_hours": 24.0, "json_aging_enabled": False,
            "json_aging_hours": 24.0, "minimize_to_tray": False, "hotspot_wifi_ssid": "",
            "run_mode": "Chạy Full (Tạo + Ver + OAuth)"}

def _normalize(config):
    config = {**_env_defaults(), **(config if isinstance(config, dict) else {})}
    try: config["rotate_every_n"] = max(1, int(config.get("rotate_every_n", 1)))
    except (TypeError, ValueError): config["rotate_every_n"] = 1
    try: config["alias_start_index"] = max(1, int(config.get("alias_start_index", 1)))
    except (TypeError, ValueError): config["alias_start_index"] = 1
    def _as_bool(value, default=True):
        if isinstance(value, bool): return value
        if value is None: return default
        if isinstance(value, (int, float)): return bool(value)
        text = str(value).strip().lower()
        if text in {"1", "true", "yes", "y", "on"}: return True
        if text in {"0", "false", "no", "n", "off", ""}: return False
        return default
    config["proxy_enabled"] = _as_bool(config.get("proxy_enabled", True), True)
    config["proxy_auth_dir"] = str(config.get("proxy_auth_dir", ""))
    for key in ("raw_aging_hours", "json_aging_hours"):
        try: config[key] = max(0.0, float(config.get(key, 24.0)))
        except (TypeError, ValueError): config[key] = 24.0
    config["json_aging_enabled"] = _as_bool(config.get("json_aging_enabled", False), False)
    config["hotspot_wifi_ssid"] = str(config.get("hotspot_wifi_ssid", "")).strip()
    config["minimize_to_tray"] = _as_bool(config.get("minimize_to_tray", False), False)
    config["run_mode"] = str(config.get("run_mode", "Chạy Full (Tạo + Ver + OAuth)"))
    return config

def save_config(data: dict) -> Path:
    path = get_config_path(); path.write_text(json.dumps(_normalize(data), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"); return path

def load_config() -> dict:
    path = get_config_path()
    if not path.exists():
        data = _env_defaults(); save_config(data); return data
    try: return _normalize(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, json.JSONDecodeError): return _env_defaults()

def parse_account_lines(raw_text: str) -> tuple[list[tuple[str, str]], int]:
    accounts, invalid = [], 0
    for raw in (raw_text or "").splitlines():
        line = re.sub(r"^\s*(?:\[\d+\]|\d+[.)])\s*", "", raw.strip())
        if not line: continue
        delimiter = next((d for d in ("|", "\t", ":", ",") if d in line), None)
        if delimiter is None:
            invalid += 1
            continue
        parts = line.split(delimiter)
        email = parts[0].strip() if parts else ""
        password = parts[1].strip() if len(parts) > 1 else ""
        if "@" in email and password: accounts.append((email, password))
        else: invalid += 1
    return accounts, invalid

def normalize_queue_status(raw_status: str, note: str = "") -> str:
    text = f"{raw_status} {note}".strip().lower()
    if "deactivated" in text or "account_deactivated" in text: return "DEACTIVATED"
    if any(word in text for word in ("done", "success", "active", "đã ver", "thành công")): return "DONE"
    if any(word in text for word in ("error", "fail", "lỗi", "khóa")): return "ERROR"
    return "PENDING"


def _record_from_parts(parts):
    parts = [str(value or "").strip() for value in parts]
    email_index = next((i for i, value in enumerate(parts) if "@" in value and re.match(r"^[^\s@]+@[^\s@]+\.[^\s@]+$", value)), None)
    if email_index is None or email_index + 1 >= len(parts) or not parts[email_index + 1]: return None
    email, password = parts[email_index], parts[email_index + 1]
    rest = parts[email_index + 2:]
    status, phone, note = "PENDING", "", ""
    status_words = ("done", "success", "active", "đã ver", "thành công", "error", "fail", "lỗi", "khóa", "deactivated", "pending", "chưa dùng", "đang chạy")
    for value in rest:
        low = value.lower()
        if any(word in low for word in status_words): status = normalize_queue_status(value, note)
        elif re.fullmatch(r"\+?[0-9][0-9 ()-]{7,14}", value): phone = value
        elif value and not note: note = value
    status = normalize_queue_status(status, note)
    return {"email": email, "password": password, "status": status, "phone": phone,
            "alias_email": "", "note": note, "updated_at": ""}


def parse_account_records(raw_text: str) -> tuple[list[dict], int]:
    records, skipped, seen = [], 0, set()
    for raw in (raw_text or "").splitlines():
        line = re.sub(r"^\s*(?:\[\d+\]|\d+[.)])\s*", "", raw.strip())
        if not line: continue
        delimiter = "\t" if "\t" in line else "|" if "|" in line else "," if "," in line else ":" if ":" in line else None
        parts = next(csv.reader([line])) if delimiter == "," else line.split(delimiter) if delimiter else [line]
        row = _record_from_parts(parts)
        if row is None: skipped += 1; continue
        key = row["email"].lower()
        if key in seen: skipped += 1; continue
        seen.add(key); records.append(row)
    return records, skipped


def load_account_records_from_file(file_path: str | Path) -> tuple[list[dict], int]:
    path = Path(file_path)
    if path.suffix.lower() == ".txt":
        try: text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError: text = path.read_text(encoding="utf-8", errors="ignore")
        return parse_account_records(text)
    if path.suffix.lower() == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheet = workbook["DanhSach_Outlook"] if "DanhSach_Outlook" in workbook.sheetnames else workbook.active
            values = list(sheet.iter_rows(values_only=True))
        finally: workbook.close()
    elif path.suffix.lower() == ".csv":
        try: text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError: text = path.read_text(encoding="utf-8", errors="ignore")
        values = list(csv.reader(text.splitlines()))
    else:
        try: text = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError: text = path.read_text(encoding="utf-8", errors="ignore")
        return parse_account_records(text)
    rows = [[str(v or "").strip() for v in row] for row in values]
    if not rows: return [], 0
    headers = [v.lower() for v in rows[0]]
    email_col = next((i for i, v in enumerate(headers) if "email" in v or "e-mail" in v), None)
    pass_col = next((i for i, v in enumerate(headers) if "password" in v or "mật khẩu" in v), None)
    has_header = email_col is not None and pass_col is not None
    if not has_header: email_col, pass_col = None, None
    else: rows = rows[1:]
    records, skipped, seen = [], 0, set()
    for values in rows:
        if email_col is None:
            row = _record_from_parts(values)
        else:
            email = values[email_col] if email_col < len(values) else ""
            password = values[pass_col] if pass_col < len(values) else ""
            if not email or not password: row = None
            else:
                headers_padded = headers + [""] * max(0, len(values) - len(headers))
                extras = [values[i] for i in range(len(values)) if i not in (email_col, pass_col)]
                row = _record_from_parts([email, password, *extras])
                if row:
                    raw_status = ""
                    for i, header in enumerate(headers_padded):
                        value = values[i] if i < len(values) else ""
                        if any(w in header for w in ("status", "trạng thái")): raw_status = value
                        if any(w in header for w in ("phone", "sđt", "điện thoại")): row["phone"] = value
                        if any(w in header for w in ("note", "ghi chú", "lỗi")): row["note"] = value
                    if raw_status or row["note"]:
                        row["status"] = normalize_queue_status(raw_status or row["status"], row["note"])
        if row is None: skipped += 1; continue
        key = row["email"].lower()
        if key in seen: skipped += 1; continue
        seen.add(key); records.append(row)
    return records, skipped


def load_accounts_from_file(file_path: str | Path) -> list[str]:
    records, _ = load_account_records_from_file(file_path)
    return [f"{row['email']}|{row['password']}" for row in records if row["status"] == "PENDING"]

def read_queue_csv() -> list[dict]:
    path = get_queue_csv_path()
    if not path.exists(): return []
    with path.open("r", encoding="utf-8-sig", newline="") as f: return list(csv.DictReader(f))

def write_queue_csv(rows):
    path = get_queue_csv_path(); path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=QUEUE_FIELDS); w.writeheader()
        for row in rows: w.writerow({k: row.get(k, "") for k in QUEUE_FIELDS}); f.flush()

def sync_queue_csv(accounts, replace_pending=True):
    rows = read_queue_csv(); history = [r for r in rows if str(r.get("status", "")).upper() not in ("", "PENDING")]
    existing = {(r.get("email", "").lower(), r.get("password", "")): r for r in rows}
    pending = []; seen = set()
    for email, password in accounts:
        key = (email.lower(), password)
        if key in seen: continue
        seen.add(key)
        old = existing.get(key, {})
        if str(old.get("status", "")).upper() in ("DONE", "ERROR", "DEACTIVATED"): continue
        pending.append({"email": email, "password": password, "status": "PENDING", "updated_at": datetime.now().isoformat(timespec="seconds")})
    write_queue_csv(history + pending); return get_queue_csv_path()

def load_pending_from_queue_csv():
    return [(r.get("email", ""), r.get("password", "")) for r in read_queue_csv() if str(r.get("status", "")).upper() in ("", "PENDING") and r.get("email")]

def update_queue_csv_status(email, password, status, phone="", alias_email="", note=""):
    rows = read_queue_csv(); found = False
    now = datetime.now().isoformat(timespec="seconds")
    for r in rows:
        if r.get("email", "").lower() == email.lower():
            if password: r["password"] = password
            if status == "RUNNING":
                r.update(status=status, note="", updated_at=now)
                if phone: r["phone"] = phone
                if alias_email: r["alias_email"] = alias_email
            else:
                r.update(status=status, phone=phone, alias_email=alias_email, note=note, updated_at=now)
            found = True
    if not found: rows.append({"email": email, "password": password, "status": status, "phone": phone, "alias_email": alias_email, "note": note, "updated_at": now})
    write_queue_csv(rows)

def clear_pending_queue_csv():
    write_queue_csv([r for r in read_queue_csv() if str(r.get("status", "")).upper() not in ("", "PENDING")])

def merge_queue_records(records: list[dict]) -> tuple[int, int]:
    rows = read_queue_csv()
    seen = {str(r.get("email", "")).strip().lower() for r in rows if r.get("email")}
    added = skipped = 0
    now = datetime.now().isoformat(timespec="seconds")
    for rec in records:
        email = str(rec.get("email", "")).strip()
        password = str(rec.get("password", "")).strip()
        if not email or not password or email.lower() in seen:
            skipped += 1
            continue
        seen.add(email.lower())
        note = str(rec.get("note", "")).strip()
        status = normalize_queue_status(str(rec.get("status", "")), note)
        rows.append({
            "email": email,
            "password": password,
            "status": status,
            "phone": str(rec.get("phone", "")).strip(),
            "alias_email": str(rec.get("alias_email", "")).strip(),
            "note": note,
            "updated_at": str(rec.get("updated_at", "")).strip() or now,
        })
        added += 1
    write_queue_csv(rows)
    return added, skipped

def reset_queue_records_to_pending(emails: set[str]) -> int:
    targets = {e.strip().lower() for e in emails if e}
    if not targets: return 0
    rows = read_queue_csv()
    now = datetime.now().isoformat(timespec="seconds")
    count = 0
    for r in rows:
        if str(r.get("email", "")).strip().lower() in targets:
            r["status"] = "PENDING"
            r["note"] = ""
            r["updated_at"] = now
            count += 1
    if count: write_queue_csv(rows)
    return count

def delete_queue_records(emails: set[str]) -> int:
    targets = {e.strip().lower() for e in emails if e}
    if not targets: return 0
    rows = read_queue_csv()
    kept = [r for r in rows if str(r.get("email", "")).strip().lower() not in targets]
    deleted = len(rows) - len(kept)
    if deleted: write_queue_csv(kept)
    return deleted

def delete_done_queue_records() -> int:
    rows = read_queue_csv()
    kept = [r for r in rows if str(r.get("status", "")).strip().upper() != "DONE"]
    deleted = len(rows) - len(kept)
    if deleted: write_queue_csv(kept)
    return deleted

def reset_running_queue_records() -> int:
    rows = read_queue_csv()
    now = datetime.now().isoformat(timespec="seconds")
    count = 0
    for r in rows:
        if str(r.get("status", "")).strip().upper() == "RUNNING":
            r["status"] = "PENDING"
            r["updated_at"] = now
            count += 1
    if count: write_queue_csv(rows)
    return count

def append_result_line(category: str, line: str) -> Path:
    if category not in {"success", "error", "deactivated"}: raise ValueError(category)
    path = get_output_dir() / f"{category}.txt"; path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as f: f.write(line.rstrip("\r\n") + "\n"); f.flush()
    return path
