import time
import requests


class SmsApiError(RuntimeError):
    pass


class InsufficientBalanceError(SmsApiError):
    pass


class RequestLimitExceededError(SmsApiError):
    pass


class SmsClient:
    def __init__(
        self,
        api_token,
        base_url="https://api.viotp.net",
        carrier="VINAPHONE",
        max_requests=0,
        session=None,
    ):
        self.base_url = base_url.rstrip("/")
        self.carrier = carrier
        self.max_requests = max_requests
        self.successful_requests = 0
        self.session = session or requests.Session()
        self.session.headers.update(
            {
                "Authorization": f"Bearer {api_token}",
                "Connection": "close",
            }
        )
        self._service_cache = {}

    def _request(self, method, path, **kwargs):
        method_upper = method.upper()
        is_get = method_upper == "GET"
        max_attempts = 4 if is_get else 3
        timeout = kwargs.pop("timeout", (20, 45))
        last_err = None

        for attempt in range(1, max_attempts + 1):
            try:
                r = self.session.request(
                    method_upper,
                    self.base_url + path,
                    timeout=timeout,
                    **kwargs,
                )
                if r.status_code in (429, 502, 503, 504) and is_get and attempt < max_attempts:
                    time.sleep(2 * attempt)
                    continue
                r.raise_for_status()
                data = r.json()
                if isinstance(data, dict) and data.get("success") is False:
                    raise SmsApiError(str(data))
                return data
            except requests.exceptions.ReadTimeout as e:
                # Với POST thuê SIM: tuyệt đối không gửi lại khi ReadTimeout để tránh trừ tiền 2 lần
                last_err = e
                if is_get and attempt < max_attempts:
                    wait_sec = 2 * attempt
                    print(f"  -> ViOTP phản hồi chậm (lần {attempt}/{max_attempts}), tự thử lại sau {wait_sec}s...")
                    time.sleep(wait_sec)
                    continue
                raise SmsApiError(f"ViOTP hết thời gian chờ phản hồi: {e}") from e
            except (
                requests.exceptions.ConnectTimeout,
                requests.exceptions.ConnectionError,
                requests.exceptions.ChunkedEncodingError,
            ) as e:
                # Lỗi đứt kết nối/chưa nối được tới server -> an toàn để thử lại cả GET lẫn POST
                last_err = e
                if attempt < max_attempts:
                    wait_sec = 2 * attempt
                    print(f"  -> Rớt kết nối tạm thời tới ViOTP (lần {attempt}/{max_attempts}), thử lại sau {wait_sec}s...")
                    time.sleep(wait_sec)
                    continue
                raise SmsApiError(
                    f"ViOTP không phản hồi sau {max_attempts} lần thử (mạng chậm hoặc server ViOTP lag): {e}"
                ) from e

        raise last_err

    def get_balance(self):
        data = self._request("GET", "/v1/balance")
        if isinstance(data, dict):
            return float(data.get("balance", data.get("data", {}).get("balance", 0)))
        return 0.0

    def get_service(self, keyword="openai"):
        key = keyword.lower().strip()
        if key in self._service_cache:
            return self._service_cache[key]

        data = self._request("GET", "/v1/services")
        if isinstance(data, list):
            services = data
        elif isinstance(data, dict):
            services = data.get("services", data.get("data", []))
            if isinstance(services, dict):
                services = services.get("services", [])
        else:
            services = []

        for item in services or []:
            name = str(item.get("name", item.get("serviceName", "")))
            if key in name.lower():
                result = {
                    "serviceId": item.get("serviceId", item.get("id")),
                    "price": float(item.get("price", 0)),
                    "name": name,
                }
                self._service_cache[key] = result
                return result
        raise SmsApiError(f"Không tìm thấy dịch vụ nào khớp từ khóa {keyword!r}")

    def check_budget(self, n, price):
        balance = self.get_balance()
        total_cost = n * price
        if balance < total_cost:
            raise InsufficientBalanceError(
                f"Không đủ tiền ViOTP: cần {total_cost:,.0f}đ, hiện có {balance:,.0f}đ (thiếu {total_cost - balance:,.0f}đ)"
            )
        return balance, total_cost

    def request_number(self, service_id):
        if self.max_requests < 1 or self.successful_requests >= self.max_requests:
            raise RequestLimitExceededError("Đã đạt giới hạn số lượng SIM được phép thuê trong phiên này")
        data = self._request(
            "POST",
            "/v1/rentals",
            json={"serviceId": service_id, "carriers": [self.carrier]},
            timeout=(20, 45),
        )
        rental = data.get("data", data) if isinstance(data, dict) else {}
        phone = str(rental.get("phoneLocal", "")).strip()
        if phone.startswith("0"):
            phone = phone[1:]
        if not rental.get("id") or not phone:
            raise SmsApiError(f"Phản hồi thuê SIM thiếu id hoặc phoneLocal: {data}")
        self.successful_requests += 1
        return {"id": rental["id"], "phoneLocal": phone, "balance": rental.get("balance")}

    def poll_otp(self, rental_id, poll_interval=5, timeout=240, stop_event=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if stop_event is not None and stop_event.is_set():
                return {"status": 2, "code": None}
            try:
                data = self._request("GET", f"/v1/rentals/{rental_id}", timeout=(15, 30))
                rental = data.get("data", data) if isinstance(data, dict) else {}
                status = int(rental.get("status") or 0)
                if status == 1:
                    return {"status": 1, "code": rental.get("code")}
                if status == 2:
                    return {"status": 2, "code": None}
            except SmsApiError as e:
                print(f"  -> Lỗi tạm thời khi lấy OTP từ ViOTP, sẽ thử lại: {e}")
            if stop_event is not None:
                if stop_event.wait(poll_interval):
                    return {"status": 2, "code": None}
            else:
                time.sleep(poll_interval)
        raise TimeoutError(f"Hết thời gian đợi OTP cho đơn thuê {rental_id}")
