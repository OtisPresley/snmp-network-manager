import asyncio
import os
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

if "homeassistant" not in sys.modules:
    mock_vol = MagicMock()
    mock_vol.Required = lambda x, **kwargs: x
    mock_vol.Optional = lambda x, **kwargs: x
    mock_vol.Any = lambda *x, **kwargs: MagicMock()
    mock_vol.Coerce = lambda x: x
    sys.modules.setdefault("voluptuous", mock_vol)

    ha = types.ModuleType("homeassistant")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = MagicMock
    ha_core.callback = lambda f: f

    ha_components = types.ModuleType("homeassistant.components")
    ha_components.__path__ = []
    ha_components_ws = types.ModuleType("homeassistant.components.websocket_api")
    ha_components_ws.websocket_command = lambda schema: lambda f: f
    ha_components_ws.require_admin = lambda f: f
    ha_components_ws.async_response = lambda f: f
    ha_components_ws.ActiveConnection = MagicMock
    ha_components.websocket_api = ha_components_ws

    ha_components_http = types.ModuleType("homeassistant.components.http")
    ha_components_http.StaticPathConfig = MagicMock
    ha_components.http = ha_components_http

    ha_components_dt = types.ModuleType("homeassistant.components.device_tracker")
    ha_components_dt.SourceType = MagicMock()
    ha_components_dt.TrackerEntity = object
    ha_components_dt.ScannerEntity = object

    ha_config_entries = types.ModuleType("homeassistant.config_entries")
    ha_config_entries.ConfigEntry = MagicMock

    mock_cv = MagicMock()
    mock_cv.config_entry_only_config_schema = lambda domain: MagicMock()

    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_helpers.__path__ = []
    ha_helpers.device_registry = MagicMock()
    ha_helpers.entity_registry = MagicMock()
    ha_helpers.storage = MagicMock()
    ha_helpers.config_validation = mock_cv

    ha_helpers_dr = types.ModuleType("homeassistant.helpers.device_registry")
    ha_helpers_er = types.ModuleType("homeassistant.helpers.entity_registry")
    ha_helpers_storage = types.ModuleType("homeassistant.helpers.storage")
    ha_helpers_storage.Store = MagicMock
    ha_helpers_cv = mock_cv
    ha_helpers_dispatcher = types.ModuleType("homeassistant.helpers.dispatcher")
    ha_helpers_dispatcher.async_dispatcher_connect = MagicMock()
    ha_helpers_ep = types.ModuleType("homeassistant.helpers.entity_platform")
    ha_helpers_ep.AddEntitiesCallback = MagicMock

    sys.modules["homeassistant"] = ha
    sys.modules["homeassistant.core"] = ha_core
    sys.modules["homeassistant.components"] = ha_components
    sys.modules["homeassistant.components.websocket_api"] = ha_components_ws
    sys.modules["homeassistant.components.http"] = ha_components_http
    sys.modules["homeassistant.components.device_tracker"] = ha_components_dt
    sys.modules["homeassistant.config_entries"] = ha_config_entries
    sys.modules["homeassistant.helpers"] = ha_helpers
    sys.modules["homeassistant.helpers.device_registry"] = ha_helpers_dr
    sys.modules["homeassistant.helpers.entity_registry"] = ha_helpers_er
    sys.modules["homeassistant.helpers.storage"] = ha_helpers_storage
    sys.modules["homeassistant.helpers.config_validation"] = ha_helpers_cv
    sys.modules["homeassistant.helpers.dispatcher"] = ha_helpers_dispatcher
    sys.modules["homeassistant.helpers.entity_platform"] = ha_helpers_ep

from custom_components.snmp_network_manager import device_tracker as dt_mod
from custom_components.snmp_network_manager.const import DOMAIN


class TestSnmpDeviceTracker(unittest.TestCase):
    def setUp(self):
        self.dev_reg = MagicMock()
        self.dev_reg.devices = []
        self.patcher_dr = patch.object(dt_mod.dr, "async_get", return_value=self.dev_reg)
        self.patcher_dr.start()
        self.addCleanup(self.patcher_dr.stop)

    def test_base_class_and_enabled_default(self):
        self.assertIs(dt_mod.SnmpDeviceTracker.__bases__[0], dt_mod.ScannerEntity)
        self.assertTrue(dt_mod.SnmpDeviceTracker._attr_entity_registry_enabled_default)

    def test_is_connected_and_initial_state_mapping(self):
        up_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:FF", "name": "Up Host", "ip": "10.0.0.10", "state": "up"},
        )
        self.assertTrue(up_tracker.is_connected)
        self.assertEqual(up_tracker._state, "home")

        missing_state_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:01", "name": "Default Host"},
        )
        self.assertTrue(missing_state_tracker.is_connected)
        self.assertEqual(missing_state_tracker._state, "home")

        down_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:02", "name": "Down Host", "state": "down"},
        )
        self.assertFalse(down_tracker.is_connected)
        self.assertEqual(down_tracker._state, "not_home")

        away_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:03", "name": "Away Host", "state": "away"},
        )
        self.assertFalse(away_tracker.is_connected)
        self.assertEqual(away_tracker._state, "not_home")

    def test_unique_id_keeps_legacy_format(self):
        tracker = dt_mod.SnmpDeviceTracker(
            "entry_abc",
            {"mac": "AA:BB:CC:DD:EE:FF", "name": "Laptop"},
        )
        self.assertEqual(tracker.unique_id, "entry_abc_tracker_aabbccddeeff")
        self.assertEqual(tracker._attr_mac_address, "aa:bb:cc:dd:ee:ff")

    def test_ip_address_attr_none_when_unknown(self):
        unknown_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:FF", "ip": "Unknown"},
        )
        self.assertIsNone(unknown_tracker._attr_ip_address)

        missing_ip_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:01"},
        )
        self.assertIsNone(missing_ip_tracker._attr_ip_address)

        known_ip_tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {"mac": "AA:BB:CC:DD:EE:02", "ip": "192.168.1.50"},
        )
        self.assertEqual(known_ip_tracker._attr_ip_address, "192.168.1.50")

    def test_extra_state_attributes_unchanged(self):
        tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {
                "mac": "aa:bb:cc:dd:ee:ff",
                "name": "Server",
                "ip": "10.0.0.5",
                "switch_name": "Core Switch",
                "port_name": "Gi1/0/1",
            },
        )
        self.assertEqual(
            tracker.extra_state_attributes,
            {
                "mac": "AA:BB:CC:DD:EE:FF",
                "ip": "10.0.0.5",
                "switch": "Core Switch",
                "port": "Gi1/0/1",
            },
        )
        self.assertEqual(tracker.source_type, dt_mod.SourceType.ROUTER)

    def test_snapshot_prepopulate_passes_state(self):
        hass = MagicMock()
        engine = MagicMock()
        engine.get_last_snapshot = AsyncMock(
            return_value={
                "graph": {
                    "nodes": {
                        "endpoint:AA:BB:CC:DD:EE:11": {
                            "kind": "endpoint",
                            "attrs": {
                                "mac": "AA:BB:CC:DD:EE:11",
                                "name": "Offline Box",
                                "ip": "Unknown",
                                "state": "down",
                            },
                        },
                        "endpoint:AA:BB:CC:DD:EE:22": {
                            "kind": "endpoint",
                            "attrs": {
                                "mac": "AA:BB:CC:DD:EE:22",
                                "name": "Online Box",
                                "ip": "10.0.0.22",
                                "state": "up",
                            },
                        },
                        "switch:core": {
                            "kind": "switch",
                            "attrs": {"name": "Core Switch"},
                        },
                    },
                    "edges": [
                        {
                            "src": "endpoint:AA:BB:CC:DD:EE:11",
                            "dst": "switch:core",
                            "attrs": {"bridge_port": "Gi1/0/2"},
                        }
                    ],
                }
            }
        )
        hass.data = {DOMAIN: {"entry_1": engine}}
        entry = MagicMock()
        entry.entry_id = "entry_1"
        added = []

        asyncio.run(dt_mod.async_setup_entry(hass, entry, added.extend))

        self.assertEqual(len(added), 2)
        by_mac = {t._mac: t for t in added}
        self.assertFalse(by_mac["AA:BB:CC:DD:EE:11"].is_connected)
        self.assertIsNone(by_mac["AA:BB:CC:DD:EE:11"]._attr_ip_address)
        self.assertTrue(by_mac["AA:BB:CC:DD:EE:22"].is_connected)
        self.assertEqual(by_mac["AA:BB:CC:DD:EE:22"]._attr_ip_address, "10.0.0.22")


if __name__ == "__main__":
    unittest.main()
