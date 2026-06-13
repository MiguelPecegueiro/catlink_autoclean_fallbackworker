"""CatLink API client — auth, devices, logs, actions."""

from __future__ import annotations

import base64
import hashlib
import logging
import time
from datetime import date
from typing import Any

import requests
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding

from .config import Config

_LOGGER = logging.getLogger(__name__)

SIGN_KEY = "00109190907746a7ad0e2139b6d09ce47551770157fe4ac5922f3a5454c82712"
RSA_PUBLIC_KEY = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCCA9I+iEl2AI8dnhdwwxPxHVK8iNAt6aTq6UhNsLsguWS5qtbLnuGz2RQdfNS"
    "aKSU2B6D/vE2gb1fM6f1A5cKndqF/riWGWn1EfL3FFQZduOTxoA0RTQzhrTa5LHcJ/an/NuHUwShwIOij0Mf4g8faTe4FT7/HdA"
    "oK7uW0cG9mZwIDAQAB"
)

DEVICE_LIST_API = "token/device/union/list/sorted"
SCOOPER_DETAIL_API = "token/device/info"
SCOOPER_LOG_LIST_API = "token/device/scooper/stats/log/list"
SCOOPER_START_API = "token/device/actionCmd"

LOG_PAGE_SIZE = 50
LOG_MAX_PAGES = 20
TOKEN_EXPIRED_CODE = 1002


def params_sign(pms: dict[str, Any]) -> str:
    parts = [f"{k}={v}" for k, v in sorted(pms.items())]
    parts.append(f"key={SIGN_KEY}")
    return hashlib.md5("&".join(parts).encode()).hexdigest().upper()


def encrypt_password(pwd: str) -> str:
    md5 = hashlib.md5(pwd.encode()).hexdigest().lower()
    sha = hashlib.sha1(md5.encode()).hexdigest().upper()
    pub = serialization.load_der_public_key(
        base64.b64decode(RSA_PUBLIC_KEY), default_backend()
    )
    return base64.b64encode(pub.encrypt(sha.encode(), padding.PKCS1v15())).decode()


class CatLinkApiError(Exception):
    """Raised when a CatLink API call fails after retry."""


class CatLinkClient:
    """Minimal CatLink API client with token refresh on expiry."""

    def __init__(self, config: Config) -> None:
        self._config = config
        self._token: str | None = None
        self._session = requests.Session()

    @property
    def token(self) -> str | None:
        return self._token

    def login(self) -> None:
        result = self._request(
            "login/password",
            {
                "platform": "ANDROID",
                "internationalCode": self._config.phone_iac,
                "mobile": self._config.phone,
                "password": encrypt_password(self._config.password),
            },
            method="POST",
            authenticated=False,
            allow_retry=False,
        )
        token = (result.get("data") or {}).get("token")
        if not token:
            raise CatLinkApiError(f"Login failed: {result}")
        self._token = token
        _LOGGER.info("Logged in to CatLink API")

    def _api_url(self, path: str) -> str:
        return f"{self._config.api_base.rstrip('/')}/{path.lstrip('/')}"

    def _request(
        self,
        path: str,
        pms: dict[str, Any] | None = None,
        *,
        method: str = "GET",
        authenticated: bool = True,
        allow_retry: bool = True,
    ) -> dict[str, Any]:
        if authenticated and not self._token:
            self.login()

        payload = dict(pms or {})
        payload["noncestr"] = int(time.time() * 1000)
        if authenticated and self._token:
            payload["token"] = self._token
        payload["sign"] = params_sign(payload)

        headers = {
            "language": "en_US",
            "User-Agent": "CATLINK/4.1.5 (iPhone; iOS 26.2.1; Scale/3.00)",
            "app_version": "4.1.5",
            "system_version": "26.2.1",
            "token": self._token or "",
        }
        url = self._api_url(path)
        method = method.upper()

        try:
            if method == "GET":
                response = self._session.get(
                    url, params=payload, headers=headers, timeout=60
                )
            else:
                response = self._session.post(
                    url, data=payload, headers=headers, timeout=60
                )
            response.raise_for_status()
        except requests.RequestException as exc:
            raise CatLinkApiError(f"HTTP request failed [{method} {path}]: {exc}") from exc

        try:
            result = response.json() or {}
        except ValueError as exc:
            raise CatLinkApiError(f"Invalid JSON response [{path}]: {exc}") from exc

        return_code = result.get("returnCode", 0)
        if return_code == TOKEN_EXPIRED_CODE and allow_retry and authenticated:
            _LOGGER.info("Token expired (1002), re-logging in")
            self._token = None
            self.login()
            return self._request(
                path,
                pms,
                method=method,
                authenticated=True,
                allow_retry=False,
            )

        if return_code not in (0, None):
            raise CatLinkApiError(
                f"API error [{path}] returnCode={return_code}: {result}"
            )

        return result

    def get_devices(self) -> list[dict[str, Any]]:
        result = self._request(DEVICE_LIST_API, {"type": "NONE"})
        devices = (result.get("data") or {}).get("devices")
        if devices is None:
            raise CatLinkApiError(f"Device list missing 'devices' key: {result}")
        return devices

    def get_first_scooper(self) -> dict[str, Any]:
        for device in self.get_devices():
            if device.get("deviceType") == "SCOOPER":
                return device
        raise CatLinkApiError("No SCOOPER device found on account")

    def get_scooper_detail(self, device_id: str) -> dict[str, Any]:
        result = self._request(SCOOPER_DETAIL_API, {"deviceId": device_id})
        return result.get("data") or {}

    def fetch_scooper_logs_for_date(
        self, device_id: str, log_date: str
    ) -> list[dict[str, Any]]:
        all_records: list[dict[str, Any]] = []
        reported_total: int | None = None

        for page in range(1, LOG_MAX_PAGES + 1):
            result = self._request(
                SCOOPER_LOG_LIST_API,
                {
                    "deviceId": device_id,
                    "date": log_date,
                    "pageNumber": page,
                    "pageSize": LOG_PAGE_SIZE,
                },
            )
            block = (result.get("data") or {}).get("scooperLogs")
            if isinstance(block, dict) and block.get("total") is not None:
                reported_total = int(block["total"])

            records = _extract_log_entries(result, "scooperLogs")
            if not records:
                break

            for entry in records:
                tagged = dict(entry)
                tagged["_queryDate"] = log_date
                all_records.append(tagged)

            if len(records) < LOG_PAGE_SIZE:
                break
            if reported_total is not None and len(all_records) >= reported_total:
                break

        return all_records

    def fetch_today_logs(self, device_id: str) -> list[dict[str, Any]]:
        return self.fetch_scooper_logs_for_date(device_id, date.today().isoformat())

    def start_clean(self, device_id: str) -> dict[str, Any]:
        return self._request(
            SCOOPER_START_API,
            {"deviceId": device_id, "cmd": "01"},
            method="POST",
        )


def _extract_log_entries(payload: dict[str, Any], response_key: str) -> list[dict]:
    block = (payload.get("data") or {}).get(response_key)
    if isinstance(block, list):
        return [entry for entry in block if isinstance(entry, dict)]
    if isinstance(block, dict):
        rows = block.get("rows")
        if isinstance(rows, list):
            return [entry for entry in rows if isinstance(entry, dict)]
    return []
