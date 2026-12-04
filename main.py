import argparse
import sys

from browser_runner import BrowserRunner
from config import AppConfig
from data_manager import DataManager, generate_gmail_alias
from gateway_client import GatewayClient
from imap_reader import ImapOtpReader
from sms_client import InsufficientBalanceError, SmsClient


def run_dry_check(cfg: AppConfig):
    print("=== DRY-RUN: KIỂM TRA KẾT NỐI (KHÔNG TRỪ TIỀN) ===")

    try:
        dm = DataManager(cfg.accounts_file)
        pending = dm.get_pending_accounts(5)
        print(f"[OK] File acc ({cfg.accounts_file}): tìm thấy {len(pending)}+ acc chưa DONE.")
    except Exception as e:
        print(f"[LỖI] File acc: {e}")

    imap = ImapOtpReader(cfg.gmail_user, cfg.gmail_app_password)
    ok, msg = imap.check_connection()
    print(f"[{'OK' if ok else 'LỖI'}] Gmail IMAP: {msg}")

    try:
        sms = SmsClient(cfg.viotp_api_token, cfg.viotp_base_url, cfg.viotp_carrier, max_requests=0)
        bal = sms.get_balance()
        svc = sms.get_service(cfg.viotp_service_keyword)
        print(f"[OK] ViOTP: Ví còn {bal:,.0f}đ | Dịch vụ: {svc['name']} (ID: {svc['serviceId']}, Giá: {svc['price']:,.0f}đ)")
    except Exception as e:
        print(f"[LỖI] ViOTP: {e}")

    gw = GatewayClient(cfg.cpa_base_url, cfg.cpa_management_key)
    ok, msg = gw.check_connection()
    print(f"[{'OK' if ok else 'LỖI'}] EasyCLIProxyAPI ({cfg.cpa_base_url}): {msg}")


def main():
    parser = argparse.ArgumentParser(description="Auto Verify OpenAI/Codex & Sync EasyCLIProxyAPI")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra kết nối, không chạy trình duyệt/thuê SIM")
    args = parser.parse_args()

    cfg = AppConfig()
    if args.dry_run:
        run_dry_check(cfg)
        return

    dm = DataManager(cfg.accounts_file)
    try:
        n = int(input("Nhập số lượng acc chưa ver muốn chạy: ").strip())
        if n <= 0:
            print("Số lượng phải lớn hơn 0.")
            return
    except ValueError:
        print("Vui lòng nhập số nguyên.")
        return

    pending = dm.get_pending_accounts(n)
    if not pending:
        print("Không còn acc nào chưa DONE trong file.")
        return
    if len(pending) < n:
        print(f"Chỉ còn {len(pending)} acc chưa DONE. Sẽ chạy {len(pending)} acc.")
        n = len(pending)

    sms = SmsClient(cfg.viotp_api_token, cfg.viotp_base_url, cfg.viotp_carrier, max_requests=n)
    svc = sms.get_service(cfg.viotp_service_keyword)
    try:
        bal, total_cost = sms.check_budget(n, svc["price"])
    except InsufficientBalanceError as e:
        print(f"[CHẶN TIỀN] {e}")
        sys.exit(1)

    print(f"[OK] Đủ tiền: {n} acc x {svc['price']:,.0f}đ = {total_cost:,.0f}đ (Ví hiện tại: {bal:,.0f}đ)")

    imap = ImapOtpReader(cfg.gmail_user, cfg.gmail_app_password)
    gw = GatewayClient(cfg.cpa_base_url, cfg.cpa_management_key)
    runner = BrowserRunner(cfg, imap, sms, gw, svc["serviceId"])

    alias_idx = cfg.alias_start_index
    for i, (row_idx, acc) in enumerate(pending, start=1):
        email = str(acc["email"]).strip()
        password = str(acc["password"]).strip()
        alias_email = generate_gmail_alias(cfg.gmail_user, alias_idx)
        print(f"\n================ ACC {i}/{n}: {email} ================")

        try:
            res = runner.run_account(email, password, alias_email)
            dm.update_account(row_idx, status="DONE", alias_email=alias_email, phone=res["phone"])
            print(f"[XONG] Đã cập nhật Excel: {email} -> DONE (SĐT: {res['phone']})")
        except Exception as e:
            print(f"[LỖI ACC {email}]: {e}")
            dm.update_account(row_idx, status=f"ERROR: {str(e)[:80]}", alias_email=alias_email)
        finally:
            alias_idx += 1


if __name__ == "__main__":
    main()
