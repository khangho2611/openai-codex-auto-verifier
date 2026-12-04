# OpenAI / Codex Auto Verifier Tool

> **Người dùng cuối không cần cài Python hay mở đống file `.py` trong repo này** — chỉ cần tải **1 file `.exe` duy nhất** bên dưới về máy Windows là chạy ngay.

---

## ⬇️ Tải về & Chạy ngay (Dành cho người dùng)

- **Tải trực ti��p file `.exe` (v1.0.0):**  
  👉 [**OpenAI_Codex_Auto_Verifier.exe**](https://github.com/khangho2611/openai-codex-auto-verifier/releases/download/v1.0.0/OpenAI_Codex_Auto_Verifier.exe)
- **Hoặc xem tất cả phiên bản tại trang Releases:**  
  👉 [**GitHub Releases (Bản mới nhất)**](https://github.com/khangho2611/openai-codex-auto-verifier/releases/latest)

### Cách dùng nhanh trong 3 bước
1. Tạo 1 thư mục riêng (ví dụ `D:\OpenAI_Verifier\`) rồi chép file `OpenAI_Codex_Auto_Verifier.exe` vừa tải vào đó.
2. Nháy đúp chạy file `.exe` (máy chỉ cần có **Microsoft Edge** hoặc **Google Chrome** sẵn trên Windows).
3. Mở tab **`⚙ Cài đặt & Hướng dẫn Setup`** ngay trên phần mềm để điền Gmail App Password + ViOTP Key, sau đó xem chi tiết từng bước tại:  
   📘 [**HUONG_DAN_SU_DUNG.md (Hướng dẫn chi tiết từ A–Z)**](HUONG_DAN_SU_DUNG.md)

---

<details>
<summary>🛠 Dành cho lập trình viên / Tự build lại file .exe (mở rộng để xem danh sách file mã nguồn)</summary>

| Thành phần | Đường dẫn | Chức năng |
| :--- | :--- | :--- |
| Giao diện chính | [gui.py](gui.py) | Dashboard chạy tool & màn hình Cài đặt |
| Tự động trình duyệt | [browser_runner.py](browser_runner.py) | Login Outlook, nhận OTP, thuê SIM, lấy OAuth |
| Xoay IP 4G / ADB / IPv6 | [ip_rotator.py](ip_rotator.py) | Kiểm tra IPv6, cài ADB & đổi IP 4G |
| Cấu hình & hàng đợi | [config_manager.py](config_manager.py) | Đọc/ghi `config.json` & `output/accounts_queue.csv` |
| Client API | [sms_client.py](sms_client.py), [imap_reader.py](imap_reader.py), [gateway_client.py](gateway_client.py) | ViOTP SMS, Gmail IMAP, EasyCLIProxyAPI |
| Trạng thái & Excel | [state_manager.py](state_manager.py), [excel_reporter.py](excel_reporter.py) | Theo dõi trạng thái & xuất báo cáo `.xlsx` |
| Mẫu `.env` & thư viện | [.env.example](.env.example), [requirements.txt](requirements.txt) | Biến môi trường mẫu & dependencies |
| Đóng gói EXE & Icon | [build_exe.bat](build_exe.bat), [assets/app_icon.ico](assets/app_icon.ico) | Script PyInstaller xuất ra `dist\OpenAI_Codex_Auto_Verifier.exe` |

```powershell
pip install -r requirements.txt
.\build_exe.bat
```

</details>
