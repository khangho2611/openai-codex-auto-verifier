# Hướng dẫn sử dụng OpenAI / Codex Auto Verifier

Công cụ tự động đăng nhập Outlook/Hotmail, đăng ký/xác minh tài khoản OpenAI/ChatGPT qua **Gmail IMAP Alias** + **ViOTP SMS**, xoay IP bằng **Android 4G (ADB)** hoặc thủ công, và đồng bộ OAuth lên **EasyCLIProxyAPI**.

---

## Mục lục nhanh & Đường dẫn tệp trong dự án

| Thành phần | Đường dẫn | Vai trò |
| :--- | :--- | :--- |
| Giao diện chính (GUI) | [gui.py](gui.py) | Bảng điều khiển chạy tool, quản lý hàng đợi & tab Cài đặt |
| Luồng tự động trình duyệt | [browser_runner.py](browser_runner.py) | Tự login Outlook, nhận OTP, thuê SIM ViOTP, bắt callback OAuth |
| Xoay IP 4G & ADB | [ip_rotator.py](ip_rotator.py) | Kiểm tra IPv4/IPv6, cài ADB cục bộ, bật/tắt máy bay & 4G |
| Quản lý cấu hình & hàng đợi | [config_manager.py](config_manager.py) | Lưu `config.json`, đọc `.txt/.csv/.xlsx`, quản lý `output/accounts_queue.csv` |
| Đọc OTP Gmail IMAP | [imap_reader.py](imap_reader.py) | Quét hộp thư Gmail bằng App Password để lấy mã Microsoft |
| Thuê SIM ViOTP | [sms_client.py](sms_client.py) | Kiểm tra số dư, giá dịch vụ OpenAI và nhận OTP SMS |
| Đồng bộ EasyCLIProxyAPI | [gateway_client.py](gateway_client.py) | Lấy OAuth URL, kiểm tra trạng thái & đẩy callback |
| Quản lý trạng thái & Excel | [state_manager.py](state_manager.py) & [excel_reporter.py](excel_reporter.py) | Lưu trạng thái JSON và xuất báo cáo Excel |
| Mẫu biến môi trường | [.env.example](.env.example) | Mẫu file `.env` (tùy chọn) |
| Thư viện Python | [requirements.txt](requirements.txt) | Danh sách thư viện cần cài khi chạy từ source |
| Icon ứng dụng | [assets/app_icon.ico](assets/app_icon.ico) | Icon nhúng vào cửa sổ & file `.exe` |
| Script đóng gói EXE | [build_exe.bat](build_exe.bat) | Lệnh PyInstaller build ra file `.exe` độc lập |

---

## 1. Cách chạy nhanh (bằng file `.exe` hoặc Python)

### Cách A: Chạy từ file `.exe` (khuyên dùng cho người dùng cuối — không cần biết Python)
1. **Tải file `.exe` mới nhất tại:** [**OpenAI_Codex_Auto_Verifier.exe (GitHub Releases)**](https://github.com/khangho2611/openai-codex-auto-verifier/releases/latest) *(hoặc bản local `dist\OpenAI_Codex_Auto_Verifier.exe`)*.
2. Đặt file `OpenAI_Codex_Auto_Verifier.exe` vào **một thư mục riêng** (ví dụ `D:\OpenAI_Verifier\`) vì app sẽ tự tạo `config.json`, `alias_state.txt`, `platform-tools\` và thư mục `output\` ngay cạnh file `.exe` (xem logic tại [config_manager.py](config_manager.py#L10-L18)).
3. Đảm bảo máy có **Microsoft Edge** hoặc **Google Chrome** (tool tự ưu tiên Edge/Chrome sẵn có trên Windows theo [browser_runner.py](browser_runner.py#L520-L548)).
4. Nháy đúp mở `OpenAI_Codex_Auto_Verifier.exe`.

### Cách B: Chạy từ mã nguồn Python
1. Cài Python 3.11+ trên Windows.
2. Cài thư viện từ [requirements.txt](requirements.txt):
   ```powershell
   pip install -r requirements.txt
   ```
3. Mở giao diện từ [gui.py](gui.py):
   ```powershell
   python gui.py
   ```
   *(Hoặc chạy bản CLI khô không giao diện qua [main.py](main.py) bằng lệnh `python main.py --dry-run`.)*

---

## 2. Thiết lập cấu hình lần đầu (Tab `⚙ Cài đặt & Hướng dẫn Setup`)

Mở app và chuyển sang tab **`⚙ Cài đặt & Hướng dẫn Setup`** (được định nghĩa trong [gui.py](gui.py#L1147-L1656)), điền lần lượt **4 bước**:

### Bước 1 — Gmail & IMAP *(Bắt buộc)*
Dùng 1 Gmail chính để tự sinh nhiều địa chỉ phụ (chèn dấu chấm tự động qua `generate_gmail_alias` tại [data_manager.py](data_manager.py#L17-L30)) nhận mã bảo mật Microsoft.
1. Vào Tài khoản Google → **Bảo mật** → bật **Xác minh 2 bước (2-Step Verification)**.
2. Vào **Mật khẩu ứng dụng (App passwords)** → tạo mới → copy chuỗi **16 ký tự**.
3. Điền **Gmail chính** và **App Password (16 ký tự)** vào app *(không dùng mật khẩu đăng nhập Gmail thông thường)*.
4. Bấm **🔌 Test kết nối IMAP** — hiện `✔ Kết nối OK` là đạt.

### Bước 2 — ViOTP API *(Bắt buộc)*
1. Đăng nhập `viotp.com` và nạp số dư.
2. Copy **API Token** trong mục tài khoản/API của ViOTP, dán vào ô **ViOTP API Token**.
3. Bấm **💰 Kiểm tra số dư** — app sẽ tự lấy giá dịch vụ OpenAI và cảnh báo nếu ví không đủ tiền trước khi chạy (xem [sms_client.py](sms_client.py#L122-L129)).

### Bước 3 — EasyCLIProxyAPI *(Tùy chọn)*
Nếu bạn muốn tự động nạp token Codex vào proxy sau khi verify xong:
1. Chạy server **EasyCLIProxyAPI** (mặc định `http://127.0.0.1:8317`).
2. Tick **`Tự động đồng bộ OAuth lên EasyCLIProxyAPI sau khi verify`**.
3. Nhập **Proxy URL** và **Proxy Key / Token** (nếu server có cài key), rồi bấm **🌐 Test kết nối Proxy**.
4. Nếu chỉ cần verify acc OpenAI mà không đồng bộ proxy, bỏ tick mục này.

### Bước 4 — Mạng, Tắt IPv6 & Điện thoại Android (ADB) *(Quan trọng chống khóa acc)*
- **BẮT BUỘC tắt Cloudflare WARP / VPN và tắt IPv6** trên card mạng Windows trước khi bấm chạy (nếu phát hiện IPv6 công khai đang bật, app sẽ tự chặn để tránh lộ IP thật và tránh lỗi OAuth `code_exchange_failed` — xem kiểm tra tại [ip_rotator.py](ip_rotator.py#L119-L127) và [gui.py](gui.py#L2369-L2380)).
- **Nên giữ `Đổi sau mỗi 1 acc`** để mỗi tài khoản mới đi trên một IP 4G riêng.
- **Nếu dùng `Tự xoay 4G (ADB)` với điện thoại Android bất kỳ** (xem [ip_rotator.py](ip_rotator.py#L89-L105) và [ip_rotator.py](ip_rotator.py#L312-L370)):
  1. Bật **Tùy chọn nhà phát triển** → bật **Gỡ lỗi USB (USB Debugging)** và cắm cáp vào PC (chọn *Luôn cho phép từ máy tính này*).
  2. Nếu dùng **Xiaomi / Redmi / POCO**: bật thêm **`USB debugging (Security settings)`** trong Tùy chọn nhà phát triển. Nếu dùng **Oppo / Realme**: bật thêm **`Disable permission monitoring`**.
  3. **Chỉ cắm 1 điện thoại Android mỗi lần chạy.**
  4. Khuyên dùng **USB Tethering** (chia sẻ mạng qua cáp USB) và **để trống ô `Wi-Fi 4G (SSID)`** để tránh rớt Wi-Fi Hotspot khi máy bay bật/tắt. Nếu phát Hotspot Wi-Fi, chọn đúng tên Wi-Fi trong ô `Wi-Fi 4G (SSID)`.
  5. Nếu chưa có `adb.exe`, bấm nút **Cài ADB** trên giao diện để tool tự tải vào thư mục `platform-tools\`, sau đó bấm **Kiểm tra ĐT & IP** → **Test đổi IP 4G**.

Bấm **⚡ Kiểm tra tất cả kết nối** → thấy cả 4 ô trạng thái báo xanh → bấm **💾 Lưu cài đặt**.

---

## 3. Quy trình chạy hàng ngày (Tab `🖥 Bảng điều khiển`)

1. **Nạp danh sách tài khoản:** bấm **+ Dán danh sách** (hỗ trợ `email|pass`, `email|pass|token|client_id`, CSV/Excel) hoặc **📂 Nạp file (.txt/.csv/.xlsx)**.
2. **Đặt `Số acc chạy`:** nhập số lượng muốn chạy trong đợt (ví dụ `2` hoặc `3` để test ổn định trước; `0` = chạy tất cả acc `Chờ chạy`).
3. Bấm **▶ Bắt đầu chạy** → kiểm tra lại số acc, chi phí dự kiến ViOTP và chế độ đổi IP trên hộp thoại xác nhận → chọn **Yes**.
4. Nếu gặp Captcha/Cloudflare cần xử lý tay, app kêu bíp và dừng; bạn xử lý xong trên trình duyệt rồi bấm **⚡ Tiếp tục (sau Captcha)**.
5. Kết quả được tự động lưu vào thư mục `output/`:
   - `output/accounts_queue.csv`: hàng đợi và trạng thái từng acc (`Chờ chạy`, `Đang chạy`, `Thành công`, `Lỗi`, `Deactivated`).
   - `output/success.txt`, `output/error.txt`, `output/deactivated.txt`: log phân loại theo kết quả.
   - `output/accounts_report.xlsx`: báo cáo Excel chi tiết (bấm **📊 Xuất Excel** hoặc **📂 Mở Output** để xem nhanh).
   - `output/used_ips.txt`: danh sách 15 IPv4 gần nhất đã dùng để tránh chạy trùng IP giữa các phiên.

---

## 4. Hướng dẫn tự đóng gói lại thành `.exe`

Khi chỉnh sửa code xong và muốn build lại `OpenAI_Codex_Auto_Verifier.exe` kèm icon [assets/app_icon.ico](assets/app_icon.ico):

1. Cài PyInstaller (nếu chưa có):
   ```powershell
   pip install pyinstaller
   ```
2. Chạy script đóng gói [build_exe.bat](build_exe.bat):
   ```powershell
   .\build_exe.bat
   ```
3. File thành phẩm nằm tại `dist\OpenAI_Codex_Auto_Verifier.exe`.  
   *(Lưu ý: khi gửi cho người khác, **chỉ gửi file `.exe`**, không gửi kèm `config.json`, `.env`, `output\` hay file `.xlsx` chứa tài khoản/key cá nhân của bạn.)*
