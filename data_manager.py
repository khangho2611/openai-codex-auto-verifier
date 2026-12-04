from datetime import datetime
from pathlib import Path
import re
import openpyxl


DONE_OR_SKIP_STATUSES = {
    "đã ver sđt",
    "da ver sdt",
    "done",
    "lỗi / khóa",
    "loi / khoa",
}


def generate_gmail_alias(gmail_user: str, index: int) -> str:
    local, sep, domain = gmail_user.partition("@")
    if not sep or not local:
        raise ValueError("Expected a valid Gmail address")
    gaps = len(local) - 1
    if index < 1 or index >= (1 << gaps):
        raise ValueError(f"Alias index must be in 1..{(1 << gaps) - 1}")
    chars = []
    for pos, char in enumerate(local[:-1]):
        chars.append(char)
        if index & (1 << pos):
            chars.append(".")
    chars.append(local[-1])
    return "".join(chars) + "@" + domain


class DataManager:
    def __init__(self, file_path):
        self.path = Path(file_path)
        self.ext = self.path.suffix.lower()
        if self.ext == ".xlsx":
            self._init_xlsx()
        elif self.ext == ".csv":
            self._init_csv()
        else:
            raise ValueError("Input file must be .xlsx or .csv")

    def _init_xlsx(self):
        self.wb = openpyxl.load_workbook(self.path)
        self.ws = (
            self.wb["DanhSach_Outlook"]
            if "DanhSach_Outlook" in self.wb.sheetnames
            else self.wb.active
        )

        self.header_row = None
        self.col_map = {}
        aliases = {
            "email": ("email", "e-mail", "username"),
            "password": ("mật khẩu", "mat khau", "password", "pass", "pwd"),
            "status": ("trạng thái", "trang thai", "status"),
            "note": ("ghi chú", "ghi chu", "note", "notes"),
        }

        for r in range(1, min(11, self.ws.max_row + 1)):
            row_vals = {}
            for c in range(1, self.ws.max_column + 1):
                val = self.ws.cell(r, c).value
                if val is not None:
                    row_vals[str(val).strip().lower()] = c
            if any(k in row_vals for k in aliases["email"]):
                self.header_row = r
                for canonical, keys in aliases.items():
                    for k in keys:
                        if k in row_vals:
                            self.col_map[canonical] = row_vals[k]
                            break
                break

        if self.header_row is None or "email" not in self.col_map or "password" not in self.col_map:
            raise ValueError("Không tìm thấy cột 'Email' và 'Mật khẩu' trong file Excel.")

        self._refresh_xlsx_df()

    def _refresh_xlsx_df(self):
        rows = []
        indices = []
        email_col = self.col_map["email"]
        pass_col = self.col_map["password"]
        status_col = self.col_map.get("status")
        note_col = self.col_map.get("note")

        for r in range(self.header_row + 1, self.ws.max_row + 1):
            email_val = self.ws.cell(r, email_col).value
            if not email_val or not str(email_val).strip():
                continue

            pass_val = self.ws.cell(r, pass_col).value
            status_val = self.ws.cell(r, status_col).value if status_col else ""
            note_val = str(self.ws.cell(r, note_col).value or "").strip() if note_col else ""

            phone_match = re.search(r"SĐT:\s*([^|]+)", note_val)
            alias_match = re.search(r"Alias:\s*([^|]+)", note_val)

            indices.append(r)
            rows.append(
                {
                    "email": str(email_val).strip(),
                    "password": str(pass_val or "").strip(),
                    "status": str(status_val or "").strip(),
                    "alias_email": alias_match.group(1).strip() if alias_match else "",
                    "phone": phone_match.group(1).strip() if phone_match else "",
                    "note": note_val,
                    "updated_at": "",
                }
            )

        import pandas as pd

        self.df = pd.DataFrame(
            rows,
            index=indices,
            columns=["email", "password", "status", "alias_email", "phone", "note", "updated_at"],
        )

    def _init_csv(self):
        import pandas as pd

        self.df = pd.read_csv(self.path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
        normalized = {str(c).strip().lower(): c for c in self.df.columns}
        for canonical, candidates in {
            "email": ("email", "e-mail", "username"),
            "password": ("mật khẩu", "mat khau", "password", "pass", "pwd"),
            "status": ("trạng thái", "trang thai", "status"),
        }.items():
            if canonical not in self.df.columns:
                source = next((normalized[k] for k in candidates if k in normalized), None)
                if source is not None:
                    self.df[canonical] = self.df[source]
        for col in ("status", "alias_email", "phone", "updated_at"):
            if col not in self.df.columns:
                self.df[col] = ""

    def get_pending_accounts(self, limit: int):
        if limit < 0:
            raise ValueError("limit must be non-negative")
        status = self.df["status"].fillna("").astype(str).str.strip().str.lower()
        indices = self.df.index[~status.isin(DONE_OR_SKIP_STATUSES)].tolist()[:limit]
        return [(idx, self.df.loc[idx].to_dict()) for idx in indices]

    def update_account(self, row_index, status, alias_email=None, phone=None):
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        if self.ext == ".xlsx":
            status_upper = str(status).strip().upper()
            if status_upper == "DONE":
                excel_status = "Đã ver SĐT"
                err_detail = ""
            elif status_upper.startswith("ERROR"):
                excel_status = "Lỗi / Khóa"
                err_detail = str(status).strip()
            else:
                excel_status = str(status).strip()
                err_detail = ""

            if "status" in self.col_map:
                self.ws.cell(row_index, self.col_map["status"]).value = excel_status

            if "note" in self.col_map:
                parts = []
                if phone:
                    parts.append(f"SĐT: {phone}")
                if alias_email:
                    parts.append(f"Alias: {alias_email}")
                if err_detail:
                    parts.append(err_detail)
                parts.append(now_str)
                self.ws.cell(row_index, self.col_map["note"]).value = " | ".join(parts)

            self.wb.save(self.path)
            self._refresh_xlsx_df()
            return

        if row_index not in self.df.index:
            raise KeyError(row_index)
        self.df.at[row_index, "status"] = "Đã ver SĐT" if str(status).upper() == "DONE" else status
        if alias_email is not None:
            self.df.at[row_index, "alias_email"] = alias_email
        if phone is not None:
            self.df.at[row_index, "phone"] = phone
        self.df.at[row_index, "updated_at"] = now_str
        self.df.to_csv(self.path, index=False)
