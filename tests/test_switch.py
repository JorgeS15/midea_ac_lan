"""Tests for Midea switch entities."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, Platform
from midealan.device import DeviceType
from midealan.devices.ed import DeviceAttributes as EDAttributes

from custom_components.midea_ac_lan.switch import (
    MideaEDTeaBarBoilSwitch,
    MideaEDTeaBarChildLockSwitch,
    MideaRestoreSwitch,
    MideaSwitch,
    async_setup_entry,
)

from .helpers import DeviceFactory, InstallConfig, setup_context


async def test_async_setup_entry_filters_entities(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Only add supported, selected switches with available capabilities."""
    install_config(
        {
            "default": {"type": Platform.SWITCH, "default": True},
            "selected": {"type": Platform.SWITCH},
            "missing": {
                "type": Platform.SWITCH,
                "default": True,
                "required_attribute": "capability",
            },
            "unsupported": {
                "type": Platform.SWITCH,
                "default": True,
                "models": ["OTHER"],
            },
            "wrong": {"type": Platform.SENSOR, "default": True},
        },
    )
    device, _ = device_factory()
    hass, entry, add_entities = setup_context(device, switches=["selected"])
    await async_setup_entry(hass, entry, add_entities)
    assert [item._entity_key for item in add_entities.call_args.args[0]] == [
        "default",
        "selected",
    ]


async def test_async_setup_entry_uses_tea_bar_classes(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Use the special ED command semantics for both tea-bar controls."""
    install_config(
        {
            "tea_bar": {"type": Platform.SWITCH, "default": True},
            "tea_bar_child_lock": {"type": Platform.SWITCH, "default": True},
            "ordinary": {"type": Platform.SWITCH, "default": True},
        },
        DeviceType.ED,
    )
    device, _ = device_factory(device_type=DeviceType.ED)
    hass, entry, add_entities = setup_context(device)
    await async_setup_entry(hass, entry, add_entities)
    assert [type(item) for item in add_entities.call_args.args[0]] == [
        MideaEDTeaBarBoilSwitch,
        MideaEDTeaBarChildLockSwitch,
        MideaSwitch,
    ]


def test_switch_state_and_commands(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Read mapped values and send configured on/off commands."""
    install_config(
        {
            "mode": {
                "type": Platform.SWITCH,
                "attribute": "write_mode",
                "state_attribute": "read_mode",
                "on_value": "enabled",
                "off_value": "disabled",
            },
        },
    )
    device, values = device_factory(attributes={"read_mode": "enabled"})
    entity = MideaSwitch(device, "mode")
    assert entity.is_on
    values["read_mode"] = "disabled"
    assert not entity.is_on
    assert not entity.assumed_state
    entity.turn_on()
    entity.turn_off()
    assert device.set_attribute.call_args_list == [
        call(attr="write_mode", value="enabled"),
        call(attr="write_mode", value="disabled"),
    ]


def test_optimistic_switch_state(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Publish the last optimistic command when no report exists."""
    install_config({"power": {"type": Platform.SWITCH, "optimistic": True}})
    device, values = device_factory(attributes={"power": None})
    entity = MideaSwitch(device, "power")
    entity.schedule_update_if_running = Mock()
    assert entity.is_on is None
    assert entity.assumed_state
    entity.turn_on()
    assert entity.is_on
    entity.schedule_update_if_running.assert_not_called()
    entity.hass = Mock()
    entity.turn_on()
    entity.turn_off()
    assert not entity.is_on
    assert entity.schedule_update_if_running.call_count == 2
    detached = MideaSwitch(device, "power")
    detached.turn_off()
    values["power"] = True
    assert entity.is_on


def test_tea_bar_switches(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Map boil/dispense and child-lock attributes to switch semantics."""
    install_config(
        {
            "tea_bar": {"type": Platform.SWITCH},
            "tea_bar_child_lock": {"type": Platform.SWITCH},
        },
        DeviceType.ED,
    )
    device, values = device_factory(
        device_type=DeviceType.ED,
        attributes={
            EDAttributes.boiling: False,
            EDAttributes.dispensing: True,
            EDAttributes.child_lock: True,
        },
    )
    boil = MideaEDTeaBarBoilSwitch(device, "tea_bar")
    child_lock = MideaEDTeaBarChildLockSwitch(device, "tea_bar_child_lock")
    assert boil.is_on
    values[EDAttributes.dispensing] = False
    assert not boil.is_on
    assert child_lock.is_on
    boil.turn_on()
    boil.turn_off()
    child_lock.turn_on()
    child_lock.turn_off()
    assert device.set_attribute.call_args_list == [
        call(EDAttributes.boiling, True),
        call(EDAttributes.boiling, False),
        call(EDAttributes.child_lock, True),
        call(EDAttributes.child_lock, False),
    ]


async def test_async_setup_entry_uses_restore_switch(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Use the restoring switch only for rows that request it."""
    install_config(
        {
            "prompt_tone": {
                "type": Platform.SWITCH,
                "default": True,
                "restore_state": True,
            },
            "ordinary": {"type": Platform.SWITCH, "default": True},
        },
    )
    device, _ = device_factory()
    hass, entry, add_entities = setup_context(device)
    await async_setup_entry(hass, entry, add_entities)
    assert [type(item) for item in add_entities.call_args.args[0]] == [
        MideaRestoreSwitch,
        MideaSwitch,
    ]


def _restore_switch(
    device: Mock,
    last_state: str | None,
) -> MideaRestoreSwitch:
    """Build a restoring switch with mocked HA and recorder state."""
    entity = MideaRestoreSwitch(device, "prompt_tone")
    entity.hass = Mock()
    entity.hass.async_add_executor_job = AsyncMock(
        side_effect=lambda func, *args: func(*args),
    )
    entity.async_get_last_state = AsyncMock(
        return_value=None if last_state is None else SimpleNamespace(state=last_state),
    )
    return entity


@pytest.mark.parametrize(
    ("last_state", "current", "expected"),
    [
        (STATE_OFF, True, [call("prompt_tone", False)]),
        (STATE_ON, False, [call("prompt_tone", True)]),
        (STATE_OFF, False, []),
        (STATE_UNAVAILABLE, True, []),
        (None, True, []),
    ],
)
async def test_restore_switch_reapplies_last_state(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
    last_state: str | None,
    current: bool,
    expected: list[object],
) -> None:
    """Re-apply a restored on/off state only when it differs from the device."""
    install_config({"prompt_tone": {"type": Platform.SWITCH, "restore_state": True}})
    device, _ = device_factory(attributes={"prompt_tone": current})
    entity = _restore_switch(device, last_state)
    await entity.async_added_to_hass()
    device.register_update.assert_called_once_with(entity.update_state)
    assert device.set_attribute.call_args_list == expected


async def test_restore_switch_uses_mapped_values(
    device_factory: DeviceFactory,
    install_config: InstallConfig,
) -> None:
    """Restore through the configured on/off values and write attribute."""
    install_config(
        {
            "prompt_tone": {
                "type": Platform.SWITCH,
                "attribute": "write_tone",
                "state_attribute": "read_tone",
                "on_value": "enabled",
                "off_value": "disabled",
                "restore_state": True,
            },
        },
    )
    device, _ = device_factory(attributes={"read_tone": "enabled"})
    entity = _restore_switch(device, STATE_OFF)
    await entity.async_added_to_hass()
    assert device.set_attribute.call_args_list == [call("write_tone", "disabled")]
