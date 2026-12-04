from dataclasses import dataclass
import os
from dotenv import load_dotenv

load_dotenv()

def _int(name, default):
    try: return int(os.getenv(name, default))
    except ValueError: return default

@dataclass(frozen=True)
class AppConfig:
    accounts_file: str = os.getenv('ACCOUNTS_FILE', 'accounts.xlsx')
    gmail_user: str = os.getenv('GMAIL_USER', '')
    gmail_app_password: str = os.getenv('GMAIL_APP_PASSWORD', '')
    alias_start_index: int = _int('ALIAS_START_INDEX', 1)
    viotp_api_token: str = os.getenv('VIOTP_API_TOKEN', '')
    viotp_base_url: str = os.getenv('VIOTP_BASE_URL', 'https://api.viotp.net')
    viotp_service_keyword: str = os.getenv('VIOTP_SERVICE_KEYWORD', 'openai')
    viotp_carrier: str = os.getenv('VIOTP_CARRIER', 'VINAPHONE')
    cpa_base_url: str = os.getenv('CPA_BASE_URL', 'http://127.0.0.1:8317')
    cpa_management_key: str = os.getenv('CPA_MANAGEMENT_KEY', '')
    otp_poll_interval: int = _int('OTP_POLL_INTERVAL', 5)
    otp_timeout: int = _int('OTP_TIMEOUT', 180)
    imap_poll_interval: int = _int('IMAP_POLL_INTERVAL', 5)
    imap_timeout: int = _int('IMAP_TIMEOUT', 120)
