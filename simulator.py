import base64
import copy
import hashlib
import hmac
import json
import logging
import os
import random
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple, Union
from urllib.parse import parse_qs, urlparse

try:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
except ImportError:
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from socketserver import ThreadingMixIn

    class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):
        daemon_threads = True


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE_NAME = "ime_simulator_config.json"
CONFIG_FILE_PATH = os.getenv("IME_SIM_CONFIG_PATH", os.path.join(BASE_DIR, CONFIG_FILE_NAME))

AGENT_ID = "70522211"
AUTH_SUBSCRIPTION_KEY = "138287a95f794818b7e72a1aad3622b3"
ORDERS_SUBSCRIPTION_KEY = "8df13df1d94a41cbb470c54540e1fffd"
CLIENT_SECRET = "Jk@1f!T6c8*2k)"
OPERATIONAL_COUNTRY = "PK"
API_VERSION = "v1"
TOKEN_EXPIRY_SECONDS = 36000
DEFAULT_PORT = 9012
MAX_DOWNLOAD_BATCH = 100
DEFAULT_SETTINGS = {
    "port": DEFAULT_PORT,
    "download_batch_size": MAX_DOWNLOAD_BATCH,
    "max_non_empty_download_calls": 4,
    "download_delay_ms": 0,
    "status_delay_ms": 0,
    "confirm_api_failed": False,
    "use_cancel_response_imd_account": False,
    "log_dir": "logs",
    "token_signing_key": "",
    "last_order_no": "",
    "last_pin_no": "",
}

REJECT_CODES = {
    "1007": "Possible duplicate or recent transaction detected.",
    "1008": "Test transaction.",
    "1011": "Funding failed and was reverted.",
    "1012": "Funding failed and was rejected.",
    "1014": "Funding failed due to potential fraud.",
    "1017": "Beneficiary account is incorrect or cannot be located.",
    "1018": "Amount exceeds the maximum authorized amount.",
    "1020": "The account of the beneficiary is closed, inactive, or blocked therefore funds cannot be delivered.",
    "1021": "Currency is not supported or does not match the payout route.",
    "1028": "Transfer amount does not match route requirements and needs to be changed.",
    "1033": "Beneficiary has not validated the account.",
    "1051": "Beneficiary account maximum balance has been reached.",
    "1052": "Beneficiary account wallet balance limit has been reached.",
}

TOKENS: Dict[str, Dict[str, Any]] = {}
ORDERS_LOCK = threading.Lock()
DOWNLOAD_SEQUENCE_BY_AGENT: Dict[str, int] = {}
ORDER_SERIAL = 0
RANDOM = random.SystemRandom()
LOGGER = logging.getLogger("ime-simulator")

FIRST_NAMES = ["Aisha", "Bilal", "Fatima", "Hamza", "Hina", "Kashif", "Mariam", "Omar", "Sana", "Usman"]
LAST_NAMES = ["Ahmed", "Ali", "Farooq", "Hussain", "Iqbal", "Khan", "Malik", "Raza", "Shaikh", "Yousaf"]
SENDER_COUNTRIES = ["MV", "US", "GB", "AE", "SA"]
SENDER_NATIONALITIES = ["MV", "US", "GB", "PK", "IN"]
CITIES = [("Karachi", "SD"), ("Lahore", "PB"), ("Rawalpindi", "PB"), ("Peshawar", "KP"), ("Quetta", "BA"), ("Muzaffarabad", "JK")]
BANKS = [
    ("36211", "BANKISLAMI PAKISTAN", "MEZN"),
    ("10001", "HABIB BANK LIMITED", "HABB"),
    ("20002", "JS BANK", "JSBL"),
    ("30003", "MEEZAN BANK", "MEZN"),
    ("40004", "ALLIED BANK", "ABPA"),
]
WALLET_PROVIDERS = ["DemoWallet", "JazzCash", "Easypaisa", "UPaisa"]
BENEFICIARY_ACCOUNT_IMD_SEQUENCE = [
    {"account_no": "PK66CRSM0000003012727839", "imd": "998932"},
    {"account_no": "PK86HUGO0000004026684793", "imd": "998890"},
    {"account_no": "PK54BKIP0100639357100201", "imd": "639357"},
    {"account_no": "PK04BKIP0102700659510201", "imd": "639357"},
]

CANCEL_RESPONSE_ACCOUNT_IMD_SEQUENCE = [
    {"account_no": "287160686", "imd": "627271"},
    {"account_no": "PK95ABPA0010089268370010", "imd": "589430"},
    {"account_no": "9930177140101693", "imd": "627408"},
    {"account_no": "03004787587", "imd": "639390"},
]


def load_settings() -> Dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    if os.path.exists(CONFIG_FILE_PATH):
        with open(CONFIG_FILE_PATH, "r", encoding="utf-8") as config_file:
            loaded = json.load(config_file)
        if isinstance(loaded, dict):
            settings.update(loaded)
    return settings


def get_int_setting(settings: Dict[str, Any], key: str, env_name: str, default: int) -> int:
    raw_value = os.getenv(env_name)
    if raw_value is None:
        raw_value = settings.get(key, default)
    return int(raw_value)


def get_bool_setting(settings: Dict[str, Any], key: str, env_name: str, default: bool) -> bool:
    raw_value = os.getenv(env_name)
    if raw_value is None:
        raw_value = settings.get(key, default)
    if isinstance(raw_value, bool):
        return raw_value
    normalized = str(raw_value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(f"{key} must be a boolean value.")


def serial_from_order_no(order_no: Optional[str]) -> int:
    if not order_no or len(order_no) < 13:
        return 0
    prefix = order_no[:2]
    try:
        numeric = int(order_no[2:])
    except ValueError:
        return 0

    offset_by_prefix = {
        "HD": 12000000000,
        "MW": 12000000000,
        "MV": 12100000000,
    }
    offset = offset_by_prefix.get(prefix)
    if offset is None:
        return 0
    serial = numeric - offset
    return serial if serial > 0 else 0


def serial_from_pin(pin_no: Optional[str]) -> int:
    if not pin_no:
        return 0
    try:
        pin = int(pin_no)
    except ValueError:
        return 0
    serial = pin - 12000000000
    return serial if serial > 0 else 0


def initial_order_serial(settings: Dict[str, Any]) -> int:
    env_order_no = os.getenv("IME_SIM_LAST_ORDER_NO")
    env_pin_no = os.getenv("IME_SIM_LAST_PIN_NO")
    configured_order_no = env_order_no if env_order_no is not None else str(settings.get("last_order_no", ""))
    configured_pin_no = env_pin_no if env_pin_no is not None else str(settings.get("last_pin_no", ""))
    order_serial = serial_from_order_no(configured_order_no)
    pin_serial = serial_from_pin(configured_pin_no)
    return max(order_serial, pin_serial, 0)


SETTINGS = load_settings()
SIM_BATCH_SIZE = max(1, min(get_int_setting(SETTINGS, "download_batch_size", "IME_SIM_DOWNLOAD_BATCH_SIZE", MAX_DOWNLOAD_BATCH), MAX_DOWNLOAD_BATCH))
MAX_NON_EMPTY_DOWNLOAD_CALLS = max(0, get_int_setting(SETTINGS, "max_non_empty_download_calls", "IME_SIM_MAX_NON_EMPTY_DOWNLOAD_CALLS", 4))
DOWNLOAD_DELAY_MS = max(0, get_int_setting(SETTINGS, "download_delay_ms", "IME_SIM_DOWNLOAD_DELAY_MS", 0))
STATUS_DELAY_MS = max(0, get_int_setting(SETTINGS, "status_delay_ms", "IME_SIM_STATUS_DELAY_MS", 0))
CONFIRM_API_FAILED = get_bool_setting(SETTINGS, "confirm_api_failed", "IME_SIM_CONFIRM_API_FAILED", False)
CANCEL_RESPONSE_USE_CUSTOM_IMD_ACCOUNT = get_bool_setting(
    SETTINGS,
    "use_cancel_response_imd_account",
    "IME_SIM_USE_CANCEL_RESPONSE_IMD_ACCOUNT",
    False,
)
SERVER_PORT = max(1, get_int_setting(SETTINGS, "port", "IME_SIM_PORT", DEFAULT_PORT))
LOG_DIR_SETTING = os.getenv("IME_SIM_LOG_DIR", str(SETTINGS.get("log_dir", "logs")))
LOG_BASE_DIR = LOG_DIR_SETTING if os.path.isabs(LOG_DIR_SETTING) else os.path.join(BASE_DIR, LOG_DIR_SETTING)
TOKEN_SIGNING_KEY = os.getenv("IME_SIM_TOKEN_SIGNING_KEY", str(SETTINGS.get("token_signing_key") or CLIENT_SECRET))
ORDER_SERIAL = initial_order_serial(SETTINGS)


def get_log_file_path() -> str:
    dated_folder = datetime.now().strftime("%Y-%m-%d")
    os.makedirs(LOG_BASE_DIR, exist_ok=True)
    return os.path.join(LOG_BASE_DIR, "simulator-{}.log".format(dated_folder))


def configure_logging() -> None:
    while LOGGER.handlers:
        handler = LOGGER.handlers.pop()
        handler.close()
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(get_log_file_path(), mode="a", encoding="utf-8")
    file_handler.setFormatter(formatter)
    LOGGER.addHandler(console_handler)
    LOGGER.addHandler(file_handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False


def token_padding(value: str) -> str:
    return value + ("=" * ((4 - len(value) % 4) % 4))


def sign_token_payload(payload: str) -> str:
    return hmac.new(TOKEN_SIGNING_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def build_signed_token(agent_id: str, expires_at: float, token_kind: str) -> str:
    nonce = secrets.token_urlsafe(12)
    payload = f"{agent_id}|{int(expires_at)}|{token_kind}|{nonce}"
    signature = sign_token_payload(payload)
    raw_value = f"{payload}|{signature}"
    return base64.urlsafe_b64encode(raw_value.encode("utf-8")).decode("utf-8").rstrip("=")


def parse_signed_token(token: str) -> Optional[Dict[str, Any]]:
    try:
        decoded = base64.urlsafe_b64decode(token_padding(token)).decode("utf-8")
    except Exception:
        return None

    parts = decoded.split("|")
    if len(parts) != 5:
        return None

    agent_id, expires_at_raw, token_kind, nonce, signature = parts
    payload = f"{agent_id}|{expires_at_raw}|{token_kind}|{nonce}"
    expected_signature = sign_token_payload(payload)
    if not hmac.compare_digest(signature, expected_signature):
        return None

    try:
        expires_at = int(expires_at_raw)
    except ValueError:
        return None

    return {
        "agent_id": agent_id,
        "expires_at": expires_at,
        "token_kind": token_kind,
    }


def next_order_serial() -> int:
    global ORDER_SERIAL
    ORDER_SERIAL += 1
    return ORDER_SERIAL


def build_unique_pin(serial: int) -> str:
    return str(12000000000 + serial)


def mask_authorization(value: Optional[str]) -> Optional[str]:
    if not value:
        return value
    if len(value) <= 12:
        return "***"
    return f"{value[:6]}...{value[-4:]}"


def apply_delay(delay_ms: int) -> None:
    if delay_ms > 0:
        time.sleep(delay_ms / 1000)


def compact_json(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


def pick_name() -> Tuple[str, str]:
    return RANDOM.choice(FIRST_NAMES), RANDOM.choice(LAST_NAMES)


def random_birth_date(start_year: int = 1970, end_year: int = 2002) -> str:
    year = RANDOM.randint(start_year, end_year)
    month = RANDOM.randint(1, 12)
    day = RANDOM.randint(1, 28)
    return f"{year:04d}{month:02d}{day:02d}"


def random_amount(minimum: int, maximum: int) -> str:
    whole = RANDOM.randint(minimum, maximum)
    cents = RANDOM.randint(0, 99)
    return f"{whole}.{cents:02d}"


def random_pk_phone() -> str:
    return f"92-3{RANDOM.randint(0, 4)}{RANDOM.randint(10000000, 99999999)}"


def random_address(city: str) -> str:
    return f"House {RANDOM.randint(1, 999)}, Street {RANDOM.randint(1, 40)}, {city}"


def random_iban(bank_code: str) -> str:
    return f"PK{RANDOM.randint(10, 99)}{bank_code}{RANDOM.randint(10**16, (10**17) - 1)}"


def random_cnic() -> str:
    return f"{RANDOM.randint(10000, 99999)}-{RANDOM.randint(1000000, 9999999)}-{RANDOM.randint(1, 9)}"


def random_passport(prefix: str = "P") -> str:
    return f"{prefix}{RANDOM.randint(1000000, 9999999)}"


def build_random_sender(order_no: str) -> Dict[str, Any]:
    first_name, last_name = pick_name()
    nationality = RANDOM.choice(SENDER_NATIONALITIES)
    country = RANDOM.choice(SENDER_COUNTRIES)
    return {
        "RiaInformation": {"CustID": f"C{order_no[-6:]}", "CustTypeID": "10"},
        "PersonalInformation": {
            "CustFirstName": first_name,
            "CustMiddleName": None,
            "CustLastName": last_name,
            "CustLastName2": None,
            "CustCountryOfBirth": None,
            "CustNationality": nationality,
            "CustDateOfBirth": random_birth_date(1968, 1998),
            "CustOccupation": None,
            "CustSourceOfFunds": None,
            "CustBeneRelationship": RANDOM.choice(["Family", "Friend", "Other"]),
        },
        "IdentityDocument": {
            "CustID1Type": "Passport",
            "CustID1No": random_passport("S"),
            "CustID1IssuedBy": country,
            "CustID1IssuedByState": None,
            "CustID1IssuedByCountry": country,
            "CustID1IssuedDate": "20240101",
            "CustID1ExpirationDate": "20290101",
        },
    }


def build_random_beneficiary(order_no: str) -> Dict[str, Any]:
    first_name, last_name = pick_name()
    city, state = RANDOM.choice(CITIES)
    return {
        "RiaInformation": {
            "RiaBeneID": f"B{order_no[-6:]}",
            "BeneTypeID": "10",
            "BeneQuestion": None,
            "BeneAnswer": None,
        },
        "PersonalInformation": {
            "BeneFirstName": first_name,
            "BeneMiddleName": None,
            "BeneLastName": last_name,
            "BeneLastName2": None,
            "BeneNationality": "PK",
            "BeneDateOfBirth": random_birth_date(1975, 2004),
            "BeneFatherName": None,
            "BeneMotherName": None,
        },
        "IdentityDocument": {"BeneIDNo": random_cnic(), "BeneIDType": "CNIC"},
        "Residence": {
            "BeneAddress": random_address(city),
            "BeneCity": city,
            "BeneState": state,
            "BeneZipCode": None,
            "BeneCountry": "PK",
        },
        "ContactDetails": {
            "BenePhoneNo": random_pk_phone(),
            "BeneCellNo": None,
            "BeneEmailAddress": None,
            "BeneMessage": None,
        },
    }


def build_random_bank_order(serial: int) -> Dict[str, Any]:
    order_no = f"MV{12100000000 + serial:011d}"
    pin = build_unique_pin(serial)
    amount = random_amount(250, 25000)
    bene_amount = amount
    current_date, current_time = utc_now_compact()
    bank_id, bank_name, bank_code = RANDOM.choice(BANKS)
    sender = build_random_sender(order_no)
    beneficiary = build_random_beneficiary(order_no)
    beneficiary["BankAccount"] = {
        "BankAccountCountry": "PK",
        "BankAccountType": None,
        "BankAccountNo": random_iban(bank_code),
        "Valuetype": "Same Day",
        "BankRoutingCode": None,
        "BankRoutingType": None,
        "BIC_SWIFT": None,
        "UnitaryType": "IBAN",
    }
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": current_date,
            "OrderTime": current_time,
            "OrderNo": order_no,
            "PIN": pin,
            "CountryFrom": RANDOM.choice(SENDER_COUNTRIES),
            "CountryTo": "PK",
            "DeliveryMethod": "2",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": amount,
            "CommissionCurrency": "PKR",
            "CommissionAmount": "100.00",
            "CustChargeCurrency": "USD",
            "CustChargeAmount": random_amount(2, 10),
            "BeneCurrency": "PKR",
            "BeneAmount": bene_amount,
        },
        "Customer": sender,
        "SendingPartner": {
            "SendingCorrespBranchNo": f"{RANDOM.randint(1, 999):03d}",
            "SendingCorrespID": f"99{RANDOM.randint(100000, 999999)}",
            "SendingCorrespName": "Dynamic Ria Sender",
            "SendingCorrespSequenceID": str(1700 + serial),
        },
        "Beneficiary": beneficiary,
        "PayoutPartner": {
            "PayingCorrespName": f"Bank Deposit to {bank_name}",
            "PayingCorrespSequenceID": str(100 + serial),
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": {
                "BankID": bank_id,
                "BankCode": None,
                "BankName": bank_name,
                "BankBranchName": None,
                "BankBranchNo": None,
                "BankBranchCity": None,
                "BankBranchAddress": None,
            },
            "PaymentInstruction": None,
        },
    }


def beneficiary_account_imd_for_serial(serial: int) -> Dict[str, str]:
    sequence_index = (serial - 1) % len(BENEFICIARY_ACCOUNT_IMD_SEQUENCE)
    return BENEFICIARY_ACCOUNT_IMD_SEQUENCE[sequence_index]


def cancel_response_account_imd_for_serial(serial: int) -> Dict[str, str]:
    if serial <= 0:
        return CANCEL_RESPONSE_ACCOUNT_IMD_SEQUENCE[0]
    sequence_index = (serial - 1) % len(CANCEL_RESPONSE_ACCOUNT_IMD_SEQUENCE)
    return CANCEL_RESPONSE_ACCOUNT_IMD_SEQUENCE[sequence_index]


def downloadable_account_imd_for_serial(serial: int) -> Dict[str, str]:
    if CANCEL_RESPONSE_USE_CUSTOM_IMD_ACCOUNT:
        return cancel_response_account_imd_for_serial(serial)
    return beneficiary_account_imd_for_serial(serial)


def build_sequence_bank_order(serial: int) -> Dict[str, Any]:
    sequence_item = downloadable_account_imd_for_serial(serial)
    order_no = f"MV{12100000000 + serial:011d}"
    pin = build_unique_pin(serial)
    amount = random_amount(250, 25000)
    payout_sequence_id = str(100 + serial)
    return build_bank_order(
        order_no=order_no,
        pin=pin,
        amount=amount,
        bene_amount=amount,
        bene_first_name="Sample",
        bene_last_name=f"Beneficiary{serial}",
        bank_account_no=sequence_item["account_no"],
        bank_routing_code=sequence_item["imd"],
        sending_sequence_id=str(1700 + serial),
        payout_sequence_id=payout_sequence_id,
    )


def build_random_wallet_order(serial: int) -> Dict[str, Any]:
    order_no = f"MW{12000000000 + serial:011d}"
    pin = build_unique_pin(serial)
    current_date, current_time = utc_now_compact()
    amount = random_amount(500, 15000)
    sender = build_random_sender(order_no)
    beneficiary = build_random_beneficiary(order_no)
    beneficiary.pop("BankAccount", None)
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": current_date,
            "OrderTime": current_time,
            "OrderNo": order_no,
            "PIN": pin,
            "CountryFrom": RANDOM.choice(SENDER_COUNTRIES),
            "CountryTo": "PK",
            "DeliveryMethod": "34",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": amount,
            "CommissionCurrency": "PKR",
            "CommissionAmount": "50.00",
            "CustChargeCurrency": "USD",
            "CustChargeAmount": random_amount(1, 5),
            "BeneCurrency": "PKR",
            "BeneAmount": amount,
        },
        "Customer": sender,
        "SendingPartner": {
            "SendingCorrespBranchNo": f"{RANDOM.randint(1, 999):03d}",
            "SendingCorrespID": f"88{RANDOM.randint(100000, 999999)}",
            "SendingCorrespName": "Dynamic Ria Sender",
            "SendingCorrespSequenceID": str(2700 + serial),
        },
        "Beneficiary": beneficiary,
        "PayoutPartner": {
            "PayingCorrespName": "Wallet Credit",
            "PayingCorrespSequenceID": str(500 + serial),
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": None,
            "PaymentInstruction": {
                "WalletProvider": RANDOM.choice(WALLET_PROVIDERS),
                "WalletAccountNo": f"923{RANDOM.randint(100000000, 999999999)}",
            },
        },
    }


def build_random_home_delivery_order(serial: int) -> Dict[str, Any]:
    order_no = f"HD{12000000000 + serial:011d}"
    pin = build_unique_pin(serial)
    current_date, current_time = utc_now_compact()
    amount = random_amount(750, 12000)
    sender = build_random_sender(order_no)
    beneficiary = build_random_beneficiary(order_no)
    city = beneficiary["Residence"]["BeneCity"]
    address = beneficiary["Residence"]["BeneAddress"]
    beneficiary["BankAccount"] = None
    beneficiary["ContactDetails"]["BeneMessage"] = "Call before delivery"
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": current_date,
            "OrderTime": current_time,
            "OrderNo": order_no,
            "PIN": pin,
            "CountryFrom": RANDOM.choice(SENDER_COUNTRIES),
            "CountryTo": "PK",
            "DeliveryMethod": "3",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": amount,
            "CommissionCurrency": "PKR",
            "CommissionAmount": "75.00",
            "CustChargeCurrency": "GBP",
            "CustChargeAmount": random_amount(1, 4),
            "BeneCurrency": "PKR",
            "BeneAmount": amount,
        },
        "Customer": sender,
        "SendingPartner": {
            "SendingCorrespBranchNo": f"{RANDOM.randint(1, 999):03d}",
            "SendingCorrespID": f"77{RANDOM.randint(100000, 999999)}",
            "SendingCorrespName": "Dynamic Ria Sender",
            "SendingCorrespSequenceID": str(3700 + serial),
        },
        "Beneficiary": beneficiary,
        "PayoutPartner": {
            "PayingCorrespName": "Home Delivery",
            "PayingCorrespSequenceID": str(600 + serial),
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": None,
            "PaymentInstruction": {
                "DeliveryAddress": address,
                "DeliveryCity": city,
            },
        },
    }


def generate_order_payload(serial: int) -> Dict[str, Any]:
    return build_sequence_bank_order(serial)


def iso_utc_expiry(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def utc_now_compact() -> Tuple[str, str]:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y%m%d"), now.strftime("%H%M%S")


def deep_copy(value: Any) -> Any:
    return copy.deepcopy(value)


def build_bank_order(
    order_no: str,
    pin: str,
    amount: str,
    bene_amount: str,
    bene_first_name: str,
    bene_last_name: str,
    bank_account_no: str,
    bank_routing_code: str,
    sending_sequence_id: str,
    payout_sequence_id: str,
) -> Dict[str, Any]:
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": "20260417",
            "OrderTime": "101500",
            "OrderNo": order_no,
            "PIN": pin,
            "CountryFrom": "MV",
            "CountryTo": "PK",
            "DeliveryMethod": "2",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": amount,
            "CommissionCurrency": "PKR",
            "CommissionAmount": "100.00",
            "CustChargeCurrency": "USD",
            "CustChargeAmount": "5.00",
            "BeneCurrency": "PKR",
            "BeneAmount": bene_amount,
        },
        "Customer": {
            "RiaInformation": {"CustID": f"C{order_no[-6:]}", "CustTypeID": "10"},
            "PersonalInformation": {
                "CustFirstName": "Sample",
                "CustMiddleName": None,
                "CustLastName": "Sender",
                "CustLastName2": None,
                "CustCountryOfBirth": None,
                "CustNationality": "MV",
                "CustDateOfBirth": "19900101",
                "CustOccupation": None,
                "CustSourceOfFunds": None,
                "CustBeneRelationship": "Other",
            },
            "IdentityDocument": {
                "CustID1Type": "Passport",
                "CustID1No": f"P{order_no[-8:]}",
                "CustID1IssuedBy": "MV",
                "CustID1IssuedByState": None,
                "CustID1IssuedByCountry": "MV",
                "CustID1IssuedDate": "20240101",
                "CustID1ExpirationDate": "20290101",
            },
        },
        "SendingPartner": {
            "SendingCorrespBranchNo": "001",
            "SendingCorrespID": "99417711",
            "SendingCorrespName": "NBL Money Transfer (Maldives) Private Limited",
            "SendingCorrespSequenceID": sending_sequence_id,
        },
        "Beneficiary": {
            "RiaInformation": {
                "RiaBeneID": f"B{order_no[-6:]}",
                "BeneTypeID": "10",
                "BeneQuestion": None,
                "BeneAnswer": None,
            },
            "PersonalInformation": {
                "BeneFirstName": bene_first_name,
                "BeneMiddleName": None,
                "BeneLastName": bene_last_name,
                "BeneLastName2": None,
                "BeneNationality": "PK",
                "BeneDateOfBirth": "19930519",
                "BeneFatherName": None,
                "BeneMotherName": None,
            },
            "IdentityDocument": {"BeneIDNo": None, "BeneIDType": None},
            "Residence": {
                "BeneAddress": None,
                "BeneCity": "Karachi",
                "BeneState": "SD",
                "BeneZipCode": None,
                "BeneCountry": "PK",
            },
            "BankAccount": {
                "BankAccountCountry": "PK",
                "BankAccountType": None,
                "BankAccountNo": bank_account_no,
                "Valuetype": "Same Day",
                "BankRoutingCode": bank_routing_code,
                "BankRoutingType": "IMD",
                "BIC_SWIFT": None,
                "UnitaryType": "IBAN",
            },
        },
        "PayoutPartner": {
            "PayingCorrespName": "Bank Deposit to Bankislami",
            "PayingCorrespSequenceID": payout_sequence_id,
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": {
                "BankID": "36211",
                "BankCode": None,
                "BankName": "BANKISLAMI PAKISTAN",
                "BankBranchName": None,
                "BankBranchNo": None,
                "BankBranchCity": None,
                "BankBranchAddress": None,
            },
            "PaymentInstruction": None,
        },
    }


def build_wallet_order() -> Dict[str, Any]:
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": "20260417",
            "OrderTime": "111500",
            "OrderNo": "MW12000100001",
            "PIN": "12050010001",
            "CountryFrom": "US",
            "CountryTo": "PK",
            "DeliveryMethod": "34",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": "18500.00",
            "CommissionCurrency": "PKR",
            "CommissionAmount": "50.00",
            "CustChargeCurrency": "USD",
            "CustChargeAmount": "3.00",
            "BeneCurrency": "PKR",
            "BeneAmount": "18500.00",
        },
        "Customer": {
            "RiaInformation": {"CustID": "113500001", "CustTypeID": "10"},
            "PersonalInformation": {
                "CustFirstName": "Wallet",
                "CustMiddleName": None,
                "CustLastName": "Sender",
                "CustLastName2": None,
                "CustCountryOfBirth": None,
                "CustNationality": "US",
                "CustDateOfBirth": "19880520",
                "CustOccupation": None,
                "CustSourceOfFunds": None,
                "CustBeneRelationship": "Family",
            },
            "IdentityDocument": {
                "CustID1Type": "Passport",
                "CustID1No": "WS1234567",
                "CustID1IssuedBy": "US",
                "CustID1IssuedByState": None,
                "CustID1IssuedByCountry": "US",
                "CustID1IssuedDate": "20230520",
                "CustID1ExpirationDate": "20330520",
            },
        },
        "SendingPartner": {
            "SendingCorrespBranchNo": "010",
            "SendingCorrespID": "99887766",
            "SendingCorrespName": "Ria Wallet Demo Sender",
            "SendingCorrespSequenceID": "2101",
        },
        "Beneficiary": {
            "RiaInformation": {
                "RiaBeneID": "750010001",
                "BeneTypeID": "10",
                "BeneQuestion": None,
                "BeneAnswer": None,
            },
            "PersonalInformation": {
                "BeneFirstName": "Aisha",
                "BeneMiddleName": None,
                "BeneLastName": "Khan",
                "BeneLastName2": None,
                "BeneNationality": "PK",
                "BeneDateOfBirth": "19940214",
                "BeneFatherName": None,
                "BeneMotherName": None,
            },
            "IdentityDocument": {"BeneIDNo": "42101-1234567-8", "BeneIDType": "CNIC"},
            "Residence": {
                "BeneAddress": "Model Town",
                "BeneCity": "Lahore",
                "BeneState": "PB",
                "BeneZipCode": None,
                "BeneCountry": "PK",
            },
            "ContactDetails": {
                "BenePhoneNo": "92-3000000001",
                "BeneCellNo": None,
                "BeneEmailAddress": None,
                "BeneMessage": None,
            },
        },
        "PayoutPartner": {
            "PayingCorrespName": "Wallet Credit",
            "PayingCorrespSequenceID": "501",
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": None,
            "PaymentInstruction": {
                "WalletProvider": "DemoWallet",
                "WalletAccountNo": "923000000001",
            },
        },
    }


def build_home_delivery_order() -> Dict[str, Any]:
    return {
        "Ria": {"ProductID": "111", "ProductItemID": None},
        "Transaction": {
            "OrderStatus": "Posted",
            "OrderDate": "20260417",
            "OrderTime": "114000",
            "OrderNo": "HD12000100001",
            "PIN": "12050010002",
            "CountryFrom": "GB",
            "CountryTo": "PK",
            "DeliveryMethod": "3",
            "TransferReasonID": None,
            "TransferReason": None,
            "PaymentReferenceNumber": None,
            "CustPaymentMethodID": "10",
            "CustPaymentMethod": "Cash",
        },
        "Quotation": {
            "PaymentCurrency": "PKR",
            "PaymentAmount": "9800.00",
            "CommissionCurrency": "PKR",
            "CommissionAmount": "75.00",
            "CustChargeCurrency": "GBP",
            "CustChargeAmount": "2.50",
            "BeneCurrency": "PKR",
            "BeneAmount": "9800.00",
        },
        "Customer": {
            "RiaInformation": {"CustID": "113500002", "CustTypeID": "10"},
            "PersonalInformation": {
                "CustFirstName": "Home",
                "CustMiddleName": None,
                "CustLastName": "Sender",
                "CustLastName2": None,
                "CustCountryOfBirth": None,
                "CustNationality": "GB",
                "CustDateOfBirth": "19771201",
                "CustOccupation": None,
                "CustSourceOfFunds": None,
                "CustBeneRelationship": "Family",
            },
            "IdentityDocument": {
                "CustID1Type": "Passport",
                "CustID1No": "HS1234567",
                "CustID1IssuedBy": "GB",
                "CustID1IssuedByState": None,
                "CustID1IssuedByCountry": "GB",
                "CustID1IssuedDate": "20220101",
                "CustID1ExpirationDate": "20320101",
            },
        },
        "SendingPartner": {
            "SendingCorrespBranchNo": "020",
            "SendingCorrespID": "88776655",
            "SendingCorrespName": "Ria Home Delivery Demo Sender",
            "SendingCorrespSequenceID": "3101",
        },
        "Beneficiary": {
            "RiaInformation": {
                "RiaBeneID": "750010002",
                "BeneTypeID": "10",
                "BeneQuestion": None,
                "BeneAnswer": None,
            },
            "PersonalInformation": {
                "BeneFirstName": "Bilal",
                "BeneMiddleName": None,
                "BeneLastName": "Ahmed",
                "BeneLastName2": None,
                "BeneNationality": "PK",
                "BeneDateOfBirth": "19921010",
                "BeneFatherName": None,
                "BeneMotherName": None,
            },
            "IdentityDocument": {"BeneIDNo": "35201-7654321-9", "BeneIDType": "CNIC"},
            "Residence": {
                "BeneAddress": "Street 12, Satellite Town",
                "BeneCity": "Rawalpindi",
                "BeneState": "PB",
                "BeneZipCode": "46000",
                "BeneCountry": "PK",
            },
            "ContactDetails": {
                "BenePhoneNo": "92-3000000002",
                "BeneCellNo": None,
                "BeneEmailAddress": None,
                "BeneMessage": "Call before delivery",
            },
            "BankAccount": None,
        },
        "PayoutPartner": {
            "PayingCorrespName": "Home Delivery",
            "PayingCorrespSequenceID": "601",
            "PayingCorrespID": AGENT_ID,
            "PayingCorrespLocID": "000",
            "BankDeposit": None,
            "PaymentInstruction": {
                "DeliveryAddress": "Street 12, Satellite Town",
                "DeliveryCity": "Rawalpindi",
            },
        },
    }


def create_order_record(agent_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "agent_id": agent_id,
        "downloaded": True,
        "current_status": "POSTED",
        "downloaded_at": iso_utc_expiry(0),
        "status_history": [],
        "payload": payload,
    }


ORDERS: List[Dict[str, Any]] = []


def make_error(code: str, description: str, field: Optional[str] = None) -> Dict[str, Any]:
    error = {"Code": code, "Description": description}
    if field:
        error["Field"] = field
    return error


def parse_compact_datetime(value: str, field: str) -> Optional[str]:
    try:
        datetime.strptime(value, "%Y%m%d%H%M%S")
    except ValueError:
        return f"{field} must be in YYYYMMDDHHMMSS format."
    return None


def parse_compact_date(value: str, field: str) -> Optional[str]:
    try:
        datetime.strptime(value, "%Y%m%d")
    except ValueError:
        return f"{field} must be in YYYYMMDD format."
    return None


def parse_compact_time(value: str, field: str) -> Optional[str]:
    try:
        datetime.strptime(value, "%H%M%S")
    except ValueError:
        return f"{field} must be in HHMMSS format."
    return None


class ImeSimulatorHandler(BaseHTTPRequestHandler):
    server_version = "ImeSimulator/1.0"

    def log_request_details(self, request_body: Any = None) -> None:
        headers = {key: self.headers.get(key) for key in self.headers.keys()}
        if "Authorization" in headers:
            headers["Authorization"] = mask_authorization(headers["Authorization"])
        payload = {
            "method": self.command,
            "path": self.path,
            "headers": headers,
        }
        if request_body is not None:
            payload["body"] = request_body
        LOGGER.info("request %s", compact_json(payload))

    def log_response_details(self, status_code: int, response_body: Dict[str, Any]) -> None:
        LOGGER.info(
            "response %s",
            compact_json({"method": self.command, "path": self.path, "status": status_code, "body": response_body}),
        )

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/PayOrders/Orders/Downloadable":
            self.handle_downloadable_orders()
            return
        self.respond_not_found()

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/Authentication/oauth2/token":
            self.handle_token()
            return
        if parsed.path == "/PayOrders/Orders/Downloadable/Status":
            self.handle_status_update()
            return
        self.respond_not_found()

    def handle_token(self) -> None:
        body = self.read_form_body()
        self.log_request_details(body)
        errors = []
        errors.extend(self.require_header("Ocp-Apim-Subscription-Key", AUTH_SUBSCRIPTION_KEY))
        errors.extend(self.require_content_type("application/x-www-form-urlencoded"))
        errors.extend(self.require_form_value(body, "grant_type", allowed_values={"client_credentials"}))
        errors.extend(self.require_form_value(body, "client_id", expected_value=AGENT_ID))
        errors.extend(self.require_form_value(body, "client_Secret", expected_value=CLIENT_SECRET))
        errors.extend(self.require_form_value(body, "operational_Country", expected_value=OPERATIONAL_COUNTRY))
        if errors:
            self.respond_json(400, {"Errors": errors, "Response": None})
            return

        token = self.issue_token(agent_id=AGENT_ID)
        self.respond_json(
            200,
            {
                "access_token": token["access_token"],
                "token_type": "Bearer",
                "expires_in": TOKEN_EXPIRY_SECONDS,
                "refresh_token": token["refresh_token"],
            },
        )

    def handle_downloadable_orders(self) -> None:
        self.log_request_details()
        apply_delay(DOWNLOAD_DELAY_MS)
        errors = self.validate_orders_headers()
        token_data = self.validate_authorization(required=True)
        if isinstance(token_data, list):
            errors.extend(token_data)
        if errors:
            status_code = 401 if any(error["Code"] == "UNAUTHORIZED" for error in errors) else 400
            self.respond_json(status_code, {"Errors": errors, "Response": None})
            return

        assert isinstance(token_data, dict)
        agent_id = token_data["agent_id"]
        with ORDERS_LOCK:
            sequence_no = DOWNLOAD_SEQUENCE_BY_AGENT.get(agent_id, 0) + 1
            DOWNLOAD_SEQUENCE_BY_AGENT[agent_id] = sequence_no
            cycle_length = MAX_NON_EMPTY_DOWNLOAD_CALLS + 1
            cycle_position = ((sequence_no - 1) % cycle_length) + 1
            batch_count = 0 if cycle_position == cycle_length else min(cycle_position, SIM_BATCH_SIZE)
            batch = []
            for _ in range(batch_count):
                serial = next_order_serial()
                payload = generate_order_payload(serial)
                record = create_order_record(agent_id, payload)
                ORDERS.append(record)
                batch.append(record)
            payload_orders = [deep_copy(order["payload"]) for order in batch]

        order_numbers = [order["payload"]["Transaction"]["OrderNo"] for order in batch]
        LOGGER.info(
            "download-sequence agent_id=%s sequence_no=%s cycle_position=%s batch_count=%s order_numbers=%s",
            agent_id,
            sequence_no,
            cycle_position,
            batch_count,
            order_numbers,
        )

        if not payload_orders:
            order_payload: Any = []
        elif len(payload_orders) == 1:
            order_payload = payload_orders[0]
        else:
            order_payload = payload_orders

        self.respond_json(200, {"Errors": None, "Response": {"Order": order_payload}})

    def handle_status_update(self) -> None:
        apply_delay(STATUS_DELAY_MS)
        errors = self.validate_status_headers()
        token_data = self.validate_authorization(required=True)
        if isinstance(token_data, list):
            errors.extend(token_data)

        payload, payload_errors = self.read_json_body()
        self.log_request_details(payload if payload is not None else "<invalid-json>")
        errors.extend(payload_errors)
        if errors:
            status_code = 401 if any(error["Code"] == "UNAUTHORIZED" for error in errors) else 400
            self.respond_json(status_code, {"Errors": errors, "Response": None})
            return

        assert isinstance(token_data, dict)
        body_errors, normalized_status, reject_code = self.validate_status_payload(payload)
        if body_errors:
            self.respond_json(400, {"Errors": body_errors, "Response": None})
            return

        pc_order_no = payload["PCOrderNo"]
        sc_order_no = payload["SCOrderNo"]
        with ORDERS_LOCK:
            order = next(
                (
                    item
                    for item in ORDERS
                    if item["agent_id"] == token_data["agent_id"]
                    and item["payload"]["Transaction"]["OrderNo"] == pc_order_no
                ),
                None,
            )
            if order is None:
                process_date, process_time = utc_now_compact()
                self.respond_json(
                    200,
                    {
                        "Errors": None,
                        "Response": {
                            "PCOrderNo": pc_order_no,
                            "SCOrderNo": sc_order_no,
                            "PCNotificationID": "0",
                            "ProcessDate": process_date,
                            "ProcessTime": process_time,
                            "NotificationCode": "2020",
                            "NotificationDesc": f"Sending Correspondent Cannot Locate SCOrderNo: {sc_order_no}. Notification Refused.",
                        },
                    },
                )
                return
            if sc_order_no != order["payload"]["Transaction"]["OrderNo"]:
                self.respond_json(400, {"Errors": [make_error("VALIDATION_ERROR", "SCOrderNo must match the order number.", "SCOrderNo")], "Response": None})
                return
            if not order["downloaded"]:
                self.respond_json(409, {"Errors": [make_error("ORDER_NOT_DOWNLOADED", "The order must be downloaded before status can be updated.", "PCOrderNo")], "Response": None})
                return
            transition_error = self.validate_status_transition(order["current_status"], normalized_status)
            if transition_error:
                self.respond_json(409, {"Errors": [make_error("INVALID_STATUS_TRANSITION", transition_error, "OrderStatus")], "Response": None})
                return

            if CONFIRM_API_FAILED:
                failed_response = {
                    "NotificationCode": "1001",
                    "NotificationDesc": "Failed",
                    "Order": {
                        "PCOrderNo": pc_order_no,
                        "SCOrderNo": sc_order_no,
                        "OrderStatus": "FAILED",
                    },
                }
                self.respond_json(200, {"Errors": None, "Response": failed_response})
                return

            order["current_status"] = normalized_status
            order["payload"]["Transaction"]["OrderStatus"] = normalized_status.title()
            history_item = {
                "OrderStatus": normalized_status,
                "StatusDate": payload["StatusDate"],
                "StatusTime": payload["StatusTime"],
            }
            if reject_code:
                history_item["RejectCode"] = reject_code
                history_item["RejectDescription"] = REJECT_CODES[reject_code]
            order["status_history"].append(history_item)

        response = {
            "NotificationCode": "1000",
            "NotificationDesc": "Success",
            "Order": {
                "PCOrderNo": pc_order_no,
                "SCOrderNo": sc_order_no,
                "OrderStatus": normalized_status,
            },
        }
        if reject_code:
            response["Order"]["RejectCode"] = reject_code
            response["Order"]["RejectDescription"] = REJECT_CODES[reject_code]
        self.respond_json(200, {"Errors": None, "Response": response})

    def validate_status_payload(self, payload: Any) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str]]:
        if not isinstance(payload, dict):
            return [make_error("INVALID_JSON", "Request body must be a JSON object.")], None, None

        errors = []
        required_fields = ["OrderStatus", "PCOrderNo", "SCOrderNo", "StatusDate", "StatusTime"]
        for field in required_fields:
            if not payload.get(field):
                errors.append(make_error("VALIDATION_ERROR", f"{field} is required.", field))

        normalized_status = None
        reject_code = None
        if payload.get("OrderStatus"):
            normalized_status = str(payload["OrderStatus"]).strip().upper()
            if normalized_status == "REJECT":
                normalized_status = "REJECTED"
            if normalized_status not in {"RECEIVED", "PAID", "REJECTED"}:
                errors.append(make_error("VALIDATION_ERROR", "OrderStatus must be RECEIVED, PAID, or REJECT/REJECTED.", "OrderStatus"))

        if payload.get("StatusDate"):
            message = parse_compact_date(str(payload["StatusDate"]), "StatusDate")
            if message:
                errors.append(make_error("VALIDATION_ERROR", message, "StatusDate"))
        if payload.get("StatusTime"):
            message = parse_compact_time(str(payload["StatusTime"]), "StatusTime")
            if message:
                errors.append(make_error("VALIDATION_ERROR", message, "StatusTime"))

        if normalized_status == "REJECTED":
            reject_code = self.extract_reject_code(payload)
            if not reject_code:
                errors.append(make_error("VALIDATION_ERROR", "Reject status requires RejectCode, ReasonCode, or Reason.", "RejectCode"))
            elif reject_code not in REJECT_CODES:
                errors.append(make_error("INVALID_REJECT_CODE", f"Unsupported reject code: {reject_code}.", "RejectCode"))

        return errors, normalized_status, reject_code

    def extract_reject_code(self, payload: Dict[str, Any]) -> Optional[str]:
        for field in ("RejectCode", "ReasonCode", "Reason"):
            value = payload.get(field)
            if value is not None:
                raw_value = str(value).strip()
                if not raw_value:
                    continue

                # Accept payloads like "1020 - some description" and normalize to "1020".
                if raw_value.isdigit():
                    return raw_value
                matched = re.match(r"^(\d{4})\b", raw_value)
                if matched:
                    return matched.group(1)
                return raw_value
        return None

    def validate_status_transition(self, current_status: str, next_status: str) -> Optional[str]:
        allowed = {
            "POSTED": {"RECEIVED", "PAID", "REJECTED"},
            "RECEIVED": {"RECEIVED", "PAID", "REJECTED"},
            "PAID": {"PAID"},
            "REJECTED": {"REJECTED"},
        }
        if next_status not in allowed.get(current_status, set()):
            return f"Cannot move order from {current_status} to {next_status}."
        return None

    def validate_orders_headers(self) -> List[Dict[str, Any]]:
        errors = []
        errors.extend(self.require_header("Ocp-Apim-Subscription-Key", ORDERS_SUBSCRIPTION_KEY))
        errors.extend(self.require_header("ria-CallerCorrelationId", length_range=(1, 50)))
        errors.extend(self.require_header("ria-CallDateTimeLocal", custom_validator=parse_compact_datetime))
        errors.extend(self.require_header("ria-AgentId", AGENT_ID))
        errors.extend(self.require_header("ria-ApiVersion", API_VERSION))
        errors.extend(self.require_presence("Host"))
        request_type = self.headers.get("RequestType")
        if request_type and request_type != "OrdersForDownload":
            errors.append(make_error("VALIDATION_ERROR", "RequestType must be OrdersForDownload when provided.", "RequestType"))
        return errors

    def validate_status_headers(self) -> List[Dict[str, Any]]:
        errors = []
        errors.extend(self.require_header("Ocp-Apim-Subscription-Key", ORDERS_SUBSCRIPTION_KEY))
        errors.extend(self.require_header("ria-CallerCorrelationId", length_range=(1, 50)))
        errors.extend(self.require_header("ria-CallDateTimeLocal", custom_validator=parse_compact_datetime))
        errors.extend(self.require_header("ria-AgentId", AGENT_ID))
        errors.extend(self.require_presence("Host"))
        errors.extend(self.require_content_type("application/json"))
        return errors

    def validate_authorization(self, required: bool = True) -> Union[Dict[str, Any], List[Dict[str, Any]]]:
        raw_value = self.headers.get("Authorization")
        if not raw_value:
            return [make_error("UNAUTHORIZED", "Authorization header is required.", "Authorization")] if required else []
        token = raw_value[7:].strip() if raw_value.lower().startswith("bearer ") else raw_value.strip()

        token_data = TOKENS.get(token)
        if token_data:
            if token_data["expires_at"] <= time.time():
                return [make_error("UNAUTHORIZED", "Access token has expired.", "Authorization")]
            return token_data

        parsed_token = parse_signed_token(token)
        if not parsed_token or parsed_token["token_kind"] != "Access":
            return [make_error("UNAUTHORIZED", "Access token is invalid.", "Authorization")]
        if parsed_token["expires_at"] <= time.time():
            return [make_error("UNAUTHORIZED", "Access token has expired.", "Authorization")]

        return {
            "agent_id": parsed_token["agent_id"],
            "access_token": token,
            "expires_at": parsed_token["expires_at"],
        }

    def issue_token(self, agent_id: str) -> Dict[str, Any]:
        access_expires_at = time.time() + TOKEN_EXPIRY_SECONDS
        refresh_expires_at = time.time() + (TOKEN_EXPIRY_SECONDS * 12)
        access_token = build_signed_token(agent_id, access_expires_at, "Access")
        refresh_token = build_signed_token(agent_id, refresh_expires_at, "Refresh")
        token_data = {
            "agent_id": agent_id,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": access_expires_at,
        }
        TOKENS[access_token] = token_data
        return token_data

    def read_form_body(self) -> Dict[str, str]:
        raw = self.read_body_bytes().decode("utf-8")
        parsed = parse_qs(raw, keep_blank_values=True)
        return {key: values[-1] for key, values in parsed.items()}

    def read_json_body(self) -> Tuple[Any, List[Dict[str, Any]]]:
        raw = self.read_body_bytes()
        if not raw:
            return None, [make_error("INVALID_JSON", "Request body is required.")]
        try:
            return json.loads(raw.decode("utf-8")), []
        except json.JSONDecodeError as exc:
            return None, [make_error("INVALID_JSON", f"Malformed JSON body: {exc.msg}.")]

    def read_body_bytes(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0"))
        return self.rfile.read(length)

    def require_presence(self, header_name: str) -> List[Dict[str, Any]]:
        if not self.headers.get(header_name):
            return [make_error("VALIDATION_ERROR", f"{header_name} header is required.", header_name)]
        return []

    def require_header(
        self,
        header_name: str,
        expected_value: Optional[str] = None,
        *,
        length_range: Optional[Tuple[int, int]] = None,
        custom_validator: Any = None,
    ) -> List[Dict[str, Any]]:
        value = self.headers.get(header_name)
        if not value:
            return [make_error("VALIDATION_ERROR", f"{header_name} header is required.", header_name)]
        errors = []
        if expected_value is not None and value != expected_value:
            errors.append(make_error("VALIDATION_ERROR", f"{header_name} must equal {expected_value}.", header_name))
        if length_range is not None:
            minimum, maximum = length_range
            if not minimum <= len(value) <= maximum:
                errors.append(make_error("VALIDATION_ERROR", f"{header_name} length must be between {minimum} and {maximum} characters.", header_name))
        if custom_validator is not None:
            message = custom_validator(value, header_name)
            if message:
                errors.append(make_error("VALIDATION_ERROR", message, header_name))
        return errors

    def require_content_type(self, expected_prefix: str) -> List[Dict[str, Any]]:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.startswith(expected_prefix):
            return [make_error("VALIDATION_ERROR", f"Content-Type must start with {expected_prefix}.", "Content-Type")]
        return []

    def require_form_value(
        self,
        body: Dict[str, str],
        field_name: str,
        *,
        expected_value: Optional[str] = None,
        allowed_values: Optional[Set[str]] = None,
    ) -> List[Dict[str, Any]]:
        value = body.get(field_name)
        if not value:
            return [make_error("VALIDATION_ERROR", f"{field_name} is required.", field_name)]
        errors = []
        if expected_value is not None and value != expected_value:
            errors.append(make_error("VALIDATION_ERROR", f"{field_name} must equal {expected_value}.", field_name))
        if allowed_values is not None and value not in allowed_values:
            errors.append(make_error("VALIDATION_ERROR", f"{field_name} must be one of: {', '.join(sorted(allowed_values))}.", field_name))
        return errors

    def respond_json(self, status_code: int, payload: Dict[str, Any]) -> None:
        response_body = json.dumps(payload, indent=2).encode("utf-8")
        self.log_response_details(status_code, payload)
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response_body)))
        self.end_headers()
        self.wfile.write(response_body)

    def respond_not_found(self) -> None:
        self.respond_json(404, {"Errors": [make_error("NOT_FOUND", f"Route {self.path} is not implemented.")], "Response": None})

    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    configure_logging()
    port = SERVER_PORT
    server = ThreadingHTTPServer(("127.0.0.1", port), ImeSimulatorHandler)
    print(f"IME simulator listening on http://127.0.0.1:{port}")
    print("Download responses are generated dynamically per request.")
    print(f"Config file: {CONFIG_FILE_PATH}")
    print(f"Log base directory: {LOG_BASE_DIR}")
    print(f"Current log file: {get_log_file_path()}")
    print(f"Initial order serial from config/env: {ORDER_SERIAL}")
    print(f"Maximum download batch size: {SIM_BATCH_SIZE}")
    print(f"Max non-empty download calls: {MAX_NON_EMPTY_DOWNLOAD_CALLS}")
    print(f"Download delay ms: {DOWNLOAD_DELAY_MS}")
    print(f"Status delay ms: {STATUS_DELAY_MS}")
    print(f"Confirm API forced failure: {CONFIRM_API_FAILED}")
    print(f"Use custom cancel response IMD/account: {CANCEL_RESPONSE_USE_CUSTOM_IMD_ACCOUNT}")
    LOGGER.info("simulator-start listening_url=http://127.0.0.1:%s", port)
    LOGGER.info("simulator-start mode=dynamic-download-generation")
    LOGGER.info("simulator-start config_file=%s", CONFIG_FILE_PATH)
    LOGGER.info("simulator-start log_base_dir=%s", LOG_BASE_DIR)
    LOGGER.info("simulator-start current_log_file=%s", get_log_file_path())
    LOGGER.info("simulator-start initial_order_serial=%s", ORDER_SERIAL)
    LOGGER.info("simulator-start max_download_batch_size=%s", SIM_BATCH_SIZE)
    LOGGER.info("simulator-start max_non_empty_download_calls=%s", MAX_NON_EMPTY_DOWNLOAD_CALLS)
    LOGGER.info("simulator-start download_delay_ms=%s", DOWNLOAD_DELAY_MS)
    LOGGER.info("simulator-start status_delay_ms=%s", STATUS_DELAY_MS)
    LOGGER.info("simulator-start confirm_api_failed=%s", CONFIRM_API_FAILED)
    LOGGER.info("simulator-start use_custom_cancel_response_imd_account=%s", CANCEL_RESPONSE_USE_CUSTOM_IMD_ACCOUNT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()


