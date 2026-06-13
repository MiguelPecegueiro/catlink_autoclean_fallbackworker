"""Tests for fallback worker device-state guards."""

from catlink_fallback.worker import _device_blocks_trigger


def test_blocks_when_running() -> None:
    blocked, reason = _device_blocks_trigger({"workStatus": "01"}, {})
    assert blocked is True
    assert reason == "device running"


def test_blocks_when_need_reset() -> None:
    blocked, reason = _device_blocks_trigger({"workStatus": "02"}, {})
    assert blocked is True
    assert reason == "device need_reset"


def test_does_not_block_on_telemetry_current_message() -> None:
    blocked, reason = _device_blocks_trigger(
        {"workStatus": "00", "currentMessage": "100% 28℃ 56RH%"},
        {},
    )
    assert blocked is False
    assert reason == ""


def test_does_not_block_on_telemetry_current_error_message() -> None:
    blocked, reason = _device_blocks_trigger(
        {"workStatus": "00"},
        {"currentErrorMessage": "100% 28℃ 56RH%"},
    )
    assert blocked is False
    assert reason == ""


def test_blocks_on_device_error_list() -> None:
    errors = [{"errkey": "left_knob_abnormal"}]
    blocked, reason = _device_blocks_trigger(
        {"workStatus": "00", "deviceErrorList": errors},
        {},
    )
    assert blocked is True
    assert "deviceErrorList" in reason


def test_blocks_on_abnormal_current_error() -> None:
    blocked, reason = _device_blocks_trigger(
        {"workStatus": "00", "currentError": "Litter full"},
        {},
    )
    assert blocked is True
    assert reason == "device error: currentError=Litter full"


def test_does_not_block_on_normal_current_error() -> None:
    blocked, reason = _device_blocks_trigger(
        {"workStatus": "00", "currentError": "Normal"},
        {},
    )
    assert blocked is False
    assert reason == ""


def test_does_not_block_when_idle_and_no_errors() -> None:
    blocked, reason = _device_blocks_trigger({"workStatus": "00"}, {})
    assert blocked is False
    assert reason == ""
