"""One-way sync from EasyCLIProxyAPI auth-files to local state/queue + read-only liveness check."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import requests

from config_manager import load_config, update_queue_csv_status
from state_manager import StateManager


def get_proxy_codex_emails(proxy_url: str, api_key: str) -> set[str]:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    r = requests.get(f"{proxy_url.rstrip('/')}/v0/management/auth-files", headers=headers, timeout=10)
    r.raise_for_status()
    return {
        (f.get("email") or "").strip().casefold()
        for f in r.json().get("files", [])
        if "codex" in (f.get("name") or "").lower() and f.get("email")
    }


def check_live_codex(proxy_auth_dir: Path) -> tuple[list[str], list[tuple[str, int]]]:
    live, dead = [], []
    for p in sorted(proxy_auth_dir.glob("codex-*.json")):
        data = json.loads(p.read_text(encoding="utf-8"))
        email = data.get("email") or p.name
        token = data.get("access_token") or ""
        acct_id = data.get("account_id") or ""
        if not token:
            dead.append((email, 0))
            continue
        headers = {"Authorization": f"Bearer {token}"}
        if acct_id:
            headers["ChatGPT-Account-Id"] = acct_id
        try:
            r = requests.get("https://chatgpt.com/backend-api/wham/usage", headers=headers, timeout=10)
            if r.status_code == 200:
                live.append(email)
            else:
                dead.append((email, r.status_code))
        except requests.RequestException:
            dead.append((email, -1))
    return live, dead


def main() -> int:
    cfg = load_config()
    proxy_url = cfg.get("proxy_url") or "http://127.0.0.1:8317"
    api_key = cfg.get("proxy_api_key") or ""
    auth_dir = Path(cfg.get("proxy_auth_dir") or "")

    active_emails = get_proxy_codex_emails(proxy_url, api_key)
    sm = StateManager()
    changed = 0
    for rec in list(sm._accounts.values()):
        if rec.get("status") == "ActiveProxy" and rec["email"].casefold() not in active_emails:
            sm.upsert_account(email=rec["email"], status="Deactivated", detail="Không còn trong EasyCLIProxyAPI")
            update_queue_csv_status(rec["email"], rec.get("password", ""), "DEACTIVATED", note="Không còn trong EasyCLIProxyAPI")
            changed += 1
    print(f"Synced state: {len(active_emails)} active in proxy, {changed} marked Deactivated.")

    if "--check-live" in sys.argv and auth_dir.is_dir():
        live, dead = check_live_codex(auth_dir)
        print(f"Liveness: {len(live)} LIVE, {len(dead)} DEAD")
        for em, code in dead:
            print(f"  DEAD ({code}): {em}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
