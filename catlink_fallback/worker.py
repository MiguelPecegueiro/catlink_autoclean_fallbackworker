"""WC → RUN fallback logic and main poll loop."""

from __future__ import annotations

import logging
import signal
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time

from .api import CatLinkApiError, CatLinkClient
from .config import Config, load_config

_LOGGER = logging.getLogger(__name__)

WORK_STATUS_RUNNING = "01"
WORK_STATUS_NEED_RESET = "02"


@dataclass
class PendingWc:
    entry_id: str
    event_at: datetime


class FallbackWorker:
    """Watch for WC logs and trigger start when auto-clean does not follow."""

    def __init__(self, config: Config, client: CatLinkClient) -> None:
        self._config = config
        self._client = client
        self._device: dict | None = None
        self._seen_wc_ids: set[str] = set()
        self._handled_wc_ids: set[str] = set()
        self._pending: PendingWc | None = None
        self._first_poll_done = False
        self._running = True

    @property
    def device_id(self) -> str:
        if not self._device:
            raise RuntimeError("Device not initialized")
        return str(self._device["id"])

    def setup(self) -> None:
        self._client.login()
        self._device = self._client.get_first_scooper()
        name = self._device.get("deviceName") or self._device.get("model") or self.device_id
        _LOGGER.info(
            "Monitoring SCOOPER %s (%s), poll=%ss, fallback=%smin, dry_run=%s",
            name,
            self.device_id,
            int(self._config.poll_interval.total_seconds()),
            int(self._config.fallback_timeout.total_seconds() // 60),
            self._config.dry_run,
        )

    def stop(self) -> None:
        self._running = False

    def run(self) -> None:
        self.setup()
        while self._running:
            try:
                self.poll_once()
            except CatLinkApiError as exc:
                _LOGGER.error("Poll failed: %s", exc)
            time.sleep(self._config.poll_interval.total_seconds())

    def poll_once(self) -> None:
        now = datetime.now()
        logs = self._client.fetch_today_logs(self.device_id)
        wc_entries = [entry for entry in logs if _log_type(entry) == "WC"]
        run_entries = [entry for entry in logs if _log_type(entry) == "RUN"]

        if not self._first_poll_done:
            self._seen_wc_ids.update(
                entry_id
                for entry in wc_entries
                if (entry_id := str(entry.get("id", "")))
            )
            self._first_poll_done = True
            _LOGGER.info(
                "Initial poll: seeded %d existing WC entries (clean slate)",
                len(wc_entries),
            )
            return

        new_wcs = [
            entry
            for entry in wc_entries
            if str(entry.get("id", "")) not in self._seen_wc_ids
        ]
        for entry in new_wcs:
            self._seen_wc_ids.add(str(entry.get("id", "")))

        if new_wcs:
            latest = max(new_wcs, key=_parse_log_datetime)
            latest_id = str(latest.get("id", ""))
            latest_at = _parse_log_datetime(latest)
            if self._pending and self._pending.entry_id != latest_id:
                _LOGGER.info(
                    "WC %s superseded by %s at %s",
                    self._pending.entry_id,
                    latest_id,
                    latest_at.isoformat(timespec="minutes"),
                )
            self._pending = PendingWc(entry_id=latest_id, event_at=latest_at)
            _LOGGER.info(
                "Tracking WC %s at %s",
                latest_id,
                latest_at.isoformat(timespec="minutes"),
            )

        if not self._pending or self._pending.entry_id in self._handled_wc_ids:
            return

        if _has_run_after(self._pending.event_at, run_entries):
            _LOGGER.info("WC %s satisfied by RUN after visit", self._pending.entry_id)
            self._handled_wc_ids.add(self._pending.entry_id)
            self._pending = None
            return

        deadline = self._pending.event_at + self._config.fallback_timeout
        if now < deadline:
            return

        self._handle_timeout(now)

    def _handle_timeout(self, now: datetime) -> None:
        assert self._pending is not None
        wc = self._pending
        blocked, reason = _device_blocks_trigger(
            self._client.get_scooper_detail(self.device_id),
            self._device or {},
        )
        if blocked:
            _LOGGER.info(
                "WC %s fallback skipped at timeout (%s); marking handled",
                wc.entry_id,
                reason,
            )
            self._handled_wc_ids.add(wc.entry_id)
            self._pending = None
            return

        if self._config.dry_run:
            _LOGGER.info(
                "DRY RUN: would call start for WC %s (deadline was %s, now %s)",
                wc.entry_id,
                (wc.event_at + self._config.fallback_timeout).isoformat(
                    timespec="minutes"
                ),
                now.isoformat(timespec="minutes"),
            )
        else:
            _LOGGER.info("Calling start for WC %s after fallback timeout", wc.entry_id)
            result = self._client.start_clean(self.device_id)
            _LOGGER.info("Start action response: returnCode=%s", result.get("returnCode"))

        self._handled_wc_ids.add(wc.entry_id)
        self._pending = None


def _log_type(entry: dict) -> str:
    return str(entry.get("type", "")).upper()


def _parse_log_datetime(entry: dict) -> datetime:
    date_str = entry.get("_queryDate") or date.today().isoformat()
    time_str = str(entry.get("time", "00:00"))
    hour_str, minute_str = time_str.split(":", 1)
    return datetime.combine(
        date.fromisoformat(date_str),
        dt_time(int(hour_str), int(minute_str)),
    )


def _has_run_after(wc_at: datetime, run_entries: list[dict]) -> bool:
    return any(_parse_log_datetime(entry) > wc_at for entry in run_entries)


def _is_abnormal_current_error(value: object) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text:
        return False
    return text.lower() not in {"normal", "normal operation"}


def _device_blocks_trigger(detail: dict, _device: dict) -> tuple[bool, str]:
    work_status = str(detail.get("workStatus", "")).strip()
    if work_status == WORK_STATUS_RUNNING:
        return True, "device running"
    if work_status == WORK_STATUS_NEED_RESET:
        return True, "device need_reset"

    error_list = detail.get("deviceErrorList")
    if isinstance(error_list, list) and error_list:
        return True, f"device error: deviceErrorList={error_list}"

    current_error = detail.get("currentError")
    if _is_abnormal_current_error(current_error):
        return True, f"device error: currentError={current_error}"

    return False, ""


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )


def main() -> None:
    _configure_logging()
    config = load_config()
    client = CatLinkClient(config)
    worker = FallbackWorker(config, client)

    def _shutdown(_signum: int, _frame: object) -> None:
        _LOGGER.info("Shutdown requested")
        worker.stop()

    signal.signal(signal.SIGINT, _shutdown)
    signal.signal(signal.SIGTERM, _shutdown)

    try:
        worker.run()
    except CatLinkApiError as exc:
        _LOGGER.error("Fatal error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
