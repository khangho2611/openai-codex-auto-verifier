"""Thread-safe persistent account state and aging transitions."""
from __future__ import annotations

import json
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from config_manager import get_excel_report_path, get_ngam_json_dir, get_state_json_path

VALID_STATUSES = ('Pending', 'RawAging', 'ReadyForVer', 'JsonAging', 'ActiveProxy', 'Deactivated', 'Error')
RECORD_FIELDS = ('email', 'password', 'status', 'detail', 'phone', 'ip', 'json_filename', 'created_at', 'updated_at')


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None = None) -> str:
    return (value or _now()).isoformat(timespec='seconds')


def _parse_time(value: str) -> datetime:
    try:
        dt = datetime.fromisoformat(value)
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    except (TypeError, ValueError):
        return _now()


class StateManager:
    def __init__(self, state_path: str | Path | None = None, *, config: dict | None = None,
                 excel_path: str | Path | None = None, ngam_dir: str | Path | None = None):
        self.state_path = Path(state_path) if state_path else get_state_json_path()
        self.excel_path = Path(excel_path) if excel_path else (Path(config['excel_report_path']) if config and config.get('excel_report_path') else get_excel_report_path())
        self.ngam_dir = Path(ngam_dir) if ngam_dir else (Path(config.get('ngam_json_dir')) if config and config.get('ngam_json_dir') else get_ngam_json_dir())
        self.config = config or {}
        self.proxy_auth_dir = Path(str(self.config['proxy_auth_dir'])) if self.config.get('proxy_auth_dir') else None
        self._lock = threading.RLock()
        self._accounts: dict[str, dict[str, Any]] = {}
        self.load()

    @staticmethod
    def _clean(record: dict) -> dict:
        email = str(record.get('email', '')).strip()
        if not email:
            raise ValueError('email is required')
        status = str(record.get('status') or 'Pending')
        if status not in VALID_STATUSES:
            raise ValueError(f'invalid status: {status}')
        return {key: (email if key == 'email' else record.get(key, '')) for key in RECORD_FIELDS} | {
            'status': status,
            'created_at': str(record.get('created_at') or _iso()),
            'updated_at': str(record.get('updated_at') or _iso()),
        }

    def load(self) -> list[dict]:
        with self._lock:
            if not self.state_path.exists():
                self._accounts = {}
                return []
            data = json.loads(self.state_path.read_text(encoding='utf-8'))
            if not isinstance(data, list):
                raise ValueError('state file must contain a JSON list')
            accounts = {}
            for row in data:
                if isinstance(row, dict):
                    clean = self._clean(row)
                    accounts[clean['email'].casefold()] = clean
            self._accounts = accounts
            return list(accounts.values())

    def save(self) -> Path:
        with self._lock:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.state_path.with_name(self.state_path.name + '.tmp')
            temp.write_text(json.dumps(list(self._accounts.values()), ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            temp.replace(self.state_path)
            return self.state_path

    def list_accounts(self, status: str | None = None) -> list[dict]:
        with self._lock:
            rows = [dict(r) for r in self._accounts.values() if status is None or r['status'] == status]
            return sorted(rows, key=lambda r: r['email'].casefold())

    def upsert_account(self, email: str | dict, password: str = '', status: str = 'Pending', **fields) -> dict:
        incoming = dict(email) if isinstance(email, dict) else {'email': email, 'password': password, 'status': status, **fields}
        key = str(incoming.get('email', '')).strip().casefold()
        with self._lock:
            old = self._accounts.get(key, {})
            if not incoming.get('password') and old.get('password'):
                incoming['password'] = old['password']
            row = self._clean({**old, **incoming, 'created_at': old.get('created_at') or incoming.get('created_at') or _iso(), 'updated_at': incoming.get('updated_at') or _iso()})
            self._accounts[key] = row
            self.save()
            self.sync_excel()
            return dict(row)

    def bulk_add_pending(self, accounts) -> list[dict]:
        result = []
        for account in accounts:
            if isinstance(account, dict): result.append(self.upsert_account({**account, 'status': account.get('status', 'Pending')}))
            else:
                email, *rest = account
                result.append(self.upsert_account(email, rest[0] if rest else '', 'Pending'))
        return result

    def get_ready_for_ver(self) -> list[dict]:
        return self.list_accounts('ReadyForVer')

    def force_ready_for_ver(self, email: str, detail: str = 'Forced ready for verification') -> dict:
        return self.upsert_account(email, status='ReadyForVer', detail=detail)

    def update_config(self, config: dict) -> None:
        self.config = dict(config or {})
        auth_dir = str(self.config.get('proxy_auth_dir') or '').strip()
        self.proxy_auth_dir = Path(auth_dir) if auth_dir else None

    def stage_json_for_aging(self, email: str, password: str = '', source_json_path: str | Path | None = None, phone: str = '', ip: str = '', detail: str = 'Đang ngâm JSON', copy_only: bool = False) -> dict:
        source = Path(source_json_path) if source_json_path else None
        if source is None or not source.is_file():
            raise FileNotFoundError(source or 'source_json_path is required')
        self.ngam_dir.mkdir(parents=True, exist_ok=True)
        dest = self.ngam_dir / source.name
        if source.resolve() != dest.resolve():
            shutil.copy2(str(source), str(dest)) if copy_only else shutil.move(str(source), str(dest))
        return self.upsert_account(email, password, status='JsonAging', detail=detail, phone=phone, ip=ip, json_filename=dest.name)

    def import_json_files(self, file_paths) -> list[dict]:
        imported = []
        for item in file_paths:
            source = Path(item)
            email = source.stem
            try:
                data = json.loads(source.read_text(encoding='utf-8-sig'))
                if isinstance(data, dict): email = str(data.get('email') or data.get('account') or email)
                if not email.strip(): raise ValueError('JSON metadata has no account email')
            except (OSError, ValueError): pass
            imported.append(self.stage_json_for_aging(email, source_json_path=source, copy_only=True))
        return imported

    def force_activate_json(self, email: str, proxy_auth_dir: str | Path | None = None) -> tuple[bool, str]:
        with self._lock:
            row = self._accounts.get(email.casefold())
            if not row: return False, f'Không tìm thấy tài khoản: {email}'
            source = Path(str(row.get('json_filename') or ''))
            if not source.is_absolute(): source = self.ngam_dir / source.name
            auth_dir = str(proxy_auth_dir or '').strip()
            dest_dir = Path(auth_dir) if auth_dir else self.proxy_auth_dir
            if dest_dir is None: return False, 'Chưa cấu hình thư mục Auth của Proxy'
            if not source.is_file(): return False, f'Không tìm thấy file JSON: {source}'
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / source.name
            if source.resolve() != dest.resolve(): shutil.move(str(source), str(dest))
            self.upsert_account(row['email'], status='ActiveProxy', json_filename=str(dest), detail='JSON đã nạp vào Proxy')
            return True, str(dest)

    def force_activate_all_json(self, proxy_auth_dir: str | Path | None = None) -> tuple[int, list[str]]:
        count, errors = 0, []
        for row in self.list_accounts('JsonAging'):
            ok, message = self.force_activate_json(row['email'], proxy_auth_dir)
            if ok: count += 1
            else: errors.append(f"{row['email']}: {message}")
        return count, errors

    @staticmethod
    def remaining_aging_text(record: dict, aging_hours: float = 24.0, now: datetime | None = None) -> str:
        if record.get('status') != 'JsonAging': return '—'
        now = now or _now()
        if now.tzinfo is None: now = now.replace(tzinfo=timezone.utc)
        remaining = timedelta(hours=float(aging_hours)) - (now - _parse_time(record.get('updated_at', '')))
        seconds = max(0, int(remaining.total_seconds()))
        return f'{seconds // 3600}g {(seconds % 3600) // 60}p'

    def delete_account(self, email: str) -> bool:
        with self._lock:
            existed = self._accounts.pop(email.casefold(), None) is not None
            if existed:
                self.save(); self.sync_excel()
            return existed

    def process_aging_tick(self, now: datetime | None = None, proxy_auth_dir: str | Path | None = None, json_aging_hours: float | None = None) -> list[dict]:
        now = now or _now()
        if now.tzinfo is None: now = now.replace(tzinfo=timezone.utc)
        changed = []
        hours_json = float(json_aging_hours if json_aging_hours is not None else self.config.get('json_aging_hours', 24))
        with self._lock:
            for row in list(self._accounts.values()):
                if row['status'] == 'RawAging' and now - _parse_time(row['updated_at']) >= timedelta(hours=float(self.config.get('raw_aging_hours', 24))):
                    row.update(status='ReadyForVer', detail='Raw aging completed', updated_at=_iso(now)); changed.append(dict(row))
                elif row['status'] == 'JsonAging' and bool(self.config.get('json_aging_enabled', True)) and now - _parse_time(row['updated_at']) >= timedelta(hours=hours_json):
                    ok, _ = self.force_activate_json(row['email'], proxy_auth_dir)
                    if ok: changed.append(dict(self._accounts[row['email'].casefold()]))
            if changed:
                self.save(); self.sync_excel()
        return changed

    def sync_excel(self, raise_on_error: bool = False) -> Path | None:
        from excel_reporter import write_report
        with self._lock:
            try:
                return write_report(self.list_accounts(), self.excel_path)
            except PermissionError:
                if raise_on_error: raise
                return None


class AgingScheduler:
    def __init__(self, state_manager: StateManager, interval_seconds: float = 60, config_provider=None, on_change_callback=None):
        self.state_manager = state_manager
        self.interval_seconds = interval_seconds
        self.config_provider = config_provider
        self.on_change_callback = on_change_callback
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        if self._thread and self._thread.is_alive(): return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='AgingScheduler', daemon=True)
        self._thread.start()
        return True

    def _run(self):
        while not self._stop.wait(self.interval_seconds):
            try:
                config = self.config_provider() if self.config_provider else self.state_manager.config
                if config: self.state_manager.config = config
                changed = self.state_manager.process_aging_tick(proxy_auth_dir=self.state_manager.config.get('proxy_auth_dir'), json_aging_hours=self.state_manager.config.get('json_aging_hours'))
                if changed and self.on_change_callback: self.on_change_callback(changed)
            except Exception:
                pass

    def stop(self, timeout: float | None = 2):
        self._stop.set()
        if self._thread and self._thread.is_alive(): self._thread.join(timeout)
