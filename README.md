# OpenAI / Codex Auto Verifier Tool

Công cụ giao diện Dark Dashboard ([gui.py](gui.py)) hỗ trợ quản lý hàng đợi tài khoản Outlook/Hotmail, tự động verify OpenAI/ChatGPT qua Gmail IMAP + ViOTP SMS, xoay IP 4G qua Android ADB và đồng bộ OAuth vào EasyCLIProxyAPI.

👉 **Xem hướng dẫn chi tiết đầy đủ tại:** [HUONG_DAN_SU_DUNG.md](HUONG_DAN_SU_DUNG.md)

## Đường dẫn nhanh trong repo

- Giao diện & điều khiển chính: [gui.py](gui.py)
- Tự động trình duyệt & OAuth: [browser_runner.py](browser_runner.py)
- Xoay IP 4G / ADB / kiểm tra IPv6: [ip_rotator.py](ip_rotator.py)
- Quản lý cấu hình & hàng đợi: [config_manager.py](config_manager.py)
- Client ViOTP / Gmail IMAP / Proxy Gateway: [sms_client.py](sms_client.py), [imap_reader.py](imap_reader.py), [gateway_client.py](gateway_client.py)
- Mẫu biến môi trường & thư viện: [.env.example](.env.example), [requirements.txt](requirements.txt)
- Icon & build EXE: [assets/app_icon.ico](assets/app_icon.ico), [build_exe.bat](build_exe.bat)

## Chạy nhanh

```powershell
pip install -r requirements.txt
python gui.py
```

Hoặc đóng gói lại thành file `.exe` bằng [build_exe.bat](build_exe.bat) (sản phẩm xuất ra tại `dist\OpenAI_Codex_Auto_Verifier.exe`).
