import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
import urllib.request
import urllib.parse
import urllib.error
import json
import imaplib
import email
from email.header import decode_header
import re
import os
import threading
import zipfile
import xml.etree.ElementTree as ET

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
EXCEL_FILE = os.path.join(BASE_DIR, "danh_sach_tai_khoan_outlook_67_100.xlsx")
STATUS_FILE = os.path.join(BASE_DIR, "accounts_status.json")
TOKEN_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/token"


def _col_to_index(col_letters):
    idx = 0
    for ch in col_letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def load_accounts_from_xlsx(filepath):
    """Đọc danh sách acc trực tiếp từ file .xlsx không cần cài openpyxl."""
    if not os.path.exists(filepath):
        raise FileNotFoundError(f"Không tìm thấy file: {filepath}")

    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    accounts = []

    with zipfile.ZipFile(filepath, "r") as z:
        shared_strings = []
        if "xl/sharedStrings.xml" in z.namelist():
            root_ss = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root_ss.findall("m:si", ns):
                text = "".join(t.text or "" for t in si.findall(".//m:t", ns))
                shared_strings.append(text)

        sheet_xml = z.read("xl/worksheets/sheet1.xml")
        root_sh = ET.fromstring(sheet_xml)

        for row in root_sh.findall(".//m:sheetData/m:row", ns):
            cells = {}
            for c in row.findall("m:c", ns):
                ref = c.attrib.get("r", "")
                m = re.match(r"([A-Z]+)", ref)
                if not m:
                    continue
                col_idx = _col_to_index(m.group(1))
                cell_type = c.attrib.get("t", "")

                if cell_type == "s":
                    v = c.find("m:v", ns)
                    val = shared_strings[int(v.text)] if v is not None and v.text else ""
                elif cell_type == "inlineStr":
                    val = "".join(t.text or "" for t in c.findall(".//m:is//m:t", ns))
                else:
                    v = c.find("m:v", ns)
                    val = v.text if v is not None and v.text is not None else ""

                cells[col_idx] = val.strip()

            email_val = cells.get(1, "")
            if "@" in email_val and cells.get(3, "") and cells.get(4, ""):
                accounts.append({
                    "stt": cells.get(0, str(len(accounts) + 1)),
                    "email": email_val,
                    "password": cells.get(2, ""),
                    "refresh_token": cells.get(3, ""),
                    "client_id": cells.get(4, ""),
                    "status": cells.get(5, "Chưa dùng") or "Chưa dùng",
                })

    return accounts


def get_access_token(client_id, refresh_token):
    for include_scope in (True, False):
        payload = {
            "client_id": client_id,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        }
        if include_scope:
            payload["scope"] = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(TOKEN_URL, data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode())["access_token"]
        except urllib.error.HTTPError as e:
            if not include_scope:
                err_body = e.read().decode(errors="ignore")
                raise RuntimeError(f"Lỗi lấy token ({e.code}): {err_body}")


def fetch_latest_emails(acc, limit=5):
    access_token = get_access_token(acc["client_id"], acc["refresh_token"])
    mail = imaplib.IMAP4_SSL("outlook.office365.com", 993, timeout=15)
    auth_str = f"user={acc['email']}\x01auth=Bearer {access_token}\x01\x01".encode("utf-8")
    mail.authenticate("XOAUTH2", lambda x: auth_str)

    results = []
    try:
        for folder in ("INBOX", "Junk"):
            status, _ = mail.select(folder, readonly=True)
            if status != "OK":
                continue
            _, msg_ids = mail.search(None, "ALL")
            ids = msg_ids[0].split()
            for mid in reversed(ids[-limit:]):
                _, msg_data = mail.fetch(mid, "(RFC822)")
                msg = email.message_from_bytes(msg_data[0][1])

                subject_parts = []
                for chunk, enc in decode_header(msg["Subject"] or ""):
                    if isinstance(chunk, bytes):
                        subject_parts.append(chunk.decode(enc or "utf-8", errors="ignore"))
                    else:
                        subject_parts.append(str(chunk))
                subject = "".join(subject_parts)
                sender = msg.get("From", "")
                date_str = msg.get("Date", "")

                plain_body, html_body = "", ""
                if msg.is_multipart():
                    for part in msg.walk():
                        ctype = part.get_content_type()
                        payload = part.get_payload(decode=True)
                        if not payload:
                            continue
                        if ctype == "text/plain":
                            plain_body += payload.decode(errors="ignore")
                        elif ctype == "text/html":
                            html_body += payload.decode(errors="ignore")
                else:
                    payload = msg.get_payload(decode=True)
                    if payload:
                        plain_body = payload.decode(errors="ignore")

                clean_text = plain_body if plain_body.strip() else re.sub(r"<[^>]+>", " ", html_body)
                codes = re.findall(r"(?<!\d)\d{6}(?!\d)", subject + " " + clean_text)
                results.append({
                    "folder": folder,
                    "from": sender,
                    "date": date_str,
                    "subject": subject,
                    "codes": list(dict.fromkeys(codes)),
                })
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return results


class OutlookOTPTool:
    def __init__(self, root):
        self.root = root
        self.root.title("Outlook OAuth2 OTP Tool (Auto Excel)")
        self.root.geometry("980x600")
        self.accounts = []
        self.selected_real_idx = None

        self._build_ui()
        self._load_excel()

    def _build_ui(self):
        # Top toolbar
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill="x")

        ttk.Label(top, text="Tra email / STT:", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_tree(auto_select=True))
        search_entry = ttk.Entry(top, textvariable=self.search_var, width=36)
        search_entry.pack(side="left", padx=6)
        search_entry.bind("<Return>", lambda _e: self._start_fetch())
        search_entry.focus_set()

        ttk.Button(top, text="Xóa ô tìm", command=lambda: self.search_var.set("")).pack(side="left", padx=(0, 8))
        ttk.Button(top, text="Tải lại Excel", command=self._load_excel).pack(side="left")

        self.count_label = ttk.Label(top, text="Tổng: 0 acc")
        self.count_label.pack(side="right")

        # Main split
        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        # Left: Account table
        left = ttk.Frame(paned)
        paned.add(left, weight=2)

        cols = ("stt", "email", "status")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("stt", text="STT")
        self.tree.heading("email", text="Email")
        self.tree.heading("status", text="Trạng thái")
        self.tree.column("stt", width=48, anchor="center")
        self.tree.column("email", width=250)
        self.tree.column("status", width=105, anchor="center")

        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        # Right: Details & OTP reader
        right = ttk.Frame(paned, padding=(10, 0, 0, 0))
        paned.add(right, weight=3)

        info = ttk.LabelFrame(right, text="Thông tin tài khoản", padding=10)
        info.pack(fill="x")

        self.email_var = tk.StringVar()
        self.pass_var = tk.StringVar()
        self.status_var = tk.StringVar(value="Chưa dùng")

        ttk.Label(info, text="Email:").grid(row=0, column=0, sticky="w", pady=3)
        ttk.Entry(info, textvariable=self.email_var, state="readonly", width=40).grid(row=0, column=1, sticky="ew", padx=6)
        ttk.Button(info, text="Copy Email", command=lambda: self._copy(self.email_var.get(), "Email")).grid(row=0, column=2)

        ttk.Label(info, text="Mật khẩu:").grid(row=1, column=0, sticky="w", pady=3)
        ttk.Entry(info, textvariable=self.pass_var, state="readonly", width=40).grid(row=1, column=1, sticky="ew", padx=6)
        ttk.Button(info, text="Copy Pass", command=lambda: self._copy(self.pass_var.get(), "Mật khẩu")).grid(row=1, column=2)

        ttk.Label(info, text="Trạng thái:").grid(row=2, column=0, sticky="w", pady=3)
        status_cb = ttk.Combobox(
            info,
            textvariable=self.status_var,
            values=["Chưa dùng", "Đã tạo OpenAI", "Đã ver SĐT", "Lỗi / Khóa"],
            state="readonly",
            width=22,
        )
        status_cb.grid(row=2, column=1, sticky="w", padx=6, pady=3)
        status_cb.bind("<<ComboboxSelected>>", self._on_status_change)
        info.columnconfigure(1, weight=1)

        # OTP action bar
        action = ttk.Frame(right, padding=(0, 10))
        action.pack(fill="x")

        self.fetch_btn = ttk.Button(action, text="Lấy mã OTP mới nhất (Enter)", command=self._start_fetch)
        self.fetch_btn.pack(side="left")

        self.otp_var = tk.StringVar(value="---")
        ttk.Label(action, text="OTP:").pack(side="left", padx=(14, 4))
        ttk.Label(action, textvariable=self.otp_var, font=("Consolas", 14, "bold"), foreground="#0f766e").pack(side="left")
        ttk.Button(action, text="Copy OTP", command=lambda: self._copy(self.otp_var.get(), "OTP")).pack(side="left", padx=8)

        # Log / Mail output
        self.log = scrolledtext.ScrolledText(right, wrap="word", font=("Consolas", 9), height=18)
        self.log.pack(fill="both", expand=True)

        self.footer_var = tk.StringVar(value="Đang tải danh sách từ file Excel...")
        ttk.Label(self.root, textvariable=self.footer_var, relief="sunken", anchor="w", padding=(8, 3)).pack(fill="x")

    def _copy(self, text, label):
        if not text or text == "---":
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.footer_var.set(f"Đã copy {label}: {text}")

    def _load_status_map(self):
        if os.path.exists(STATUS_FILE):
            try:
                with open(STATUS_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                return {}
        return {}

    def _save_status_map(self):
        status_map = {a["email"]: a["status"] for a in self.accounts}
        with open(STATUS_FILE, "w", encoding="utf-8") as f:
            json.dump(status_map, f, ensure_ascii=False, indent=2)

    def _load_excel(self):
        try:
            self.accounts = load_accounts_from_xlsx(EXCEL_FILE)
            saved_status = self._load_status_map()
            for acc in self.accounts:
                if acc["email"] in saved_status:
                    acc["status"] = saved_status[acc["email"]]
            self._refresh_tree(auto_select=True)
            self.footer_var.set(f"Đã tự động nạp {len(self.accounts)} acc từ {os.path.basename(EXCEL_FILE)}.")
        except Exception as e:
            messagebox.showerror("Lỗi đọc Excel", str(e))
            self.footer_var.set(f"Lỗi đọc file Excel: {e}")

    def _refresh_tree(self, auto_select=False):
        self.tree.delete(*self.tree.get_children())
        kw = self.search_var.get().strip().lower()
        shown = []
        for idx, acc in enumerate(self.accounts):
            if kw and kw not in acc["email"].lower() and kw not in str(acc["stt"]).lower():
                continue
            shown.append(idx)
            self.tree.insert("", "end", iid=str(idx), values=(acc["stt"], acc["email"], acc["status"]))
        self.count_label.config(text=f"Hiển thị: {len(shown)} / {len(self.accounts)} acc")

        if auto_select and shown:
            first_iid = str(shown[0])
            self.tree.selection_set(first_iid)
            self.tree.focus(first_iid)
            self._on_select()

    def _on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        self.selected_real_idx = idx
        acc = self.accounts[idx]
        self.email_var.set(acc["email"])
        self.pass_var.set(acc["password"])
        self.status_var.set(acc["status"])
        self.otp_var.set("---")

    def _on_status_change(self, _event=None):
        if self.selected_real_idx is None:
            return
        new_status = self.status_var.get()
        self.accounts[self.selected_real_idx]["status"] = new_status
        self._save_status_map()
        self.tree.set(str(self.selected_real_idx), "status", new_status)
        self.footer_var.set(f"Đã lưu trạng thái -> {new_status}")

    def _start_fetch(self):
        if self.selected_real_idx is None:
            messagebox.showinfo("Chưa chọn acc", "Chọn 1 tài khoản ở danh sách bên trái trước.")
            return
        acc = self.accounts[self.selected_real_idx]
        self.fetch_btn.config(state="disabled")
        self.log.delete("1.0", "end")
        self.log.insert("end", f"Đang kết nối hòm thư {acc['email']}...\n")
        self.footer_var.set("Đang lấy access_token và đọc mail...")

        threading.Thread(target=self._fetch_worker, args=(acc,), daemon=True).start()

    def _fetch_worker(self, acc):
        try:
            mails = fetch_latest_emails(acc, limit=5)
            self.root.after(0, lambda: self._show_mails(mails))
        except Exception as e:
            self.root.after(0, lambda err=str(e): self._show_error(err))

    def _show_mails(self, mails):
        self.fetch_btn.config(state="normal")
        self.log.delete("1.0", "end")
        if not mails:
            self.log.insert("end", "Hòm thư trống (chưa có mail nào trong INBOX / Junk).\n")
            self.footer_var.set("Chưa thấy mail mới, đợi vài giây rồi bấm lại.")
            return

        first_otp = None
        for m in mails:
            if not first_otp and m["codes"]:
                first_otp = m["codes"][0]
            self.log.insert("end", f"[{m['folder']}] {m['subject']}\n")
            self.log.insert("end", f"  From: {m['from']}\n")
            self.log.insert("end", f"  Date: {m['date']}\n")
            self.log.insert("end", f"  Mã 6 số: {', '.join(m['codes']) if m['codes'] else 'Không có'}\n")
            self.log.insert("end", "-" * 58 + "\n")

        if first_otp:
            self.otp_var.set(first_otp)
            self._copy(first_otp, "OTP mới nhất")
        else:
            self.otp_var.set("---")
            self.footer_var.set("Đã tải xong mail nhưng chưa thấy mã 6 số.")

    def _show_error(self, err):
        self.fetch_btn.config(state="normal")
        self.log.insert("end", f"\n[LỖI] {err}\n")
        self.footer_var.set("Đọc mail thất bại — kiểm tra log bên trên.")


if __name__ == "__main__":
    root = tk.Tk()
    OutlookOTPTool(root)
    root.mainloop()