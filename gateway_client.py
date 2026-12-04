import re
from urllib.parse import parse_qs, urlparse
import requests


class GatewayClient:
    def __init__(self, base_url="http://127.0.0.1:8317", management_key="", session=None):
        self.base_url = re.sub(r"/v1/?$", "", base_url.strip().rstrip("/"))
        self.session = session or requests.Session()
        if management_key:
            self.session.headers["Authorization"] = f"Bearer {management_key}"

    def check_connection(self):
        try:
            r = self.session.get(
                self.base_url + "/v0/management/codex-auth-url",
                params={"is_webui": "true"},
                timeout=10,
            )
            r.raise_for_status()
            return True, "Gateway connection OK"
        except Exception as e:
            return False, str(e)

    def get_oauth_url(self):
        r = self.session.get(
            self.base_url + "/v0/management/codex-auth-url",
            params={"is_webui": "true"},
            timeout=15,
        )
        r.raise_for_status()
        data = r.json()
        url = data.get("url", data.get("authUrl", data.get("data", {}).get("url")))
        if not url:
            raise ValueError(f"Gateway response missing OAuth URL: {data}")
        return url

    def submit_callback(self, callback_url):
        parsed = urlparse(callback_url)
        if parsed.hostname not in ("localhost", "127.0.0.1") or parsed.port != 1455:
            raise ValueError("Callback must target localhost:1455")
        params = parse_qs(parsed.query)
        code = params.get("code", [""])[0]
        state = params.get("state", [""])[0]
        if not code or not state:
            raise ValueError("Callback URL must contain code and state")
        r = self.session.post(
            self.base_url + "/v0/management/oauth-callback",
            json={"code": code, "state": state},
            timeout=20,
        )
        r.raise_for_status()
        return r.json() if r.content else {"ok": True}

    def check_auth_status_detail(self, state: str) -> tuple[str, str]:
        if not state:
            return "", ""
        try:
            r = self.session.get(
                self.base_url + "/v0/management/get-auth-status",
                params={"state": state},
                timeout=5,
            )
            if r.ok:
                data = r.json() or {}
                return str(data.get("status", "")).lower(), str(data.get("error", "") or "")
        except Exception:
            pass
        return "", ""

    def check_auth_status(self, state: str) -> str:
        status, _ = self.check_auth_status_detail(state)
        return status

    def has_codex_auth_email(self, email: str) -> bool:
        target = (email or "").strip().lower()
        if not target:
            return False
        try:
            r = self.session.get(self.base_url + "/v0/management/auth-files", timeout=10)
            if not r.ok:
                return False
            for f in (r.json() or {}).get("files", []):
                if (f.get("provider") or f.get("type")) == "codex" and (f.get("email") or "").strip().lower() == target:
                    return True
        except Exception:
            pass
        return False

    def delete_auth_file(self, name: str) -> bool:
        if not name:
            return False
        try:
            r = self.session.delete(
                self.base_url + "/v0/management/auth-files",
                params={"name": name},
                timeout=10,
            )
            return r.ok
        except Exception:
            return False
