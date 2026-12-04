from __future__ import annotations

import ctypes
import os
import queue
import re
import sys
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

import requests
from browser_runner import BrowserLaunchError, BrowserRunner, RunStoppedError, beep
from config import AppConfig
from config_manager import (
    append_result_line,
    delete_done_queue_records,
    delete_queue_records,
    get_app_dir,
    get_output_dir,
    load_account_records_from_file,
    load_config,
    load_pending_from_queue_csv,
    merge_queue_records,
    parse_account_records,
    read_queue_csv,
    reset_queue_records_to_pending,
    reset_running_queue_records,
    save_config,
    update_queue_csv_status,
)
from data_manager import generate_gmail_alias
from gateway_client import GatewayClient
from imap_reader import ImapOtpReader
from ip_rotator import (
    check_adb_device,
    connect_windows_wifi,
    get_public_ip,
    get_public_ipv6,
    install_adb_local,
    list_windows_wifi_profiles,
    rotate_android_4g_ip,
    wait_for_manual_ip_change,
)
from sms_client import InsufficientBalanceError, SmsClient
from state_manager import StateManager

IP_MODE_MANUAL = "Thủ công thông minh (Chờ IP mới)"
IP_MODE_ADB = "Tự xoay 4G (ADB)"
IP_MODE_NONE = "Không đổi IP"
IP_MODES = (IP_MODE_MANUAL, IP_MODE_ADB, IP_MODE_NONE)
MAX_USED_IPS = 15
ALIAS_STATE_FILE = get_app_dir() / "alias_state.txt"
USED_IPS_FILE = get_output_dir() / "used_ips.txt"
STATUS_LABELS = {
    "PENDING": "Chờ chạy",
    "RUNNING": "Đang chạy",
    "DONE": "Thành công",
    "ERROR": "Lỗi",
    "DEACTIVATED": "Deactivated",
}
FILTER_OPTIONS = [
    ("ALL", "Tất cả"),
    ("PENDING", "Chờ chạy"),
    ("DONE", "Thành công"),
    ("ERROR", "Lỗi"),
    ("DEACTIVATED", "Deactivated"),
]

THEME = {
    "bg": "#0b1220",
    "header": "#0f172a",
    "card": "#121d33",
    "card_alt": "#16243d",
    "callout": "#0c1424",
    "border": "#243554",
    "input_bg": "#1a2942",
    "input_border": "#32496e",
    "log_bg": "#070b14",
    "text": "#f1f5f9",
    "text_muted": "#94a3b8",
    "text_dim": "#64748b",
    "cyan": "#38bdf8",
    "blue": "#2563eb",
    "blue_hover": "#1d4ed8",
    "indigo": "#4f46e5",
    "indigo_hover": "#4338ca",
    "purple": "#7c3aed",
    "purple_hover": "#6d28d9",
    "teal": "#0284c7",
    "teal_hover": "#0369a1",
    "green": "#16a34a",
    "green_hover": "#15803d",
    "green_soft": "#4ade80",
    "amber": "#d97706",
    "amber_hover": "#b45309",
    "amber_soft": "#fbbf24",
    "red": "#dc2626",
    "red_hover": "#b91c1c",
    "red_soft": "#f87171",
    "slate": "#334155",
    "slate_hover": "#475569",
    "btn_dark": "#1e293b",
    "btn_dark_hover": "#283548",
}


class QueueWriter:
    def __init__(self, log_queue):
        self.log_queue = log_queue

    def write(self, text):
        if text:
            self.log_queue.put(text)

    def flush(self):
        pass


class GuiBrowserRunner(BrowserRunner):
    """GUI-only overrides for optional browser executable and proxy synchronization."""

    def __init__(self, *args, pause_callback=None, stop_event=None, browser_path="", proxy_enabled=True, **kwargs):
        super().__init__(*args, **kwargs)
        self._pause_callback = pause_callback
        self._stop_event = stop_event
        self._browser_path = browser_path.strip()
        self._proxy_enabled = proxy_enabled

    def _check_stopped(self):
        if self._stop_event is not None and self._stop_event.is_set():
            raise RunStoppedError("Đã dừng theo yêu cầu người dùng.")

    def pause_for_manual(self, message: str):
        self._check_stopped()
        if self._pause_callback:
            self._pause_callback(message)
        else:
            super().pause_for_manual(message)
        self._check_stopped()

    def _launch_persistent(self, p, user_data_dir: str):
        if self._browser_path:
            try:
                return p.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir,
                    headless=False,
                    no_viewport=True,
                    args=["--start-maximized"],
                    executable_path=self._browser_path,
                )
            except Exception as exc:
                print(f"[CẢNH BÁO] Không mở được trình duyệt đã chọn ({exc}); thử trình duyệt mặc định.")
        return super()._launch_persistent(p, user_data_dir)

    def _oauth_sync_after_login(self, context, email: str, phone_local: str | None) -> str:
        if not self._proxy_enabled:
            print("[Proxy] Đã tắt đồng bộ EasyCLIProxyAPI; bỏ qua bước OAuth.")
            return phone_local or "Không cần SĐT"
        return super()._oauth_sync_after_login(context, email, phone_local)


def compute_run_cost_summary(
    loaded_count: int, run_limit_raw, unit_price: float | None, balance: float | None
) -> tuple[int, str, str]:
    try:
        raw = "" if run_limit_raw is None else str(run_limit_raw).strip()
        limit = int(raw) if raw else 0
        if limit < 0:
            raise ValueError
    except (TypeError, ValueError):
        return 0, "Số acc chạy phải là số nguyên >= 0", THEME["red_soft"]
    effective = min(loaded_count, limit) if limit else loaded_count
    if unit_price is None:
        return effective, f"Sẽ chạy: {effective} acc | Chưa có giá ViOTP", THEME["text_muted"]
    total_cost = effective * unit_price
    if balance is None:
        return effective, f"Chi phí dự kiến: {total_cost:,.0f}đ ({effective}×{unit_price:,.0f}đ)", THEME["cyan"]
    max_affordable = int(balance // unit_price) if unit_price > 0 else effective
    if effective == 0:
        return 0, f"Chi phí dự kiến: 0đ | Số dư: {balance:,.0f}đ (đủ tối đa {max_affordable} acc)", THEME["text_muted"]
    if balance >= total_cost:
        return (
            effective,
            f"Chi phí dự kiến: {total_cost:,.0f}đ ({effective}×{unit_price:,.0f}đ) | Số dư: {balance:,.0f}đ (đủ, tối đa {max_affordable} acc)",
            THEME["green_soft"],
        )
    short = total_cost - balance
    return (
        effective,
        f"Chi phí dự kiến: {total_cost:,.0f}đ ({effective}×{unit_price:,.0f}đ) | Số dư: {balance:,.0f}đ (thiếu {short:,.0f}đ, tối đa {max_affordable} acc)",
        THEME["red_soft"],
    )


class AutoToolGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self._quitting = False
        self._current_ip = ""
        self._loaded_acc_count = 0
        self._viotp_unit_price = None
        self._viotp_balance = None
        self._active_page = "run"
        self._imap_ok: bool | None = None
        self._viotp_ok: bool | None = None
        self._proxy_ok: bool | None = None
        self._ipv6_detected: str | None = None
        self._ipv6_checked: bool = False
        self._adb_status: str = ""

        self.root.title("OPENAI / CODEX AUTO VERIFIER — Quản lý Tài khoản & Đồng bộ Proxy")
        self._apply_window_icon()
        self.root.configure(bg=THEME["bg"])
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win_w = min(1260, max(980, sw - 80))
        win_h = min(820, max(680, sh - 90))
        self.root.geometry(f"{win_w}x{win_h}")
        self.root.minsize(960, 660)

        self.user_cfg = load_config()
        self.state_manager = StateManager(config=self.user_cfg)
        self.base_cfg = AppConfig()
        self.log_queue = queue.Queue()
        self._ui_queue = queue.Queue()
        self.pause_event = threading.Event()
        self.stop_event = threading.Event()
        self.skip_ip_event = threading.Event()
        self.is_running = False
        self.stop_requested = False

        self._init_styles()
        self._build_ui()
        self._poll_logs()
        self.root.after(250, self.run_refresh_ip_async)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        reset_running_queue_records()
        self._refresh_accounts_table()
        self._update_setup_overview()
        if self._queue_rows_by_email:
            self._log(
                f"[ACC] Đã nạp {len(self._queue_rows_by_email)} tài khoản từ output/accounts_queue.csv ({self._loaded_acc_count} chờ chạy)"
            )
        if self.var_viotp_key.get().strip():
            self.root.after(450, self.refresh_viotp_cost_async)
        if self.var_ip_mode.get() == IP_MODE_ADB:
            self.root.after(350, self.run_adb_ip_check_async)

    def _apply_window_icon(self):
        candidates = [get_app_dir() / "assets" / "app_icon.ico"]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.insert(0, Path(meipass) / "assets" / "app_icon.ico")
        for ico in candidates:
            if ico.is_file():
                try:
                    self.root.iconbitmap(default=str(ico))
                    break
                except Exception:
                    pass

    def _init_styles(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        style.configure("TFrame", background=THEME["bg"])
        style.configure("Card.TFrame", background=THEME["card"])
        style.configure("TLabel", background=THEME["card"], foreground=THEME["text"], font=("Segoe UI", 9))

        style.configure(
            "Dark.Treeview",
            background="#0e1729",
            foreground=THEME["text"],
            fieldbackground="#0e1729",
            bordercolor=THEME["border"],
            borderwidth=0,
            rowheight=26,
            font=("Segoe UI", 9),
        )
        style.map(
            "Dark.Treeview",
            background=[("selected", "#1d4ed8")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Dark.Treeview.Heading",
            background="#162238",
            foreground=THEME["cyan"],
            bordercolor=THEME["border"],
            relief="flat",
            padding=(6, 5),
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Dark.Treeview.Heading", background=[("active", "#1e2e4a")])

        style.configure(
            "Dark.TCombobox",
            fieldbackground=THEME["input_bg"],
            background=THEME["slate"],
            foreground=THEME["text"],
            arrowcolor=THEME["cyan"],
            bordercolor=THEME["input_border"],
            lightcolor=THEME["input_border"],
            darkcolor=THEME["input_border"],
            padding=4,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", THEME["input_bg"]), ("disabled", "#111827")],
            foreground=[("readonly", THEME["text"]), ("disabled", THEME["text_dim"])],
            selectbackground=[("readonly", THEME["input_bg"])],
            selectforeground=[("readonly", THEME["text"])],
        )

        style.configure(
            "Dark.Vertical.TScrollbar",
            background="#1e293b",
            troughcolor="#0b1220",
            bordercolor="#0b1220",
            arrowcolor=THEME["text_muted"],
        )
        style.configure(
            "Dark.Horizontal.TScrollbar",
            background="#1e293b",
            troughcolor="#0b1220",
            bordercolor="#0b1220",
            arrowcolor=THEME["text_muted"],
        )

        self.root.option_add("*TCombobox*Listbox.background", THEME["card_alt"])
        self.root.option_add("*TCombobox*Listbox.foreground", THEME["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", THEME["blue"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.root.option_add("*TCombobox*Listbox.font", ("Segoe UI", 9))

    def _make_btn(
        self,
        parent,
        text: str,
        command,
        bg: str,
        hover_bg: str | None = None,
        fg: str = "#ffffff",
        padx: int = 11,
        pady: int = 6,
        font_size: int = 9,
        bold: bool = True,
        state: str = tk.NORMAL,
        border_color: str | None = None,
    ) -> tk.Button:
        hover = hover_bg or bg
        weight = "bold" if bold else "normal"
        btn = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground="#64748b",
            relief=tk.FLAT,
            bd=0,
            padx=padx,
            pady=pady,
            cursor="hand2",
            font=("Segoe UI", font_size, weight),
            state=state,
            highlightthickness=1 if border_color else 0,
            highlightbackground=border_color or bg,
        )

        def on_enter(_e):
            if str(btn["state"]) != tk.DISABLED:
                btn.configure(bg=hover)

        def on_leave(_e):
            if str(btn["state"]) != tk.DISABLED:
                btn.configure(bg=bg)

        btn.bind("<Enter>", on_enter)
        btn.bind("<Leave>", on_leave)
        return btn

    def _make_card(
        self,
        parent,
        title: str | None = None,
        subtitle: str | None = None,
        title_color: str = THEME["cyan"],
        bg: str | None = None,
        pad_x: int = 12,
        pad_y: int = 10,
    ) -> tuple[tk.Frame, tk.Frame, tk.Frame | None]:
        card_bg = bg or THEME["card"]
        outer = tk.Frame(
            parent,
            bg=card_bg,
            highlightthickness=1,
            highlightbackground=THEME["border"],
            highlightcolor=THEME["border"],
        )
        header_row = None
        if title:
            header_row = tk.Frame(outer, bg=card_bg)
            header_row.pack(fill=tk.X, padx=pad_x, pady=(pad_y, 6))
            tk.Label(
                header_row,
                text=title,
                bg=card_bg,
                fg=title_color,
                font=("Segoe UI", 10, "bold"),
            ).pack(side=tk.LEFT)
            if subtitle:
                tk.Label(
                    header_row,
                    text=subtitle,
                    bg=card_bg,
                    fg=THEME["text_muted"],
                    font=("Segoe UI", 8),
                ).pack(side=tk.LEFT, padx=(8, 0))
            tk.Frame(outer, bg=THEME["border"], height=1).pack(fill=tk.X, padx=pad_x, pady=(0, 8))

        body = tk.Frame(outer, bg=card_bg)
        body.pack(fill=tk.BOTH, expand=True, padx=pad_x, pady=(0 if title else pad_y, pad_y))
        return outer, body, header_row

    def _make_entry(self, parent, textvariable, show: str = "", width: int | None = None) -> tk.Entry:
        kwargs = {
            "textvariable": textvariable,
            "bg": THEME["input_bg"],
            "fg": THEME["text"],
            "insertbackground": THEME["cyan"],
            "selectbackground": THEME["blue"],
            "selectforeground": "#ffffff",
            "relief": tk.FLAT,
            "bd": 4,
            "font": ("Segoe UI", 9),
            "highlightthickness": 1,
            "highlightbackground": THEME["input_border"],
            "highlightcolor": THEME["cyan"],
        }
        if show:
            kwargs["show"] = show
        if width is not None:
            kwargs["width"] = width
        return tk.Entry(parent, **kwargs)

    def _make_spinbox(self, parent, from_: int, to: int, textvariable, width: int = 6) -> tk.Spinbox:
        return tk.Spinbox(
            parent,
            from_=from_,
            to=to,
            textvariable=textvariable,
            width=width,
            bg=THEME["input_bg"],
            fg=THEME["text"],
            buttonbackground=THEME["slate"],
            insertbackground=THEME["cyan"],
            disabledbackground="#111827",
            disabledforeground=THEME["text_dim"],
            relief=tk.FLAT,
            bd=3,
            font=("Segoe UI", 9, "bold"),
            highlightthickness=1,
            highlightbackground=THEME["input_border"],
            highlightcolor=THEME["cyan"],
        )

    def _runtime_config(self):
        from dataclasses import replace

        try:
            alias_idx = max(1, int(self.var_alias_index.get()))
        except (TypeError, ValueError, tk.TclError):
            alias_idx = 1
        return replace(
            self.base_cfg,
            viotp_api_token=self.var_viotp_key.get().strip(),
            gmail_user=self.var_gmail_user.get().strip(),
            gmail_app_password=self.var_gmail_app_password.get().strip(),
            alias_start_index=alias_idx,
            cpa_base_url=self.var_proxy_url.get().strip() or "http://127.0.0.1:8317",
            cpa_management_key=self.var_proxy_key.get().strip(),
        )

    def _build_ui(self):
        # Top Header Bar (matching reference style)
        header = tk.Frame(self.root, bg=THEME["header"], height=64)
        header.pack(fill=tk.X)
        header.pack_propagate(False)

        left_head = tk.Frame(header, bg=THEME["header"])
        left_head.pack(side=tk.LEFT, padx=16, pady=10)
        title_line = tk.Frame(left_head, bg=THEME["header"])
        title_line.pack(anchor=tk.W)
        tk.Label(
            title_line,
            text="⚡ OPENAI / CODEX — AUTO VERIFIER TOOL",
            bg=THEME["header"],
            fg=THEME["cyan"],
            font=("Segoe UI", 13, "bold"),
        ).pack(side=tk.LEFT)
        self.lbl_header_sub = tk.Label(
            left_head,
            text="Quản lý hàng đợi • Nhận OTP Email/ViOTP • Đồng bộ EasyCLIProxyAPI",
            bg=THEME["header"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 8),
        )
        self.lbl_header_sub.pack(anchor=tk.W, pady=(1, 0))

        right_head = tk.Frame(header, bg=THEME["header"])
        right_head.pack(side=tk.RIGHT, padx=16, pady=12)

        self.btn_nav_run = self._make_btn(
            right_head,
            "🖥 Bảng điều khiển",
            lambda: self._switch_page("run"),
            bg=THEME["blue"],
            hover_bg=THEME["blue_hover"],
            padx=14,
            pady=7,
        )
        self.btn_nav_run.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_nav_settings = self._make_btn(
            right_head,
            "⚙ Cài đặt & Hướng dẫn Setup",
            lambda: self._switch_page("settings"),
            bg=THEME["green"],
            hover_bg=THEME["green_hover"],
            padx=14,
            pady=7,
        )
        self.btn_nav_settings.pack(side=tk.LEFT, padx=(0, 8))

        self.btn_open_output = self._make_btn(
            right_head,
            "📂 Mở Output",
            self._open_output_dir,
            bg=THEME["btn_dark"],
            hover_bg=THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=12,
            pady=7,
            bold=False,
        )
        self.btn_open_output.pack(side=tk.LEFT, padx=(0, 6))

        self.btn_export_excel = self._make_btn(
            right_head,
            "📊 Xuất Excel",
            self._export_excel,
            bg=THEME["btn_dark"],
            hover_bg=THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=12,
            pady=7,
            bold=False,
        )
        self.btn_export_excel.pack(side=tk.LEFT)

        tk.Frame(self.root, bg=THEME["border"], height=1).pack(fill=tk.X)

        # Page container
        self.page_host = tk.Frame(self.root, bg=THEME["bg"])
        self.page_host.pack(fill=tk.BOTH, expand=True, padx=12, pady=10)

        self.tab_run = tk.Frame(self.page_host, bg=THEME["bg"])
        self.settings_outer = tk.Frame(self.page_host, bg=THEME["bg"])

        # Scrollable Settings Canvas
        self.settings_canvas = tk.Canvas(
            self.settings_outer, bg=THEME["bg"], highlightthickness=0, bd=0
        )
        settings_scroll = ttk.Scrollbar(
            self.settings_outer,
            orient=tk.VERTICAL,
            command=self.settings_canvas.yview,
            style="Dark.Vertical.TScrollbar",
        )
        self.settings_canvas.configure(yscrollcommand=settings_scroll.set)
        self.tab_settings = tk.Frame(self.settings_canvas, bg=THEME["bg"])
        settings_window = self.settings_canvas.create_window(
            (0, 0), window=self.tab_settings, anchor="nw"
        )
        self.tab_settings.bind(
            "<Configure>",
            lambda _e: self.settings_canvas.configure(scrollregion=self.settings_canvas.bbox("all")),
        )
        self.settings_canvas.bind(
            "<Configure>",
            lambda e: self.settings_canvas.itemconfigure(settings_window, width=e.width),
        )
        self.settings_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        settings_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        self.settings_canvas.bind("<Enter>", lambda _e: self._bind_settings_wheel(True))
        self.settings_canvas.bind("<Leave>", lambda _e: self._bind_settings_wheel(False))

        self._build_run_tab()
        self._build_settings_tab()
        self._switch_page("run")

    def _bind_settings_wheel(self, bind: bool):
        if bind:
            self.root.bind_all("<MouseWheel>", self._on_settings_mousewheel)
        else:
            self.root.unbind_all("<MouseWheel>")

    def _on_settings_mousewheel(self, event):
        if self._active_page == "settings" and event.delta:
            self.settings_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _switch_page(self, page: str):
        self._active_page = page
        if page == "run":
            self.settings_outer.pack_forget()
            self.tab_run.pack(fill=tk.BOTH, expand=True)
            self.btn_nav_run.configure(bg=THEME["blue"])
            self.btn_nav_settings.configure(bg=THEME["btn_dark"])
        else:
            self.tab_run.pack_forget()
            self.settings_outer.pack(fill=tk.BOTH, expand=True)
            self.btn_nav_run.configure(bg=THEME["btn_dark"])
            self.btn_nav_settings.configure(bg=THEME["green"])
            self._update_setup_overview()

    def _build_run_tab(self):
        # 2-Column Responsive Split (Left: Queue & Accounts | Right: Control + IP + Live Logs)
        grid = tk.Frame(self.tab_run, bg=THEME["bg"])
        grid.pack(fill=tk.BOTH, expand=True)
        grid.columnconfigure(0, weight=11, uniform="col")
        grid.columnconfigure(1, weight=10, uniform="col")
        grid.rowconfigure(0, weight=1)

        left_col = tk.Frame(grid, bg=THEME["bg"])
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        right_col = tk.Frame(grid, bg=THEME["bg"])
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_col.rowconfigure(1, weight=1)
        right_col.columnconfigure(0, weight=1)

        # === LEFT CARD: Danh sách tài khoản ===
        acc_card, acc_body, acc_head = self._make_card(
            left_col,
            title="📋 Danh sách Tài khoản",
            title_color=THEME["text"],
            pad_x=12,
            pad_y=10,
        )
        acc_card.pack(fill=tk.BOTH, expand=True)
        self.lbl_acc_count = tk.Label(
            acc_head,
            text="Tổng: 0 | Chờ: 0",
            bg=THEME["card"],
            fg=THEME["cyan"],
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_acc_count.pack(side=tk.RIGHT)

        # Colorful 2x3 action button grid (like reference screenshot)
        btn_grid = tk.Frame(acc_body, bg=THEME["card"])
        btn_grid.pack(fill=tk.X, pady=(0, 8))
        for c in range(3):
            btn_grid.columnconfigure(c, weight=1, uniform="accbtn")

        self.btn_paste_accounts = self._make_btn(
            btn_grid, "+ Dán danh sách", self._open_paste_dialog, THEME["blue"], THEME["blue_hover"]
        )
        self.btn_paste_accounts.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 5))

        self.btn_load_accounts = self._make_btn(
            btn_grid,
            "📂 Nạp file (.txt/.csv/.xlsx)",
            self._load_accounts_file,
            THEME["purple"],
            THEME["purple_hover"],
        )
        self.btn_load_accounts.grid(row=0, column=1, sticky="ew", padx=2, pady=(0, 5))

        self.btn_retry_selected = self._make_btn(
            btn_grid, "🔁 Chạy lại đã chọn", self._retry_selected_accounts, THEME["teal"], THEME["teal_hover"]
        )
        self.btn_retry_selected.grid(row=0, column=2, sticky="ew", padx=(4, 0), pady=(0, 5))

        self.btn_reset_selected = self._make_btn(
            btn_grid, "↩ Đưa về Chờ chạy", self._reset_selected_accounts, THEME["amber"], THEME["amber_hover"]
        )
        self.btn_reset_selected.grid(row=1, column=0, sticky="ew", padx=(0, 4))

        self.btn_delete_done = self._make_btn(
            btn_grid, "🧹 Xóa acc đã xong", self._delete_done_accounts, THEME["slate"], THEME["slate_hover"]
        )
        self.btn_delete_done.grid(row=1, column=1, sticky="ew", padx=2)

        self.btn_delete_selected = self._make_btn(
            btn_grid, "🗑 Xóa dòng đã chọn", self._delete_selected_accounts, THEME["red"], THEME["red_hover"]
        )
        self.btn_delete_selected.grid(row=1, column=2, sticky="ew", padx=(4, 0))

        # Filter pills
        filter_bar = tk.Frame(acc_body, bg=THEME["card"])
        filter_bar.pack(fill=tk.X, pady=(0, 6))
        tk.Label(
            filter_bar, text="Lọc:", bg=THEME["card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")
        ).pack(side=tk.LEFT, padx=(0, 6))
        self.var_filter = tk.StringVar(value="ALL")
        self._filter_buttons: dict[str, tuple[tk.Radiobutton, str]] = {}
        for val, label in FILTER_OPTIONS:
            rb = tk.Radiobutton(
                filter_bar,
                text=label,
                value=val,
                variable=self.var_filter,
                command=self._refresh_accounts_table,
                bg=THEME["card_alt"],
                fg=THEME["text"],
                selectcolor=THEME["blue"],
                activebackground=THEME["slate"],
                activeforeground="#ffffff",
                indicatoron=False,
                relief=tk.FLAT,
                bd=0,
                padx=9,
                pady=3,
                cursor="hand2",
                font=("Segoe UI", 8, "bold"),
            )
            rb.pack(side=tk.LEFT, padx=(0, 4))
            self._filter_buttons[val] = (rb, label)

        # Treeview Table
        tree_frame = tk.Frame(
            acc_body,
            bg="#0e1729",
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        tree_frame.pack(fill=tk.BOTH, expand=True)
        cols = ("stt", "email", "password", "status", "phone", "note", "updated_at")
        self.tree_accounts = ttk.Treeview(
            tree_frame,
            columns=cols,
            show="headings",
            selectmode="extended",
            style="Dark.Treeview",
        )
        headings = [
            ("stt", "#", 38, False),
            ("email", "Email", 195, True),
            ("password", "Mật khẩu", 95, False),
            ("status", "Trạng thái", 90, False),
            ("phone", "SĐT", 90, False),
            ("note", "Ghi chú / Lỗi", 160, True),
            ("updated_at", "Cập nhật", 115, False),
        ]
        for col, text, width, stretch in headings:
            self.tree_accounts.heading(col, text=text)
            self.tree_accounts.column(
                col,
                width=width,
                minwidth=34,
                stretch=stretch,
                anchor=tk.CENTER if col == "stt" else tk.W,
            )
        y_scroll = ttk.Scrollbar(
            tree_frame, orient=tk.VERTICAL, command=self.tree_accounts.yview, style="Dark.Vertical.TScrollbar"
        )
        x_scroll = ttk.Scrollbar(
            tree_frame, orient=tk.HORIZONTAL, command=self.tree_accounts.xview, style="Dark.Horizontal.TScrollbar"
        )
        self.tree_accounts.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)
        self.tree_accounts.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        self.tree_accounts.tag_configure("PENDING", background="#0e1729", foreground="#e2e8f0")
        self.tree_accounts.tag_configure("RUNNING", background="#172554", foreground="#60a5fa")
        self.tree_accounts.tag_configure("DONE", background="#06281b", foreground="#4ade80")
        self.tree_accounts.tag_configure("ERROR", background="#361c06", foreground="#fbbf24")
        self.tree_accounts.tag_configure("DEACTIVATED", background="#3b0d12", foreground="#f87171")
        self.tree_accounts.bind("<Double-1>", self._on_account_double_click)
        self._queue_rows_by_email: dict[str, dict] = {}

        # Bottom run limit + cost bar
        cost_box = tk.Frame(
            acc_body,
            bg=THEME["callout"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
            padx=10,
            pady=8,
        )
        cost_box.pack(fill=tk.X, pady=(8, 0))
        top_cost = tk.Frame(cost_box, bg=THEME["callout"])
        top_cost.pack(fill=tk.X)
        tk.Label(
            top_cost, text="Số acc chạy:", bg=THEME["callout"], fg=THEME["text"], font=("Segoe UI", 9, "bold")
        ).pack(side=tk.LEFT)
        self.var_run_limit = tk.StringVar(value="0")
        self.spin_run_limit = self._make_spinbox(top_cost, 0, 9999, self.var_run_limit, width=6)
        self.spin_run_limit.pack(side=tk.LEFT, padx=(6, 6))
        tk.Label(top_cost, text="(0 = tất cả)", bg=THEME["callout"], fg=THEME["text_muted"], font=("Segoe UI", 8)).pack(
            side=tk.LEFT
        )
        self.btn_refresh_viotp_cost = self._make_btn(
            top_cost,
            "↻ Cập nhật giá & số dư",
            self.refresh_viotp_cost_async,
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=9,
            pady=4,
            font_size=8,
            bold=False,
        )
        self.btn_refresh_viotp_cost.pack(side=tk.RIGHT)

        self.lbl_cost_estimate = tk.Label(
            cost_box,
            text="Chi phí dự kiến: Nhập ViOTP Key ở tab Cài đặt để tính",
            bg=THEME["callout"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 9, "bold"),
            anchor=tk.W,
        )
        self.lbl_cost_estimate.pack(fill=tk.X, pady=(5, 0))
        self.var_run_limit.trace_add("write", lambda *_: self._update_cost_estimate())

        # === RIGHT TOP CARD: Điều khiển chạy & Đổi IP ===
        ctrl_card, ctrl_body, ctrl_head = self._make_card(
            right_col,
            title="🚀 Điều khiển Chạy & Đổi IP",
            title_color=THEME["cyan"],
            pad_x=12,
            pad_y=10,
        )
        ctrl_card.grid(row=0, column=0, sticky="ew", pady=(0, 8))

        self.lbl_banner = tk.Label(
            ctrl_head,
            text="● Sẵn sàng",
            bg=THEME["card"],
            fg=THEME["green_soft"],
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_banner.pack(side=tk.RIGHT)

        # Primary Run Action Buttons
        actions = tk.Frame(ctrl_body, bg=THEME["card"])
        actions.pack(fill=tk.X, pady=(0, 8))
        actions.columnconfigure(0, weight=2)
        actions.columnconfigure(1, weight=2)
        actions.columnconfigure(2, weight=1)

        self.btn_start = self._make_btn(
            actions, "▶ Bắt đầu chạy", self.start_run, THEME["green"], THEME["green_hover"], pady=8, font_size=10
        )
        self.btn_start.grid(row=0, column=0, sticky="ew", padx=(0, 5))

        self.btn_continue = self._make_btn(
            actions,
            "⚡ Tiếp tục (sau Captcha)",
            self.resume_after_manual,
            THEME["amber"],
            THEME["amber_hover"],
            pady=8,
            state=tk.DISABLED,
        )
        self.btn_continue.grid(row=0, column=1, sticky="ew", padx=3)

        self.btn_stop = self._make_btn(
            actions, "⏹ Dừng", self.request_stop, THEME["red"], THEME["red_hover"], pady=8, state=tk.DISABLED
        )
        self.btn_stop.grid(row=0, column=2, sticky="ew", padx=(5, 0))

        # Progress Stat Pills
        prog_bar = tk.Frame(ctrl_body, bg=THEME["callout"], highlightthickness=1, highlightbackground=THEME["border"], padx=10, pady=6)
        prog_bar.pack(fill=tk.X, pady=(0, 8))
        self.lbl_progress_total = tk.Label(
            prog_bar, text="Tổng: 0/0", bg=THEME["callout"], fg=THEME["text"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_progress_total.pack(side=tk.LEFT, padx=(0, 14))
        self.lbl_progress_ok = tk.Label(
            prog_bar, text="Thành công: 0", bg=THEME["callout"], fg=THEME["green_soft"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_progress_ok.pack(side=tk.LEFT, padx=8)
        self.lbl_progress_err = tk.Label(
            prog_bar, text="Lỗi: 0", bg=THEME["callout"], fg=THEME["amber_soft"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_progress_err.pack(side=tk.LEFT, padx=8)
        self.lbl_progress_deact = tk.Label(
            prog_bar, text="Deactivated: 0", bg=THEME["callout"], fg=THEME["red_soft"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_progress_deact.pack(side=tk.LEFT, padx=8)

        # IP Rotation Sub-panel
        ip_box = tk.Frame(
            ctrl_body,
            bg=THEME["card_alt"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
            padx=10,
            pady=8,
        )
        ip_box.pack(fill=tk.X)

        ipbar1 = tk.Frame(ip_box, bg=THEME["card_alt"])
        ipbar1.pack(fill=tk.X)
        tk.Label(
            ipbar1, text="Chế độ đổi IP:", bg=THEME["card_alt"], fg=THEME["text"], font=("Segoe UI", 9, "bold")
        ).pack(side=tk.LEFT)
        self.var_ip_mode = tk.StringVar(value=self.user_cfg.get("ip_mode", IP_MODE_MANUAL))
        if self.var_ip_mode.get() not in IP_MODES:
            self.var_ip_mode.set(IP_MODE_MANUAL)
        self.cmb_ip_mode = ttk.Combobox(
            ipbar1,
            textvariable=self.var_ip_mode,
            values=IP_MODES,
            state="readonly",
            width=30,
            style="Dark.TCombobox",
        )
        self.cmb_ip_mode.pack(side=tk.LEFT, padx=(6, 10))
        self.cmb_ip_mode.bind("<<ComboboxSelected>>", self._on_ip_mode_change)

        tk.Label(ipbar1, text="Đổi sau mỗi", bg=THEME["card_alt"], fg=THEME["text_muted"], font=("Segoe UI", 9)).pack(
            side=tk.LEFT
        )
        self.var_rotate_every = tk.IntVar(value=self.user_cfg.get("rotate_every_n", 2))
        self.spin_rotate_every = self._make_spinbox(ipbar1, 1, 50, self.var_rotate_every, width=4)
        self.spin_rotate_every.pack(side=tk.LEFT, padx=4)
        tk.Label(ipbar1, text="acc", bg=THEME["card_alt"], fg=THEME["text_muted"], font=("Segoe UI", 9)).pack(
            side=tk.LEFT
        )

        ipbar2 = tk.Frame(ip_box, bg=THEME["card_alt"])
        ipbar2.pack(fill=tk.X, pady=(6, 0))
        self.lbl_ip = tk.Label(
            ipbar2,
            text="IP hiện tại: Đang kiểm tra...",
            bg=THEME["card_alt"],
            fg=THEME["cyan"],
            font=("Segoe UI", 9, "bold"),
        )
        self.lbl_ip.pack(side=tk.LEFT)
        self.btn_refresh_ip = self._make_btn(
            ipbar2,
            "↻ Làm mới IP",
            self.run_refresh_ip_async,
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=9,
            pady=3,
            font_size=8,
            bold=False,
        )
        self.btn_refresh_ip.pack(side=tk.RIGHT)

        self.ip_extra_frame = tk.Frame(ip_box, bg=THEME["card_alt"])
        self.ip_extra_frame.pack(fill=tk.X, pady=(6, 0))

        self.manual_ip_frame = tk.Frame(self.ip_extra_frame, bg=THEME["card_alt"])
        self.lbl_manual_ip_status = tk.Label(
            self.manual_ip_frame,
            text="Sẵn sàng chờ IP mới (bật/tắt máy bay trên ĐT khi được nhắc).",
            bg=THEME["card_alt"],
            fg=THEME["cyan"],
            font=("Segoe UI", 8, "bold"),
        )
        self.lbl_manual_ip_status.pack(side=tk.LEFT)
        self.btn_skip_ip = self._make_btn(
            self.manual_ip_frame,
            "Bỏ qua / Chạy tiếp ngay",
            self.skip_manual_ip_wait,
            THEME["amber"],
            THEME["amber_hover"],
            padx=8,
            pady=3,
            font_size=8,
            state=tk.DISABLED,
        )
        self.btn_skip_ip.pack(side=tk.RIGHT)

        self.adb_ip_frame = tk.Frame(self.ip_extra_frame, bg=THEME["card_alt"])
        adb_row1 = tk.Frame(self.adb_ip_frame, bg=THEME["card_alt"])
        adb_row1.pack(fill=tk.X)
        self.lbl_adb = tk.Label(
            adb_row1,
            text="ADB/ĐT: Chưa kiểm tra",
            bg=THEME["card_alt"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 8, "bold"),
        )
        self.lbl_adb.pack(side=tk.LEFT)
        adb_btns = tk.Frame(adb_row1, bg=THEME["card_alt"])
        adb_btns.pack(side=tk.RIGHT)
        self.btn_install_adb = self._make_btn(
            adb_btns, "Cài ADB", self.install_adb_async, THEME["slate"], THEME["slate_hover"], padx=8, pady=3, font_size=8
        )
        self.btn_install_adb.pack(side=tk.LEFT, padx=2)
        self.btn_check_phone = self._make_btn(
            adb_btns,
            "Kiểm tra ĐT & IP",
            self.run_adb_ip_check_async,
            THEME["teal"],
            THEME["teal_hover"],
            padx=8,
            pady=3,
            font_size=8,
        )
        self.btn_check_phone.pack(side=tk.LEFT, padx=2)
        self.btn_test_ip = self._make_btn(
            adb_btns,
            "Test đổi IP 4G",
            self.run_test_ip_async,
            THEME["indigo"],
            THEME["indigo_hover"],
            padx=8,
            pady=3,
            font_size=8,
        )
        self.btn_test_ip.pack(side=tk.LEFT, padx=(2, 0))

        adb_row2 = tk.Frame(self.adb_ip_frame, bg=THEME["card_alt"])
        adb_row2.pack(fill=tk.X, pady=(6, 0))
        tk.Label(
            adb_row2, text="Wi-Fi 4G (SSID):", bg=THEME["card_alt"], fg=THEME["text_muted"], font=("Segoe UI", 8)
        ).pack(side=tk.LEFT)
        self.var_hotspot_ssid = tk.StringVar(value=self.user_cfg.get("hotspot_wifi_ssid", ""))
        self.cmb_wifi_ssid = ttk.Combobox(
            adb_row2,
            textvariable=self.var_hotspot_ssid,
            values=list_windows_wifi_profiles(),
            width=18,
            style="Dark.TCombobox",
        )
        self.cmb_wifi_ssid.pack(side=tk.LEFT, padx=4)
        self.btn_refresh_wifi = self._make_btn(
            adb_row2,
            "Tải DS",
            self._refresh_wifi_profiles,
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=7,
            pady=3,
            font_size=8,
            bold=False,
        )
        self.btn_refresh_wifi.pack(side=tk.LEFT, padx=2)
        self.btn_connect_wifi = self._make_btn(
            adb_row2,
            "Kết nối",
            self.run_connect_wifi_async,
            THEME["blue"],
            THEME["blue_hover"],
            padx=8,
            pady=3,
            font_size=8,
        )
        self.btn_connect_wifi.pack(side=tk.LEFT, padx=2)
        tk.Label(
            adb_row2, text="(Trống nếu USB Tethering)", bg=THEME["card_alt"], fg=THEME["text_dim"], font=("Segoe UI", 8)
        ).pack(side=tk.LEFT, padx=(4, 0))

        # === RIGHT BOTTOM CARD: Nhật ký hoạt động trực tiếp ===
        log_card, log_body, log_head = self._make_card(
            right_col,
            title="📜 Nhật ký hoạt động trực tiếp",
            title_color=THEME["text"],
            pad_x=12,
            pad_y=10,
        )
        log_card.grid(row=1, column=0, sticky="nsew")

        log_btns = tk.Frame(log_head, bg=THEME["card"])
        log_btns.pack(side=tk.RIGHT)
        self._make_btn(
            log_btns,
            "📋 Sao chép",
            self._copy_logs,
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=8,
            pady=3,
            font_size=8,
            bold=False,
        ).pack(side=tk.LEFT, padx=(0, 5))
        self._make_btn(
            log_btns,
            "🗑 Xóa log",
            self._clear_logs,
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=8,
            pady=3,
            font_size=8,
            bold=False,
        ).pack(side=tk.LEFT)

        log_wrap = tk.Frame(
            log_body,
            bg=THEME["log_bg"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        log_wrap.pack(fill=tk.BOTH, expand=True)
        self.txt_log = scrolledtext.ScrolledText(
            log_wrap,
            bg=THEME["log_bg"],
            fg="#e2e8f0",
            insertbackground="white",
            font=("Consolas", 9),
            relief=tk.FLAT,
            bd=6,
            wrap=tk.WORD,
            state=tk.DISABLED,
        )
        self.txt_log.pack(fill=tk.BOTH, expand=True)
        self.txt_log.tag_configure("ok", foreground=THEME["green_soft"])
        self.txt_log.tag_configure("err", foreground=THEME["red_soft"])
        self.txt_log.tag_configure("warn", foreground=THEME["amber_soft"])
        self.txt_log.tag_configure("info", foreground=THEME["cyan"])
        self.txt_log.tag_configure("acc", foreground="#c084fc")

        self._on_ip_mode_change()

    def _copy_logs(self):
        text = self.txt_log.get("1.0", tk.END).strip()
        if not text:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._log("[GUI] Đã sao chép toàn bộ nhật ký vào Clipboard.")

    def _clear_logs(self):
        self.txt_log.config(state=tk.NORMAL)
        self.txt_log.delete("1.0", tk.END)
        self.txt_log.config(state=tk.DISABLED)

    def _export_excel(self):
        try:
            self.state_manager.sync_excel(raise_on_error=True)
            messagebox.showinfo("Excel", "Đã xuất báo cáo Excel.")
        except Exception as exc:
            messagebox.showerror("Excel", str(exc))

    def _build_settings_tab(self):
        tab = self.tab_settings
        self.var_viotp_key = tk.StringVar(value=self.user_cfg.get("viotp_api_key", ""))
        self.var_proxy_enabled = tk.BooleanVar(value=self.user_cfg.get("proxy_enabled", True))
        self.var_proxy_url = tk.StringVar(value=self.user_cfg.get("proxy_url", "http://127.0.0.1:8317"))
        self.var_proxy_key = tk.StringVar(value=self.user_cfg.get("proxy_api_key", ""))
        self.var_browser_path = tk.StringVar(value=self.user_cfg.get("browser_path", ""))
        self.var_gmail_user = tk.StringVar(value=self.user_cfg.get("gmail_user", ""))
        self.var_gmail_app_password = tk.StringVar(value=self.user_cfg.get("gmail_app_password", ""))
        self.var_alias_index = tk.IntVar(value=self.user_cfg.get("alias_start_index", 1))
        if ALIAS_STATE_FILE.exists():
            try:
                self.var_alias_index.set(max(1, int(ALIAS_STATE_FILE.read_text(encoding="utf-8").strip())))
            except (OSError, ValueError):
                pass

        # === TOP BANNER + CHECKLIST MỨC ĐỘ SẴN SÀNG ===
        top_card, top_body, top_head = self._make_card(
            tab,
            title="🧭 HƯỚNG DẪN & KIỂM TRA CẤU HÌNH SETUP",
            subtitle="Nhìn vào 4 mục dưới đây để biết bạn cần chuẩn bị gì trước khi bấm Chạy",
            title_color=THEME["cyan"],
            pad_x=14,
            pad_y=12,
        )
        top_card.pack(fill=tk.X, pady=(0, 10))

        top_actions = tk.Frame(top_head, bg=THEME["card"])
        top_actions.pack(side=tk.RIGHT)
        self._make_btn(
            top_actions,
            "⚡ Kiểm tra tất cả kết nối",
            self._test_all_connections,
            THEME["teal"],
            THEME["teal_hover"],
            padx=11,
            pady=5,
        ).pack(side=tk.LEFT, padx=(0, 6))
        self._make_btn(
            top_actions,
            "💾 Lưu cài đặt",
            self._save_settings_clicked,
            THEME["green"],
            THEME["green_hover"],
            padx=12,
            pady=5,
        ).pack(side=tk.LEFT)

        checklist = tk.Frame(top_body, bg=THEME["card"])
        checklist.pack(fill=tk.X)
        for c in range(4):
            checklist.columnconfigure(c, weight=1, uniform="chk")

        self._chk_cards = {}
        chk_specs = [
            ("gmail", "1. Gmail / IMAP", "Bắt buộc • Lấy OTP email"),
            ("viotp", "2. ViOTP API", "Bắt buộc • Thuê SIM SMS"),
            ("proxy", "3. EasyCLIProxyAPI", "Tùy chọn • Đồng bộ OAuth"),
            ("env", "4. Trình duyệt & IP", "Tự động • Chrome/Edge & IP"),
        ]
        for idx, (key, title, desc) in enumerate(chk_specs):
            box = tk.Frame(
                checklist,
                bg=THEME["callout"],
                highlightthickness=1,
                highlightbackground=THEME["border"],
                padx=10,
                pady=8,
            )
            box.grid(row=0, column=idx, sticky="nsew", padx=(0 if idx == 0 else 4, 0 if idx == 3 else 4))
            tk.Label(box, text=title, bg=THEME["callout"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).pack(
                anchor=tk.W
            )
            tk.Label(box, text=desc, bg=THEME["callout"], fg=THEME["text_dim"], font=("Segoe UI", 8)).pack(
                anchor=tk.W, pady=(1, 4)
            )
            badge = tk.Label(
                box, text="Chưa kiểm tra", bg=THEME["callout"], fg=THEME["amber_soft"], font=("Segoe UI", 8, "bold")
            )
            badge.pack(anchor=tk.W)
            self._chk_cards[key] = badge

        # === BƯỚC 1: GMAIL / IMAP ===
        self._build_setup_step_gmail(tab)

        # === BƯỚC 2: VIOTP API ===
        self._build_setup_step_viotp(tab)

        # === BƯỚC 3: EASYCLIPROXYAPI ===
        self._build_setup_step_proxy(tab)

        # === BƯỚC 4: TRÌNH DUYỆT & ĐỔI IP ===
        self._build_setup_step_browser(tab)

        # Footer action row
        footer = tk.Frame(tab, bg=THEME["bg"])
        footer.pack(fill=tk.X, pady=(4, 14))
        self._make_btn(
            footer,
            "← Quay lại Bảng điều khiển",
            lambda: self._switch_page("run"),
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=14,
            pady=8,
        ).pack(side=tk.LEFT)
        self._make_btn(
            footer,
            "💾 Lưu tất cả cài đặt",
            self._save_settings_clicked,
            THEME["green"],
            THEME["green_hover"],
            padx=16,
            pady=8,
            font_size=10,
        ).pack(side=tk.RIGHT)

        # Live setup listeners
        for var in (
            self.var_gmail_user,
            self.var_gmail_app_password,
            self.var_alias_index,
            self.var_viotp_key,
            self.var_proxy_enabled,
            self.var_proxy_url,
            self.var_browser_path,
        ):
            var.trace_add("write", lambda *_: self._update_setup_overview())

    def _build_step_split(self, parent, title: str, badge_text: str, badge_bg: str):
        card, body, head = self._make_card(parent, title=title, title_color=THEME["text"], pad_x=14, pad_y=10)
        card.pack(fill=tk.X, pady=(0, 10))
        tk.Label(
            head,
            text=badge_text,
            bg=badge_bg,
            fg="#ffffff",
            font=("Segoe UI", 8, "bold"),
            padx=8,
            pady=2,
        ).pack(side=tk.RIGHT)

        split = tk.Frame(body, bg=THEME["card"])
        split.pack(fill=tk.X)
        split.columnconfigure(0, weight=13, uniform="step")
        split.columnconfigure(1, weight=10, uniform="step")

        form = tk.Frame(split, bg=THEME["card"])
        form.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        form.columnconfigure(1, weight=1)

        guide = tk.Frame(
            split,
            bg=THEME["callout"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
            padx=12,
            pady=10,
        )
        guide.grid(row=0, column=1, sticky="nsew")
        return form, guide

    def _add_guide_block(self, guide_frame, heading: str, purpose: str, steps: list[str]):
        tk.Label(
            guide_frame,
            text=heading,
            bg=THEME["callout"],
            fg=THEME["cyan"],
            font=("Segoe UI", 9, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X)
        tk.Label(
            guide_frame,
            text=purpose,
            bg=THEME["callout"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 8),
            justify=tk.LEFT,
            wraplength=420,
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(3, 7))
        for line in steps:
            tk.Label(
                guide_frame,
                text=line,
                bg=THEME["callout"],
                fg=THEME["text"],
                font=("Segoe UI", 8),
                justify=tk.LEFT,
                wraplength=420,
                anchor=tk.W,
            ).pack(fill=tk.X, pady=1)

    def _build_setup_step_gmail(self, tab):
        form, guide = self._build_step_split(
            tab, "BƯỚC 1 — Gmail & IMAP (Tạo Alias & Đọc mã OTP Email)", "BẮT BUỘC", THEME["blue"]
        )
        tk.Label(form, text="Gmail chính:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w", pady=4
        )
        self._make_entry(form, self.var_gmail_user).grid(row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)

        tk.Label(
            form, text="App Password (16 ký tự):", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")
        ).grid(row=1, column=0, sticky="w", pady=4)
        self.ent_gmail_password = self._make_entry(form, self.var_gmail_app_password, show="*")
        self.ent_gmail_password.grid(row=1, column=1, sticky="ew", padx=(8, 6), pady=4)
        self.var_show_gmail = tk.BooleanVar(value=False)
        tk.Checkbutton(
            form,
            text="Hiện",
            variable=self.var_show_gmail,
            command=lambda: self.ent_gmail_password.config(show="" if self.var_show_gmail.get() else "*"),
            bg=THEME["card"],
            fg=THEME["text_muted"],
            selectcolor=THEME["input_bg"],
            activebackground=THEME["card"],
            activeforeground=THEME["text"],
            font=("Segoe UI", 8),
        ).grid(row=1, column=2, sticky="w")

        tk.Label(form, text="Alias index bắt đầu:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, sticky="w", pady=4
        )
        alias_row = tk.Frame(form, bg=THEME["card"])
        alias_row.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)
        self._make_spinbox(alias_row, 1, 99999, self.var_alias_index, width=8).pack(side=tk.LEFT)
        self.lbl_alias_preview = tk.Label(
            alias_row, text="", bg=THEME["card"], fg=THEME["cyan"], font=("Segoe UI", 8)
        )
        self.lbl_alias_preview.pack(side=tk.LEFT, padx=(10, 0))

        test_row = tk.Frame(form, bg=THEME["card"])
        test_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.btn_test_imap = self._make_btn(
            test_row, "🔌 Test kết nối IMAP", self.test_imap_async, THEME["teal"], THEME["teal_hover"], pady=5
        )
        self.btn_test_imap.pack(side=tk.LEFT)
        self.lbl_imap_result = tk.Label(
            test_row, text="Chưa kiểm tra", bg=THEME["card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_imap_result.pack(side=tk.LEFT, padx=(12, 0))

        self._add_guide_block(
            guide,
            "Cần làm gì để setup Gmail IMAP?",
            "Tool dùng 1 Gmail chính để tự sinh nhiều email phụ (chèn dấu chấm tự động) làm mail nhận mã OTP từ OpenAI/Microsoft.",
            [
                "1. Mở Tài khoản Google → Bảo mật → Bật Xác minh 2 bước (2-Step Verification).",
                "2. Tìm mục 'Mật khẩu ứng dụng' (App passwords) → Tạo mới → Copy chuỗi 16 ký tự.",
                "3. Dán Gmail + 16 ký tự vào bên trái (KHÔNG nhập mật khẩu đăng nhập thường).",
                "4. Bấm 'Test kết nối IMAP' — hiện 'Kết nối OK' là hoàn tất.",
            ],
        )

    def _build_setup_step_viotp(self, tab):
        form, guide = self._build_step_split(
            tab, "BƯỚC 2 — ViOTP API (Thuê SIM Việt Nam nhận OTP SMS)", "BẮT BUỘC", THEME["purple"]
        )
        tk.Label(form, text="ViOTP API Token:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).grid(
            row=0, column=0, sticky="w", pady=4
        )
        self.ent_viotp_key = self._make_entry(form, self.var_viotp_key, show="*")
        self.ent_viotp_key.grid(row=0, column=1, sticky="ew", padx=(8, 6), pady=4)
        self.var_show_viotp = tk.BooleanVar(value=False)
        tk.Checkbutton(
            form,
            text="Hiện",
            variable=self.var_show_viotp,
            command=lambda: self.ent_viotp_key.config(show="" if self.var_show_viotp.get() else "*"),
            bg=THEME["card"],
            fg=THEME["text_muted"],
            selectcolor=THEME["input_bg"],
            activebackground=THEME["card"],
            activeforeground=THEME["text"],
            font=("Segoe UI", 8),
        ).grid(row=0, column=2, sticky="w")

        test_row = tk.Frame(form, bg=THEME["card"])
        test_row.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.btn_check_viotp = self._make_btn(
            test_row, "💰 Kiểm tra số dư", self.check_viotp_balance_async, THEME["purple"], THEME["purple_hover"], pady=5
        )
        self.btn_check_viotp.pack(side=tk.LEFT)
        self.lbl_viotp_result = tk.Label(
            test_row, text="Chưa kiểm tra", bg=THEME["card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_viotp_result.pack(side=tk.LEFT, padx=(12, 0))

        self._add_guide_block(
            guide,
            "Cần làm gì để setup ViOTP?",
            "Dùng để thuê số điện thoại nhận SMS xác minh khi đăng ký/verify OpenAI Codex.",
            [
                "1. Đăng nhập viotp.com và nạp sẵn số dư vào tài khoản.",
                "2. Vào mục Tài khoản / API trên web ViOTP → Copy API Token.",
                "3. Dán Token vào ô bên trái và bấm 'Kiểm tra số dư' để xác nhận.",
                "4. Tool sẽ tự báo ước tính chi phí trước khi chạy và chặn nếu thiếu tiền.",
            ],
        )

    def _build_setup_step_proxy(self, tab):
        form, guide = self._build_step_split(
            tab, "BƯỚC 3 — EasyCLIProxyAPI (Đồng bộ OAuth Codex lên Proxy)", "TÙY CHỌN", THEME["teal"]
        )
        tk.Checkbutton(
            form,
            text="Tự động đồng bộ OAuth lên EasyCLIProxyAPI sau khi verify",
            variable=self.var_proxy_enabled,
            bg=THEME["card"],
            fg=THEME["cyan"],
            selectcolor=THEME["input_bg"],
            activebackground=THEME["card"],
            activeforeground=THEME["cyan"],
            font=("Segoe UI", 9, "bold"),
        ).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 6))

        tk.Label(form, text="Proxy URL:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).grid(
            row=1, column=0, sticky="w", pady=4
        )
        self._make_entry(form, self.var_proxy_url).grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=4)

        tk.Label(form, text="Proxy Key / Token:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, sticky="w", pady=4
        )
        self.ent_proxy_key = self._make_entry(form, self.var_proxy_key, show="*")
        self.ent_proxy_key.grid(row=2, column=1, sticky="ew", padx=(8, 6), pady=4)
        self.var_show_proxy = tk.BooleanVar(value=False)
        tk.Checkbutton(
            form,
            text="Hiện",
            variable=self.var_show_proxy,
            command=lambda: self.ent_proxy_key.config(show="" if self.var_show_proxy.get() else "*"),
            bg=THEME["card"],
            fg=THEME["text_muted"],
            selectcolor=THEME["input_bg"],
            activebackground=THEME["card"],
            activeforeground=THEME["text"],
            font=("Segoe UI", 8),
        ).grid(row=2, column=2, sticky="w")

        test_row = tk.Frame(form, bg=THEME["card"])
        test_row.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(10, 0))
        self.btn_test_proxy = self._make_btn(
            test_row, "🌐 Test kết nối Proxy", self.test_proxy_async, THEME["blue"], THEME["blue_hover"], pady=5
        )
        self.btn_test_proxy.pack(side=tk.LEFT)
        self.lbl_proxy_result = tk.Label(
            test_row, text="Chưa kiểm tra", bg=THEME["card"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")
        )
        self.lbl_proxy_result.pack(side=tk.LEFT, padx=(12, 0))

        self._add_guide_block(
            guide,
            "Cần làm gì để setup Proxy Gateway?",
            "Đẩy tự động token Codex vào EasyCLIProxyAPI ngay sau khi verify SĐT xong.",
            [
                "1. Khởi chạy server EasyCLIProxyAPI (mặc định tại http://127.0.0.1:8317).",
                "2. Nhập Proxy Key / Management Token nếu server có cài bảo mật (trống nếu không).",
                "3. Bấm 'Test kết nối Proxy' để đảm bảo server phản hồi OK.",
                "4. Nếu bạn chỉ muốn verify acc mà không đồng bộ Proxy, hãy bỏ tick ở trên.",
            ],
        )

    def _build_setup_step_browser(self, tab):
        form, guide = self._build_step_split(
            tab, "BƯỚC 4 — Trình duyệt & Cách Đổi IP 4G", "MÔI TRƯỜNG", THEME["slate"]
        )
        tk.Label(
            form, text="Đường dẫn trình duyệt:", bg=THEME["card"], fg=THEME["text"], font=("Segoe UI", 9, "bold")
        ).grid(row=0, column=0, sticky="w", pady=4)
        self._make_entry(form, self.var_browser_path).grid(row=0, column=1, sticky="ew", padx=(8, 6), pady=4)
        self._make_btn(
            form,
            "📂 Browse...",
            self._browse_browser_path,
            THEME["slate"],
            THEME["slate_hover"],
            padx=10,
            pady=4,
            font_size=8,
        ).grid(row=0, column=2, sticky="w")

        hint_row = tk.Frame(form, bg=THEME["card"])
        hint_row.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=(2, 0))
        tk.Label(
            hint_row,
            text="Để trống để tự dùng Chrome / Edge mặc định trên Windows.",
            bg=THEME["card"],
            fg=THEME["text_muted"],
            font=("Segoe UI", 8),
        ).pack(side=tk.LEFT)
        self._make_btn(
            hint_row,
            "Xóa (Mặc định)",
            lambda: self.var_browser_path.set(""),
            THEME["btn_dark"],
            THEME["btn_dark_hover"],
            border_color=THEME["border"],
            padx=8,
            pady=2,
            font_size=8,
            bold=False,
        ).pack(side=tk.RIGHT)

        self._add_guide_block(
            guide,
            "Lưu ý Mạng, IPv6 & Đổi IP Android (ADB):",
            "Tắt WARP/VPN và IPv6 trước khi chạy để không lộ IP và không lỗi OAuth.",
            [
                "• Trình duyệt: Để trống dùng Chrome/Edge mặc định; chỉ trỏ .exe khi cần ép riêng.",
                "• Chống trùng IP: Bật 'Tắt IPv6' trên card Wi-Fi/LAN và tắt Cloudflare WARP trước khi bấm Chạy.",
                "• Điện thoại Android khác (ADB): Bật USB Debugging (Xiaomi bật thêm 'USB debugging (Security settings)'; Oppo/Realme bật 'Disable permission monitoring').",
            ],
        )

    def _update_setup_overview(self):
        # Update Alias live preview
        gmail = self.var_gmail_user.get().strip()
        try:
            idx = max(1, int(self.var_alias_index.get()))
        except (TypeError, ValueError, tk.TclError):
            idx = 1
        if hasattr(self, "lbl_alias_preview"):
            if "@" in gmail:
                try:
                    preview = generate_gmail_alias(gmail, idx)
                    self.lbl_alias_preview.config(text=f"→ Alias kế tiếp: {preview}", fg=THEME["cyan"])
                except Exception as exc:
                    self.lbl_alias_preview.config(text=f"→ {exc}", fg=THEME["amber_soft"])
            else:
                self.lbl_alias_preview.config(text="→ Nhập Gmail để xem trước alias", fg=THEME["text_dim"])

        if not hasattr(self, "_chk_cards"):
            return

        # 1. Gmail
        has_gmail = bool(gmail and self.var_gmail_app_password.get().strip())
        if self._imap_ok is True and has_gmail:
            self._chk_cards["gmail"].config(text="✔ Kết nối IMAP OK", fg=THEME["green_soft"])
        elif has_gmail:
            self._chk_cards["gmail"].config(text="● Đã nhập (Nên bấm Test)", fg=THEME["cyan"])
        else:
            self._chk_cards["gmail"].config(text="✖ Chưa nhập Gmail / App Pass", fg=THEME["red_soft"])

        # 2. ViOTP
        has_viotp = bool(self.var_viotp_key.get().strip())
        if self._viotp_ok is True and has_viotp:
            bal_txt = f" ({self._viotp_balance:,.0f}đ)" if self._viotp_balance is not None else ""
            self._chk_cards["viotp"].config(text=f"✔ ViOTP sẵn sàng{bal_txt}", fg=THEME["green_soft"])
        elif has_viotp:
            self._chk_cards["viotp"].config(text="● Đã nhập Key (Nên Test)", fg=THEME["cyan"])
        else:
            self._chk_cards["viotp"].config(text="✖ Thiếu ViOTP API Key", fg=THEME["red_soft"])

        # 3. Proxy
        if not self.var_proxy_enabled.get():
            self._chk_cards["proxy"].config(text="○ Đã tắt đồng bộ (Bỏ qua)", fg=THEME["text_muted"])
        elif self._proxy_ok is True:
            self._chk_cards["proxy"].config(text="✔ Kết nối Proxy OK", fg=THEME["green_soft"])
        elif self.var_proxy_url.get().strip():
            self._chk_cards["proxy"].config(text="● Đang bật (Nên Test)", fg=THEME["cyan"])
        else:
            self._chk_cards["proxy"].config(text="✖ Thiếu Proxy URL", fg=THEME["red_soft"])

        # 4. Env (Trình duyệt + IPv6 + ADB)
        bpath = self.var_browser_path.get().strip()
        ip_mode = self.var_ip_mode.get() if hasattr(self, "var_ip_mode") else IP_MODE_MANUAL
        if self._ipv6_detected:
            self._chk_cards["env"].config(text="✖ IPv6 ĐANG BẬT (Cần tắt)", fg=THEME["red_soft"])
        elif ip_mode == IP_MODE_ADB and self._adb_status and self._adb_status != "READY":
            self._chk_cards["env"].config(text=f"⚠ Chưa thấy ĐT ({self._adb_status})", fg=THEME["amber_soft"])
        elif self._ipv6_checked:
            net_txt = "ADB sẵn sàng" if (ip_mode == IP_MODE_ADB and self._adb_status == "READY") else "IPv6 tắt"
            br_txt = Path(bpath).name if bpath else "Mặc định"
            self._chk_cards["env"].config(text=f"✔ {net_txt} • {br_txt}", fg=THEME["green_soft"])
        else:
            self._chk_cards["env"].config(text="● Đang kiểm tra mạng...", fg=THEME["cyan"])

    def _test_all_connections(self):
        self.test_imap_async()
        self.check_viotp_balance_async()
        if self.var_proxy_enabled.get():
            self.test_proxy_async()
        if hasattr(self, "var_ip_mode") and self.var_ip_mode.get() == IP_MODE_ADB:
            self.run_adb_ip_check_async()
        else:
            self.run_refresh_ip_async()

    def _settings_dict(self):
        return {
            "viotp_api_key": self.var_viotp_key.get().strip(),
            "gmail_user": self.var_gmail_user.get().strip(),
            "gmail_app_password": self.var_gmail_app_password.get().strip(),
            "alias_start_index": self.var_alias_index.get(),
            "proxy_enabled": self.var_proxy_enabled.get(),
            "proxy_url": self.var_proxy_url.get().strip(),
            "proxy_api_key": self.var_proxy_key.get().strip(),
            "browser_path": self.var_browser_path.get().strip(),
            "ip_mode": self.var_ip_mode.get(),
            "rotate_every_n": self.var_rotate_every.get(),
            "json_aging_enabled": False,
            "minimize_to_tray": False,
            "hotspot_wifi_ssid": self.var_hotspot_ssid.get().strip(),
        }

    def _save_settings_clicked(self, show=True):
        try:
            self.user_cfg = {**self.user_cfg, **self._settings_dict()}
            save_config(self.user_cfg)
            self.state_manager.update_config(self.user_cfg)
            ALIAS_STATE_FILE.write_text(str(max(1, int(self.var_alias_index.get()))), encoding="utf-8")
            self._update_setup_overview()
            if show:
                messagebox.showinfo("Cài đặt", "Đã lưu cài đặt thành công.")
            return True
        except Exception as exc:
            if show:
                messagebox.showerror("Lỗi lưu cài đặt", str(exc))
            return False

    def _browse_browser_path(self):
        path = filedialog.askopenfilename(filetypes=[("Browser executable", "*.exe"), ("All files", "*.*")])
        if path:
            self.var_browser_path.set(path)

    def _set_queue_buttons_state(self, state):
        for btn in (
            self.btn_paste_accounts,
            self.btn_load_accounts,
            self.btn_retry_selected,
            self.btn_reset_selected,
            self.btn_delete_selected,
            self.btn_delete_done,
        ):
            btn.config(state=state)

    def _selected_emails(self) -> list[str]:
        emails = []
        for iid in self.tree_accounts.selection():
            vals = self.tree_accounts.item(iid, "values")
            if vals and len(vals) > 1 and vals[1]:
                emails.append(str(vals[1]))
        return emails

    def _refresh_accounts_table(self):
        rows = read_queue_csv()
        self._queue_rows_by_email = {str(r.get("email", "")).strip().lower(): r for r in rows if r.get("email")}
        selected = set(self._selected_emails())
        flt = self.var_filter.get() if hasattr(self, "var_filter") else "ALL"
        for item in self.tree_accounts.get_children():
            self.tree_accounts.delete(item)
        counts = {"PENDING": 0, "RUNNING": 0, "DONE": 0, "ERROR": 0, "DEACTIVATED": 0}
        stt = 0
        to_select = []
        for idx, r in enumerate(rows, start=1):
            email = str(r.get("email", "")).strip()
            if not email:
                continue
            status = str(r.get("status", "")).strip().upper() or "PENDING"
            if status not in STATUS_LABELS:
                status = "PENDING"
            counts[status] = counts.get(status, 0) + 1
            if flt != "ALL" and status != flt:
                continue
            stt += 1
            iid = email.lower()
            if self.tree_accounts.exists(iid):
                iid = f"{iid}#{idx}"
            raw_note = str(r.get("note", "") or "").strip()
            if status == "PENDING" and raw_note.startswith("M.") and "MsaArtifacts" in raw_note:
                display_note = "Sẵn sàng chạy (có token Outlook)"
            else:
                display_note = raw_note
            self.tree_accounts.insert(
                "",
                tk.END,
                iid=iid,
                values=(
                    stt,
                    email,
                    r.get("password", ""),
                    STATUS_LABELS.get(status, status),
                    r.get("phone", ""),
                    display_note,
                    r.get("updated_at", ""),
                ),
                tags=(status,),
            )
            if email in selected:
                to_select.append(iid)
        if to_select:
            self.tree_accounts.selection_set(to_select)
        self._loaded_acc_count = counts["PENDING"]
        total_rows = len(self._queue_rows_by_email)
        if hasattr(self, "_filter_buttons"):
            for val, (rb, base_label) in self._filter_buttons.items():
                n = total_rows if val == "ALL" else counts.get(val, 0)
                rb.config(text=f"{base_label} ({n})")
        self.lbl_acc_count.config(
            text=f"Tổng: {total_rows} | Chờ: {counts['PENDING']} | Xong: {counts['DONE']} | Deact: {counts['DEACTIVATED']}"
        )
        self._update_cost_estimate()

    def _open_paste_dialog(self):
        if self.is_running:
            return
        win = tk.Toplevel(self.root)
        win.title("Dán danh sách tài khoản")
        win.geometry("700x440")
        win.minsize(560, 360)
        win.configure(bg=THEME["bg"])
        win.transient(self.root)
        win.grab_set()
        tk.Label(
            win,
            text="Dán mọi định dạng (email|pass, email|pass|token|client_id, hoặc copy từ CSV/Excel). Tự lọc rác & chống trùng:",
            bg=THEME["bg"],
            fg=THEME["text"],
            font=("Segoe UI", 9, "bold"),
            wraplength=660,
            justify=tk.LEFT,
        ).pack(anchor=tk.W, padx=12, pady=(12, 6))
        btns = tk.Frame(win, bg=THEME["bg"])
        btns.pack(side=tk.BOTTOM, fill=tk.X, padx=12, pady=(6, 12))
        txt = scrolledtext.ScrolledText(
            win,
            bg=THEME["log_bg"],
            fg=THEME["text"],
            insertbackground=THEME["cyan"],
            font=("Consolas", 9),
            wrap=tk.NONE,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        txt.pack(fill=tk.BOTH, expand=True, padx=12, pady=4)

        def paste_clip():
            try:
                clip = self.root.clipboard_get()
                if clip:
                    txt.insert(tk.END, ("\n" if txt.get("1.0", tk.END).strip() else "") + clip)
            except tk.TclError:
                messagebox.showwarning("Clipboard", "Clipboard trống hoặc không phải văn bản.", parent=win)

        def do_import():
            records, skipped = parse_account_records(txt.get("1.0", tk.END))
            if not records:
                messagebox.showwarning(
                    "Không có tài khoản hợp lệ", "Không tìm thấy dòng nào có email & mật khẩu hợp lệ.", parent=win
                )
                return
            added, dup = merge_queue_records(records)
            self._refresh_accounts_table()
            self._log(f"[ACC] Đã dán: thêm {added} acc, bỏ qua {dup + skipped} dòng trùng/lỗi.")
            win.destroy()

        self._make_btn(btns, "📋 Dán từ Clipboard", paste_clip, THEME["slate"], THEME["slate_hover"]).pack(side=tk.LEFT)
        self._make_btn(btns, "✔ Nhập vào danh sách", do_import, THEME["blue"], THEME["blue_hover"]).pack(
            side=tk.LEFT, padx=8
        )
        self._make_btn(btns, "Đóng", win.destroy, THEME["btn_dark"], THEME["btn_dark_hover"], border_color=THEME["border"]).pack(
            side=tk.RIGHT
        )
        txt.focus_set()

    def _load_accounts_file(self):
        if self.is_running:
            return
        path = filedialog.askopenfilename(
            filetypes=[
                ("Account files", "*.txt *.csv *.xlsx"),
                ("Text files", "*.txt"),
                ("Excel/CSV", "*.xlsx *.csv"),
                ("All files", "*.*"),
            ]
        )
        if not path:
            return
        try:
            records, skipped = load_account_records_from_file(path)
            added, dup = merge_queue_records(records)
            self._refresh_accounts_table()
            self._log(f"[ACC] Nạp từ {path}: thêm {added} acc, bỏ qua {dup + skipped} dòng trùng/lỗi.")
        except Exception as exc:
            messagebox.showerror("Lỗi đọc danh sách", str(exc))

    def _reset_selected_accounts(self):
        if self.is_running:
            return
        emails = self._selected_emails()
        if not emails:
            messagebox.showinfo("Chưa chọn dòng", "Hãy chọn ít nhất 1 dòng trong bảng.")
            return
        count = reset_queue_records_to_pending(set(emails))
        self._refresh_accounts_table()
        self._log(f"[ACC] Đã đưa {count} tài khoản về trạng thái Chờ chạy.")

    def _delete_selected_accounts(self):
        if self.is_running:
            return
        emails = self._selected_emails()
        if not emails:
            messagebox.showinfo("Chưa chọn dòng", "Hãy chọn ít nhất 1 dòng trong bảng.")
            return
        if not messagebox.askyesno("Xác nhận xóa", f"Xóa {len(emails)} tài khoản đã chọn khỏi danh sách?"):
            return
        count = delete_queue_records(set(emails))
        self._refresh_accounts_table()
        self._log(f"[ACC] Đã xóa {count} tài khoản khỏi danh sách.")

    def _delete_done_accounts(self):
        if self.is_running:
            return
        if not messagebox.askyesno("Xác nhận xóa", "Xóa toàn bộ tài khoản đã Thành công khỏi bảng?"):
            return
        count = delete_done_queue_records()
        self._refresh_accounts_table()
        self._log(f"[ACC] Đã xóa {count} tài khoản đã xong.")

    def _retry_selected_accounts(self):
        if self.is_running:
            return
        emails = self._selected_emails()
        if not emails:
            messagebox.showinfo("Chưa chọn dòng", "Hãy chọn 1 hoặc nhiều dòng để chạy lại.")
            return
        selected = []
        for email in emails:
            row = self._queue_rows_by_email.get(email.lower())
            if row and row.get("password"):
                selected.append((row["email"], row["password"]))
        if not selected:
            messagebox.showwarning("Không hợp lệ", "Không tìm thấy mật khẩu cho các dòng đã chọn.")
            return
        reset_queue_records_to_pending({e for e, _ in selected})
        self._refresh_accounts_table()
        self.start_run(accounts_override=selected, ignore_limit=True)

    def _on_account_double_click(self, _event):
        emails = self._selected_emails()
        if not emails:
            return
        row = self._queue_rows_by_email.get(emails[0].lower())
        if not row:
            return
        win = tk.Toplevel(self.root)
        win.title(f"Chi tiết: {row.get('email', '')}")
        win.geometry("580x360")
        win.configure(bg=THEME["bg"])
        win.transient(self.root)
        info = tk.Frame(win, bg=THEME["bg"], padx=14, pady=12)
        info.pack(fill=tk.BOTH, expand=True)
        status = str(row.get("status", "PENDING")).upper()
        for label, val in [
            ("Email:", row.get("email", "")),
            ("Mật khẩu:", row.get("password", "")),
            ("Trạng thái:", STATUS_LABELS.get(status, status)),
            ("SĐT:", row.get("phone", "") or "-"),
            ("Cập nhật:", row.get("updated_at", "") or "-"),
        ]:
            r_frame = tk.Frame(info, bg=THEME["bg"])
            r_frame.pack(fill=tk.X, pady=2)
            tk.Label(r_frame, text=label, width=12, anchor=tk.W, bg=THEME["bg"], fg=THEME["text_muted"], font=("Segoe UI", 9, "bold")).pack(
                side=tk.LEFT
            )
            tk.Label(r_frame, text=val, bg=THEME["bg"], fg=THEME["text"], font=("Segoe UI", 9)).pack(side=tk.LEFT)
        tk.Label(info, text="Ghi chú / Lỗi:", bg=THEME["bg"], fg=THEME["cyan"], font=("Segoe UI", 9, "bold")).pack(
            anchor=tk.W, pady=(8, 4)
        )
        txt = scrolledtext.ScrolledText(
            info,
            height=6,
            bg=THEME["log_bg"],
            fg=THEME["text"],
            font=("Consolas", 9),
            wrap=tk.WORD,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        txt.pack(fill=tk.BOTH, expand=True)
        txt.insert("1.0", row.get("note", "") or "(Không có ghi chú)")
        txt.config(state=tk.DISABLED)
        btns = tk.Frame(info, bg=THEME["bg"])
        btns.pack(fill=tk.X, pady=(10, 0))

        def copy_text(val):
            self.root.clipboard_clear()
            self.root.clipboard_append(val)

        self._make_btn(
            btns,
            "Copy email|pass",
            lambda: copy_text(f"{row.get('email', '')}|{row.get('password', '')}"),
            THEME["blue"],
            THEME["blue_hover"],
        ).pack(side=tk.LEFT)
        self._make_btn(
            btns, "Copy lỗi", lambda: copy_text(row.get("note", "")), THEME["slate"], THEME["slate_hover"]
        ).pack(side=tk.LEFT, padx=8)
        self._make_btn(
            btns, "Đóng", win.destroy, THEME["btn_dark"], THEME["btn_dark_hover"], border_color=THEME["border"]
        ).pack(side=tk.RIGHT)

    def _on_close(self):
        self._quit_app()

    def _quit_app(self):
        if self._quitting:
            return
        self._quitting = True
        self.stop_event.set()
        self.skip_ip_event.set()
        self.pause_event.set()
        self.root.destroy()

    def _update_cost_estimate(self):
        _count, text, color = compute_run_cost_summary(
            self._loaded_acc_count, self.var_run_limit.get(), self._viotp_unit_price, self._viotp_balance
        )
        self.lbl_cost_estimate.config(text=text, fg=color)

    def refresh_viotp_cost_async(self):
        key = self.var_viotp_key.get().strip()
        if not key:
            self._viotp_unit_price = self._viotp_balance = None
            self.lbl_cost_estimate.config(
                text="Chi phí dự kiến: Nhập ViOTP Key ở tab Cài đặt để tính", fg=THEME["text_muted"]
            )
            return
        self.btn_refresh_viotp_cost.config(state=tk.DISABLED)
        self.lbl_cost_estimate.config(text="Chi phí dự kiến: Đang tải giá & số dư ViOTP...", fg=THEME["cyan"])
        threading.Thread(target=self._do_refresh_viotp_cost, args=(key,), daemon=True).start()

    def _do_refresh_viotp_cost(self, key):
        try:
            sms = SmsClient(key, self.base_cfg.viotp_base_url, self.base_cfg.viotp_carrier, max_requests=0)
            svc = sms.get_service(self.base_cfg.viotp_service_keyword)
            bal = sms.get_balance()

            def update():
                self._viotp_unit_price, self._viotp_balance = float(svc["price"]), float(bal)
                self._viotp_ok = True
                self._update_cost_estimate()
                self._update_setup_overview()

            self._ui(update)
        except Exception as exc:
            err_msg = str(exc)
            self._viotp_ok = False
            self._ui(
                lambda m=err_msg: self.lbl_cost_estimate.config(
                    text=f"Chi phí dự kiến: Lỗi lấy giá ViOTP ({m})", fg=THEME["red_soft"]
                )
            )
            self._ui(self._update_setup_overview)
        finally:
            self._ui(lambda: self.btn_refresh_viotp_cost.config(state=tk.NORMAL))

    def _open_output_dir(self):
        path = get_output_dir()
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception as exc:
            messagebox.showerror("Không mở được thư mục", str(exc))

    def _on_ip_mode_change(self, *_):
        mode = self.var_ip_mode.get()
        self.spin_rotate_every.config(state=tk.DISABLED if mode == IP_MODE_NONE or self.is_running else tk.NORMAL)
        self.manual_ip_frame.pack_forget()
        self.adb_ip_frame.pack_forget()
        if mode == IP_MODE_NONE:
            self.ip_extra_frame.pack_forget()
        else:
            self.ip_extra_frame.pack(fill=tk.X, pady=(6, 0))
            (self.manual_ip_frame if mode == IP_MODE_MANUAL else self.adb_ip_frame).pack(fill=tk.X)

    def _set_ip_label(self, ip, ipv6: str | None = None, ipv6_checked: bool = False):
        if ipv6_checked:
            self._ipv6_checked = True
            self._ipv6_detected = ipv6
            self._update_setup_overview()
        if not ip:
            self.lbl_ip.config(text="IP hiện tại: Không xác định", fg=THEME["red_soft"])
            return
        if ipv6:
            self.lbl_ip.config(text=f"IP: {ip} | ⚠ IPv6 ĐANG BẬT ({ipv6})", fg=THEME["amber_soft"])
        elif ipv6_checked:
            self.lbl_ip.config(text=f"IP: {ip} | IPv6: Đã tắt ✔", fg=THEME["green_soft"])
        else:
            self.lbl_ip.config(text=f"IP hiện tại: {ip}", fg=THEME["green_soft"])

    def run_refresh_ip_async(self):
        self.btn_refresh_ip.config(state=tk.DISABLED)
        threading.Thread(target=self._do_refresh_ip, daemon=True).start()

    def _do_refresh_ip(self):
        ip = get_public_ip(timeout=6)
        ipv6 = get_public_ipv6(timeout=3)
        self._safe_after(lambda: self._set_ip_label(ip, ipv6=ipv6, ipv6_checked=True))
        self._log(f"[IP] IPv4: {ip or 'Không xác định'} | IPv6: {ipv6 or 'Đã tắt'}")
        self._safe_after(lambda: self.btn_refresh_ip.config(state=tk.NORMAL))

    def _set_adb_ip_labels(self, status, message, ip, ipv6: str | None = None, ipv6_checked: bool = False):
        self._adb_status = status
        colors = {
            "READY": THEME["green_soft"],
            "NO_ADB": THEME["red_soft"],
            "UNAUTHORIZED": THEME["amber_soft"],
            "NO_DEVICE": THEME["red_soft"],
        }
        self.lbl_adb.config(text=f"ADB/ĐT: {message}", fg=colors.get(status, THEME["red_soft"]))
        self._set_ip_label(ip, ipv6=ipv6, ipv6_checked=ipv6_checked)

    def run_adb_ip_check_async(self):
        self.btn_check_phone.config(state=tk.DISABLED)
        threading.Thread(target=self._do_adb_ip_check, daemon=True).start()

    def _do_adb_ip_check(self):
        status, msg = check_adb_device()
        ip = get_public_ip()
        ipv6 = get_public_ipv6(timeout=3)
        self._safe_after(lambda: self._set_adb_ip_labels(status, msg, ip, ipv6=ipv6, ipv6_checked=True))
        self._log(f"[ADB/ĐT] {status}: {msg} | IPv4: {ip or 'N/A'} | IPv6: {ipv6 or 'Đã tắt'}")
        self._safe_after(lambda: self.btn_check_phone.config(state=tk.NORMAL))

    def install_adb_async(self):
        self.btn_install_adb.config(state=tk.DISABLED)
        threading.Thread(target=self._do_install_adb, daemon=True).start()

    def _do_install_adb(self):
        ok, msg = install_adb_local(progress_cb=self._log)
        self._log(f"[CÀI ADB] {msg}")
        self.root.after(0, lambda: self.btn_install_adb.config(state=tk.NORMAL))
        if ok:
            self.root.after(0, self.run_adb_ip_check_async)

    def _refresh_wifi_profiles(self):
        profiles = list_windows_wifi_profiles()
        self.cmb_wifi_ssid["values"] = profiles
        self._log(f"[WIFI] Đã tìm thấy {len(profiles)} profile Wi-Fi trên Windows.")

    def run_connect_wifi_async(self):
        ssid = self.var_hotspot_ssid.get().strip()
        if not ssid:
            self._log("[WIFI] Hãy nhập hoặc chọn tên Wi-Fi 4G (SSID) trước.")
            return
        self.btn_connect_wifi.config(state=tk.DISABLED)
        threading.Thread(target=self._do_connect_wifi, args=(ssid,), daemon=True).start()

    def _do_connect_wifi(self, ssid):
        ok = False
        try:
            ok = connect_windows_wifi(ssid, log_cb=self._log, max_wait=15.0)
        finally:
            self._ui(lambda: self.btn_connect_wifi.config(state=tk.NORMAL))
            if ok:
                self._ui(self.run_refresh_ip_async)

    def run_test_ip_async(self):
        ssid = self.var_hotspot_ssid.get().strip()
        self.user_cfg["hotspot_wifi_ssid"] = ssid
        save_config(self.user_cfg)
        self.btn_test_ip.config(state=tk.DISABLED)
        threading.Thread(target=self._do_test_ip, args=(ssid,), daemon=True).start()

    def _do_test_ip(self, ssid=""):
        try:
            status, msg = check_adb_device()
            self._log(f"[ADB] {status}: {msg}")
            if status == "READY":
                ok, old, new = rotate_android_4g_ip(log_cb=self._log, wifi_ssid=ssid)
                self._log(
                    f"[TEST ĐỔI IP] {'Thành công' if ok else 'Không đổi được'}: {old or 'N/A'} -> {new or 'N/A'}"
                )
                self._ui(lambda: self._set_adb_ip_labels(status, msg, new or old))
        except Exception as exc:
            self._log(f"[TEST ĐỔI IP] Lỗi: {exc}")
        finally:
            self._ui(lambda: self.btn_test_ip.config(state=tk.NORMAL))

    def _ui(self, fn):
        self._ui_queue.put(fn)

    def check_viotp_balance_async(self):
        key = self.var_viotp_key.get().strip()
        if not key:
            self._viotp_ok = False
            self.lbl_viotp_result.config(text="Nhập API Key trước", fg=THEME["red_soft"])
            self._update_setup_overview()
            return
        self.lbl_viotp_result.config(text="Đang kiểm tra...", fg=THEME["cyan"])
        self.btn_check_viotp.config(state=tk.DISABLED)
        threading.Thread(target=self._check_viotp_balance, args=(key,), daemon=True).start()

    def _check_viotp_balance(self, key):
        bal = None
        try:
            bal = SmsClient(key, self.base_cfg.viotp_base_url, self.base_cfg.viotp_carrier, max_requests=0).get_balance()
            text, color = f"✔ Số dư: {bal:,.0f}đ", THEME["green_soft"]
            self._viotp_ok = True
        except Exception as exc:
            text, color = f"✖ Lỗi: {exc}", THEME["red_soft"]
            self._viotp_ok = False
        if bal is not None:
            def update_cost_balance():
                self._viotp_balance = float(bal)
                self._update_cost_estimate()

            self._ui(update_cost_balance)
        self._ui(lambda: self.lbl_viotp_result.config(text=text, fg=color))
        self._ui(lambda: self.btn_check_viotp.config(state=tk.NORMAL))
        self._ui(self._update_setup_overview)

    def test_imap_async(self):
        user, password = self.var_gmail_user.get().strip(), self.var_gmail_app_password.get().strip()
        if not user or not password:
            self._imap_ok = False
            self.lbl_imap_result.config(text="Nhập Gmail và App Password", fg=THEME["red_soft"])
            self._update_setup_overview()
            return
        self.lbl_imap_result.config(text="Đang kiểm tra...", fg=THEME["cyan"])
        self.btn_test_imap.config(state=tk.DISABLED)
        threading.Thread(target=self._test_imap, args=(user, password), daemon=True).start()

    def _test_imap(self, user, password):
        try:
            ok, msg = ImapOtpReader(user, password).check_connection()
        except Exception as exc:
            ok, msg = False, str(exc)
        self._imap_ok = bool(ok)
        self._ui(
            lambda: self.lbl_imap_result.config(
                text="✔ Kết nối OK" if ok else f"✖ Lỗi: {msg}",
                fg=THEME["green_soft"] if ok else THEME["red_soft"],
            )
        )
        self._ui(lambda: self.btn_test_imap.config(state=tk.NORMAL))
        self._ui(self._update_setup_overview)

    def test_proxy_async(self):
        url, key = self.var_proxy_url.get().strip(), self.var_proxy_key.get().strip()
        if not url:
            self._proxy_ok = False
            self.lbl_proxy_result.config(text="Nhập Proxy URL trước", fg=THEME["red_soft"])
            self._update_setup_overview()
            return
        self.lbl_proxy_result.config(text="Đang kiểm tra...", fg=THEME["cyan"])
        self.btn_test_proxy.config(state=tk.DISABLED)
        threading.Thread(target=self._test_proxy, args=(url, key), daemon=True).start()

    def _test_proxy(self, url, key):
        try:
            ok, msg = GatewayClient(url, key).check_connection()
        except Exception as exc:
            ok, msg = False, str(exc)
        self._proxy_ok = bool(ok)
        self._ui(
            lambda: self.lbl_proxy_result.config(
                text="✔ Kết nối OK" if ok else f"✖ Lỗi: {msg}",
                fg=THEME["green_soft"] if ok else THEME["red_soft"],
            )
        )
        self._ui(lambda: self.btn_test_proxy.config(state=tk.NORMAL))
        self._ui(self._update_setup_overview)

    def _proxy_preflight(self, url, key):
        base = re.sub(r"/v1/?$", "", url.rstrip("/"))
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        response = requests.get(
            base + "/v0/management/codex-auth-url", params={"is_webui": "true"}, headers=headers, timeout=4
        )
        response.raise_for_status()

    def _safe_after(self, fn):
        if self._quitting:
            return
        try:
            self.root.after(0, fn)
        except tk.TclError:
            pass

    def _handle_manual_pause(self, message):
        beep()
        self.pause_event.clear()
        self._log(f"\n[CẦN THAO TÁC TAY] {message}")
        self._safe_after(lambda: self.btn_continue.config(state=tk.NORMAL))
        self._safe_after(lambda: self.lbl_banner.config(text=f"⏸ {message}", fg=THEME["amber_soft"]))
        self.pause_event.wait()
        self._safe_after(lambda: self.btn_continue.config(state=tk.DISABLED))
        if not self.stop_event.is_set():
            self._safe_after(lambda: self.lbl_banner.config(text="▶ Đang chạy...", fg=THEME["cyan"]))

    def resume_after_manual(self):
        self.pause_event.set()

    def skip_manual_ip_wait(self):
        self.skip_ip_event.set()

    def request_stop(self):
        self.stop_requested = True
        self.stop_event.set()
        self.skip_ip_event.set()
        self.pause_event.set()
        self.btn_stop.config(state=tk.DISABLED)
        self.lbl_banner.config(text="⏹ Đang dừng...", fg=THEME["red_soft"])

    def start_run(self, accounts_override=None, ignore_limit=False):
        if self.is_running:
            return
        key = self.var_viotp_key.get().strip()
        if not key:
            messagebox.showwarning("Thiếu ViOTP API Key", "Vui lòng nhập ViOTP API Key trong tab Cài đặt.")
            self._switch_page("settings")
            return
        accounts = list(accounts_override) if accounts_override is not None else load_pending_from_queue_csv()
        if not accounts:
            messagebox.showwarning(
                "Thiếu danh sách tài khoản",
                "Không có tài khoản nào ở trạng thái Chờ chạy. Hãy dán danh sách hoặc nạp file.",
            )
            return
        if not self.var_gmail_user.get().strip() or not self.var_gmail_app_password.get().strip():
            messagebox.showwarning("Thiếu cấu hình Gmail IMAP", "Vui lòng nhập Gmail và App Password trong tab Cài đặt.")
            self._switch_page("settings")
            return
        try:
            raw_limit = self.var_run_limit.get().strip()
            run_limit = int(raw_limit) if raw_limit else 0
            if run_limit < 0:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showwarning("Sai số acc cần chạy", "Số acc cần chạy phải là số nguyên >= 0 (0 = chạy tất cả).")
            return
        try:
            rotate_every = int(self.var_rotate_every.get())
            if self.var_ip_mode.get() != IP_MODE_NONE and rotate_every < 1:
                raise ValueError
        except (ValueError, tk.TclError):
            messagebox.showwarning("Sai cấu hình đổi IP", "Số tài khoản giữa các lần đổi IP phải là số nguyên dương.")
            return
        if self.var_proxy_enabled.get():
            url = self.var_proxy_url.get().strip()
            if not url:
                messagebox.showwarning("Thiếu Proxy URL", "Hãy nhập Proxy URL hoặc tắt tùy chọn tự đồng bộ.")
                self._switch_page("settings")
                return
            try:
                self._proxy_preflight(url, self.var_proxy_key.get().strip())
            except Exception as exc:
                messagebox.showwarning("Proxy chưa sẵn sàng", f"Không kết nối được EasyCLIProxyAPI: {exc}")
                return
        ip_mode = self.var_ip_mode.get()
        if ip_mode == IP_MODE_ADB:
            adb_status, adb_msg = check_adb_device()
            self._set_adb_ip_labels(adb_status, adb_msg, self._current_ip)
            if adb_status != "READY":
                messagebox.showwarning(
                    "Chưa kết nối điện thoại ADB",
                    f"{adb_msg}\n\n"
                    "Hãy cắm cáp USB, bật USB Debugging và bấm Cho phép trên điện thoại trước khi chạy.\n"
                    "(Hoặc đổi sang chế độ 'Thủ công thông minh' nếu bạn tự bật/tắt máy bay bằng tay.)",
                )
                return
        if not self._save_settings_clicked(show=False):
            return
        run_accounts = accounts if ignore_limit or run_limit <= 0 else accounts[:run_limit]
        cost_line = (
            f"Dự kiến tốn tối đa: {len(run_accounts) * self._viotp_unit_price:,.0f}đ "
            f"(Số dư: {self._viotp_balance:,.0f}đ)"
            if (self._viotp_unit_price is not None and self._viotp_balance is not None)
            else "Chi phí: ~3,400đ/acc (tự kiểm tra số dư khi bắt đầu)"
        )
        limit_hint = " (đang để 0 = chạy TẤT CẢ)" if (not ignore_limit and run_limit == 0 and len(accounts) > 1) else ""
        if not messagebox.askyesno(
            "Xác nhận trước khi chạy",
            f"• Số acc sẽ chạy: {len(run_accounts)} acc{limit_hint}\n"
            f"• {cost_line}\n"
            f"• Đổi IP: {ip_mode} (mỗi {rotate_every} acc)\n\n"
            "Bắt đầu chạy ngay?",
        ):
            return
        if len(run_accounts) < len(accounts):
            self._log(f"[ACC] Sẽ chạy {len(run_accounts)}/{len(accounts)} tài khoản trong phiên này.")
        self.is_running = True
        self.stop_requested = False
        self.stop_event.clear()
        self.skip_ip_event.clear()
        self.btn_start.config(state=tk.DISABLED)
        self.btn_stop.config(state=tk.NORMAL)
        self.cmb_ip_mode.config(state="disabled")
        self.spin_run_limit.config(state=tk.DISABLED)
        self._set_queue_buttons_state(tk.DISABLED)
        self.btn_test_ip.config(state=tk.DISABLED)
        self.lbl_banner.config(text="▶ Đang khởi chạy...", fg=THEME["cyan"])
        self._update_progress(0, len(run_accounts), 0, 0, 0)
        threading.Thread(
            target=self._worker_run,
            args=(
                run_accounts,
                rotate_every,
                self.var_ip_mode.get(),
                self._runtime_config(),
                self.var_browser_path.get().strip(),
                self.var_proxy_enabled.get(),
            ),
            daemon=True,
        ).start()

    def _update_progress(self, done, total, ok, err, deact):
        self.root.after(0, lambda: self.lbl_progress_total.config(text=f"Tổng: {done}/{total}"))
        self.root.after(0, lambda: self.lbl_progress_ok.config(text=f"Thành công: {ok}"))
        self.root.after(0, lambda: self.lbl_progress_err.config(text=f"Lỗi: {err}"))
        self.root.after(0, lambda: self.lbl_progress_deact.config(text=f"Deactivated: {deact}"))

    def _worker_run(self, accounts, rotate_every, ip_mode, cfg, browser_path, proxy_enabled):
        old_stdout, old_stderr = sys.stdout, sys.stderr
        writer = QueueWriter(self.log_queue)
        sys.stdout = writer
        sys.stderr = writer
        done = count_ok = count_err = count_deact = 0
        try:
            sms = SmsClient(cfg.viotp_api_token, cfg.viotp_base_url, cfg.viotp_carrier, max_requests=len(accounts))
            svc = sms.get_service(cfg.viotp_service_keyword)
            bal, cost = sms.check_budget(len(accounts), svc["price"])
            print(f"[OK] ViOTP: {bal:,.0f}đ | dự kiến {cost:,.0f}đ")
            imap = ImapOtpReader(cfg.gmail_user, cfg.gmail_app_password)
            gateway = GatewayClient(cfg.cpa_base_url, cfg.cpa_management_key)
            runner = GuiBrowserRunner(
                cfg,
                imap,
                sms,
                gateway,
                svc["serviceId"],
                pause_callback=self._handle_manual_pause,
                stop_event=self.stop_event,
                browser_path=browser_path,
                proxy_enabled=proxy_enabled,
            )
            history = deque(maxlen=MAX_USED_IPS)
            used_ips: set[str] = set()
            if USED_IPS_FILE.exists():
                try:
                    for line in USED_IPS_FILE.read_text(encoding="utf-8").splitlines():
                        ip_item = line.strip()
                        if ip_item and ip_item not in history:
                            history.append(ip_item)
                    used_ips.update(history)
                except OSError:
                    pass

            def remember(ip):
                if not ip:
                    return
                if ip in history:
                    history.remove(ip)
                history.append(ip)
                used_ips.clear()
                used_ips.update(history)
                try:
                    USED_IPS_FILE.parent.mkdir(parents=True, exist_ok=True)
                    USED_IPS_FILE.write_text("\n".join(history) + "\n", encoding="utf-8")
                except OSError:
                    pass

            ipv6 = get_public_ipv6()
            if ipv6:
                print(
                    f"[LỖI IPv6] Phát hiện IPv6 công khai ({ipv6}) đang bật — dừng trước khi chạy để tránh lỗi code_exchange_failed / lộ IP. Hãy tắt IPv6 hoặc WARP rồi chạy lại."
                )
                self._safe_after(lambda v6=ipv6: self._set_ip_label(self._current_ip or get_public_ip(timeout=3), ipv6=v6, ipv6_checked=True))
                self._safe_after(
                    lambda v6=ipv6: messagebox.showwarning(
                        "Phát hiện IPv6 đang bật",
                        f"Máy đang có IPv6 công khai ({v6}).\n"
                        "Tool đã tự dừng để tránh lộ IP thật và tránh lỗi OAuth.\n\n"
                        "Hãy tắt WARP hoặc tắt IPv6 trên card mạng đang dùng rồi bấm Chạy lại.",
                    )
                )
                return
            initial_ip = get_public_ip()
            ip_already_used = bool(initial_ip and initial_ip in used_ips)
            self._current_ip = initial_ip or ""
            remember(initial_ip)
            self._safe_after(lambda ip=initial_ip: self._set_ip_label(ip, ipv6=None, ipv6_checked=True))
            print(f"[IP] IPv4 ban đầu: {initial_ip or 'Không xác định'} | IPv6: Đã tắt" + (" (IPv4 đã dùng -> sẽ xoay IP trước acc 1)" if ip_already_used else ""))
            if ip_mode == IP_MODE_ADB:
                state, msg = check_adb_device()
                print(f"[ADB] {state}: {msg}")
            alias_index = max(1, getattr(cfg, "alias_start_index", 1))
            try:
                if ALIAS_STATE_FILE.exists():
                    alias_index = max(1, int(ALIAS_STATE_FILE.read_text(encoding="utf-8").strip()))
            except Exception:
                pass
            need_rotate = ip_already_used
            for i, (email, password) in enumerate(accounts, start=1):
                if self.stop_event.is_set():
                    break
                if ip_mode != IP_MODE_NONE and (need_rotate or (i > 1 and (i - 1) % rotate_every == 0)):
                    print(f"[ĐỔI IP] Trước acc {i}.")
                    if ip_mode == IP_MODE_MANUAL:
                        self.skip_ip_event.clear()
                        self.root.after(0, lambda: self.btn_skip_ip.config(state=tk.NORMAL))
                        self.root.after(
                            0,
                            lambda: self.lbl_manual_ip_status.config(
                                text="ĐANG CHỜ ĐỔI IP MỚI (bật/tắt máy bay trên ĐT)...", fg=THEME["red_soft"]
                            ),
                        )
                        ok, new_ip = wait_for_manual_ip_change(
                            used_ips,
                            log_cb=print,
                            status_cb=lambda text, color: self.root.after(
                                0, lambda t=text, c=color: self.lbl_manual_ip_status.config(text=t, fg=c)
                            ),
                            stop_event=self.stop_event,
                            skip_event=self.skip_ip_event,
                        )
                        self.root.after(0, lambda: self.btn_skip_ip.config(state=tk.DISABLED))
                        self.root.after(
                            0,
                            lambda: self.lbl_manual_ip_status.config(
                                text="Sẵn sàng chờ IP mới (bật/tắt máy bay trên ĐT khi được nhắc).",
                                fg=THEME["cyan"],
                            ),
                        )
                        if new_ip:
                            self._current_ip = new_ip
                            remember(new_ip)
                            self.root.after(0, lambda ip=new_ip: self._set_ip_label(ip))
                        if not ok or self.stop_event.is_set():
                            break
                    else:
                        rotated, old, new = rotate_android_4g_ip(
                            log_cb=print,
                            stop_event=self.stop_event,
                            wifi_ssid=str(self.user_cfg.get("hotspot_wifi_ssid") or "").strip(),
                        )
                        if (not rotated or not new or new in used_ips) and not self.stop_event.is_set():
                            ipv6_now = get_public_ipv6()
                            if ipv6_now:
                                print(
                                    f"[LỖI IPv6] Phát hiện IPv6 công khai ({ipv6_now}) đang bật — dừng phiên chạy để bảo vệ acc & tiền ViOTP."
                                )
                                break
                            print("[ĐỔI IP 4G] IP chưa đổi hoặc bị trùng IP đã dùng; đợi 4s rồi thử xoay lại...")
                            if not self.stop_event.wait(4.0):
                                rotated, old2, new2 = rotate_android_4g_ip(
                                    log_cb=print,
                                    stop_event=self.stop_event,
                                    wifi_ssid=str(self.user_cfg.get("hotspot_wifi_ssid") or "").strip(),
                                )
                                old = old2 or old
                                new = new2 or new
                        if (not new or new in used_ips) and not self.stop_event.is_set():
                            self._handle_manual_pause(
                                f"IP ({new or 'N/A'}) chưa đổi hoặc đã dùng trong phiên. Hãy bật/tắt máy bay lâu hơn (~10s) rồi bấm Tiếp tục."
                            )
                            fresh_ip = get_public_ip(timeout=6)
                            if fresh_ip:
                                new = fresh_ip
                        if new and new in used_ips:
                            print(f"[CẢNH BÁO] IP {new} vẫn trùng trong phiên này.")
                        self._current_ip = new or old or self._current_ip
                        remember(new)
                        self._safe_after(lambda ip=new or old: self._set_ip_label(ip))
                        if self.stop_event.is_set():
                            break
                    need_rotate = False
                alias = generate_gmail_alias(cfg.gmail_user, alias_index) if cfg.gmail_user else ""
                update_queue_csv_status(email, password, "RUNNING")
                self._ui(self._refresh_accounts_table)
                try:
                    result = runner.run_account(email, password, alias)
                    phone = str(result.get("phone", ""))
                    append_result_line("success", f"{email}|{password}|{phone}|{datetime.now().isoformat(timespec='seconds')}")
                    update_queue_csv_status(email, password, "DONE", phone=phone, alias_email=alias)
                    self._ui(self._refresh_accounts_table)
                    self.state_manager.upsert_account(
                        email,
                        password,
                        status="ActiveProxy",
                        detail="Đã chạy xong & đồng bộ Proxy" if proxy_enabled else "Đã chạy xong (tắt Proxy)",
                        phone=phone,
                        ip=self._current_ip,
                    )
                    count_ok += 1
                    alias_index += 1
                    self.root.after(0, lambda n=alias_index: self.var_alias_index.set(n))
                    try:
                        ALIAS_STATE_FILE.write_text(str(alias_index), encoding="utf-8")
                    except OSError:
                        pass
                    print(f"[XONG] {email} | {phone}")
                except RunStoppedError:
                    update_queue_csv_status(email, password, "PENDING")
                    self._ui(self._refresh_accounts_table)
                    print(f"[ĐÃ DỪNG] Giữ nguyên acc về Chờ chạy: {email}")
                    break
                except BrowserLaunchError as exc:
                    update_queue_csv_status(email, password, "PENDING")
                    self._ui(self._refresh_accounts_table)
                    print(f"[LỖI TRÌNH DUYỆT - GIỮ NGUYÊN ACC]: {exc}")
                    break
                except Exception as exc:
                    if self.stop_event.is_set():
                        update_queue_csv_status(email, password, "PENDING")
                        self._ui(self._refresh_accounts_table)
                        print(f"[ĐÃ DỪNG] Giữ nguyên acc về Chờ chạy: {email}")
                        break
                    short = str(exc).replace("\n", " ")[:180]
                    deactivated = "account_deactivated" in str(exc).lower()
                    append_result_line(
                        "deactivated" if deactivated else "error",
                        f"{email}|{password}|{short}|{datetime.now().isoformat(timespec='seconds')}",
                    )
                    update_queue_csv_status(
                        email, password, "DEACTIVATED" if deactivated else "ERROR", note=short
                    )
                    self._ui(self._refresh_accounts_table)
                    self.state_manager.upsert_account(
                        email,
                        password,
                        status="Deactivated" if deactivated else "Error",
                        detail=short,
                        ip=self._current_ip,
                    )
                    if deactivated:
                        count_deact += 1
                        need_rotate = True
                    else:
                        count_err += 1
                    print(f"[{'DEACTIVATED' if deactivated else 'LỖI'}] {email}: {short}")
                done += 1
                self._update_progress(done, len(accounts), count_ok, count_err, count_deact)
        except InsufficientBalanceError as exc:
            print(f"[CHẶN TIỀN] {exc}")
        except Exception as exc:
            print(f"[LỖI HỆ THỐNG] {exc}")
        finally:
            sys.stdout, sys.stderr = old_stdout, old_stderr
            self.is_running = False
            self._safe_after(self._finish_ui)

    def _log(self, text):
        self.log_queue.put(text + "\n")

    def _insert_colored_log(self, text: str):
        for line in text.splitlines(keepends=True):
            tag = None
            upper = line.upper()
            if any(k in upper for k in ("[LỖI", "[DEACTIVATED]", "[CHẶN TIỀN]")):
                tag = "err"
            elif any(k in upper for k in ("[CẢNH BÁO]", "[CẦN THAO TÁC TAY]")):
                tag = "warn"
            elif any(k in upper for k in ("[OK]", "[XONG]")):
                tag = "ok"
            elif any(k in upper for k in ("[IP]", "[ĐỔI IP", "[ADB", "[WIFI]")):
                tag = "info"
            elif "[ACC]" in upper:
                tag = "acc"
            if tag:
                self.txt_log.insert(tk.END, line, tag)
            else:
                self.txt_log.insert(tk.END, line)

    def _poll_logs(self):
        try:
            while True:
                fn = self._ui_queue.get_nowait()
                try:
                    fn()
                except Exception:
                    pass
        except queue.Empty:
            pass
        try:
            chunks = []
            while True:
                chunks.append(self.log_queue.get_nowait())
        except queue.Empty:
            pass
        if chunks:
            self.txt_log.config(state=tk.NORMAL)
            self._insert_colored_log("".join(chunks))
            self.txt_log.see(tk.END)
            self.txt_log.config(state=tk.DISABLED)
        self.root.after(120, self._poll_logs)

    def _finish_ui(self):
        reset_running_queue_records()
        self.btn_start.config(state=tk.NORMAL)
        self.btn_stop.config(state=tk.DISABLED)
        self.btn_continue.config(state=tk.DISABLED)
        self.spin_run_limit.config(state=tk.NORMAL)
        self._set_queue_buttons_state(tk.NORMAL)
        if self.var_viotp_key.get().strip():
            self.root.after(250, self.refresh_viotp_cost_async)
        self.cmb_ip_mode.config(state="readonly")
        self.btn_test_ip.config(state=tk.NORMAL)
        self.btn_skip_ip.config(state=tk.DISABLED)
        self._refresh_accounts_table()
        self._on_ip_mode_change()
        if self.stop_requested:
            self.lbl_banner.config(text="⏹ Đã dừng phiên chạy", fg=THEME["amber_soft"])
        else:
            self.lbl_banner.config(text="● Hoàn tất phiên chạy", fg=THEME["green_soft"])


def _enable_windows_dpi_awareness():
    if sys.platform == "win32":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


if __name__ == "__main__":
    _enable_windows_dpi_awareness()
    root = tk.Tk()
    app = AutoToolGUI(root)
    root.mainloop()
