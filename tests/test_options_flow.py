"""Tests for the options flow: sensor events are opt-in."""
from homeassistant import config_entries

from test_config_flow_phone import DISPATCH, run_flow_test, to_dispatch_step


async def new_entry(hass, flow):
    r = await to_dispatch_step(flow)
    await flow.async_configure(r["flow_id"], {**DISPATCH, "phone": "18135550100", "phone2": ""})
    return hass.config_entries.async_entries("noonlight")[0]


def test_sensor_events_are_off_until_switched_on(tmp_path):
    async def body(hass, flow):
        entry = await new_entry(hass, flow)
        assert "sensor_events" not in entry.options      # new and existing entries alike
        options = hass.config_entries.options
        r = await options.async_init(entry.entry_id)
        assert r["type"] == "form" and r["step_id"] == "init"
        field = next(iter(r["data_schema"].schema))
        assert str(field) == "sensor_events" and field.default() is False
        r = await options.async_configure(r["flow_id"], {"sensor_events": True})
        assert r["type"] == "create_entry"
        assert entry.options["sensor_events"] is True
        assert entry.data["phone"] == "18135550100"     # credentials untouched

        r = await options.async_init(entry.entry_id)
        assert next(iter(r["data_schema"].schema)).default() is True
        await options.async_configure(r["flow_id"], {"sensor_events": False})
        assert entry.options["sensor_events"] is False
    run_flow_test(tmp_path, body)


def test_options_open_without_config_entry_from_home_assistant(tmp_path, monkeypatch):
    """Older versions allowed by hacs.json have no OptionsFlow.config_entry."""
    monkeypatch.delattr(config_entries.OptionsFlow, "config_entry")

    async def body(hass, flow):
        entry = await new_entry(hass, flow)
        r = await hass.config_entries.options.async_init(entry.entry_id)
        assert r["type"] == "form"
    run_flow_test(tmp_path, body)
