import os
import sys
import types
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

# Mock voluptuous
mock_vol = MagicMock()
mock_vol.Required = lambda x, **kwargs: x
mock_vol.Optional = lambda x, **kwargs: x
mock_vol.Any = lambda *x, **kwargs: MagicMock()
mock_vol.Coerce = lambda x: x
sys.modules['voluptuous'] = mock_vol

# Define mock classes to put in sys.modules before any imports
class MockHomeAssistant:
    def __init__(self):
        self.states = MagicMock()
        self.config = MagicMock()
        self.config.components = []
    
    def is_running(self) -> bool:
        return True

    async def async_add_executor_job(self, target, *args):
        return target(*args)

class MockStore:
    def __init__(self, *args, **kwargs):
        pass
    async def async_load(self):
        return {}
    async def async_save(self, data):
        pass

mock_dr = MagicMock()
mock_er = MagicMock()

mock_storage = MagicMock()
mock_storage.Store = MockStore

mock_cv = MagicMock()
mock_cv.config_entry_only_config_schema = lambda domain: MagicMock()

# Setup modules using types.ModuleType for full Python import machinery compatibility
ha = types.ModuleType("homeassistant")
ha_core = types.ModuleType("homeassistant.core")
ha_core.HomeAssistant = MockHomeAssistant
ha_core.callback = lambda f: f

ha_components = types.ModuleType("homeassistant.components")
ha_components.__path__ = []
ha_components_ws = types.ModuleType("homeassistant.components.websocket_api")
ha_components_ws.websocket_command = lambda schema: lambda f: f
ha_components_ws.require_admin = lambda f: f
ha_components_ws.async_response = lambda f: f
ha_components_ws.ActiveConnection = MagicMock

ha_components_http = types.ModuleType("homeassistant.components.http")
ha_components_http.StaticPathConfig = MagicMock

ha_components_dt = types.ModuleType("homeassistant.components.device_tracker")
ha_components_dt.SourceType = MagicMock()
ha_components_dt.TrackerEntity = object
ha_components_dt.ScannerEntity = object

ha_config_entries = types.ModuleType("homeassistant.config_entries")
ha_config_entries.ConfigEntry = MagicMock

ha_helpers = types.ModuleType("homeassistant.helpers")
ha_helpers.__path__ = []
ha_helpers.device_registry = mock_dr
ha_helpers.entity_registry = mock_er
ha_helpers.storage = mock_storage
ha_helpers.config_validation = mock_cv

ha_helpers_dr = types.ModuleType("homeassistant.helpers.device_registry")
ha_helpers_er = types.ModuleType("homeassistant.helpers.entity_registry")
ha_helpers_storage = types.ModuleType("homeassistant.helpers.storage")
ha_helpers_storage.Store = MockStore
ha_helpers_cv = mock_cv
ha_helpers_dispatcher = types.ModuleType("homeassistant.helpers.dispatcher")
ha_helpers_dispatcher.async_dispatcher_connect = MagicMock()
ha_helpers_ep = types.ModuleType("homeassistant.helpers.entity_platform")
ha_helpers_ep.AddEntitiesCallback = MagicMock

sys.modules['homeassistant'] = ha
sys.modules['homeassistant.core'] = ha_core
sys.modules['homeassistant.components'] = ha_components
sys.modules['homeassistant.components.websocket_api'] = ha_components_ws
sys.modules['homeassistant.components.http'] = ha_components_http
sys.modules['homeassistant.components.device_tracker'] = ha_components_dt
sys.modules['homeassistant.config_entries'] = ha_config_entries
sys.modules['homeassistant.helpers'] = ha_helpers
sys.modules['homeassistant.helpers.device_registry'] = ha_helpers_dr
sys.modules['homeassistant.helpers.entity_registry'] = ha_helpers_er
sys.modules['homeassistant.helpers.storage'] = ha_helpers_storage
sys.modules['homeassistant.helpers.config_validation'] = ha_helpers_cv
sys.modules['homeassistant.helpers.dispatcher'] = ha_helpers_dispatcher
sys.modules['homeassistant.helpers.entity_platform'] = ha_helpers_ep

from custom_components.snmp_network_manager.topology import (  # noqa: E402
    find_correlated_device,
    get_all_device_entities,
    get_primary_device,
    is_generic_placeholder_name,
    resolve_device_state,
)

class MockDevice:
    def __init__(self, id, name, connections=None, identifiers=None, manufacturer=None, model=None, composite_device_id=None, composite_primary_config_entry=None):
        self.id = id
        self.name = name
        self.connections = connections or set()
        self.identifiers = identifiers or set()
        self.manufacturer = manufacturer
        self.model = model
        self.config_entries = set()
        self.name_by_user = None
        self.composite_device_id = composite_device_id
        self.composite_primary_config_entry = composite_primary_config_entry

class MockEntity:
    def __init__(self, entity_id, device_id, platform, unique_id, domain=None, device_class=None):
        self.entity_id = entity_id
        self.device_id = device_id
        self.platform = platform
        self.unique_id = unique_id
        self.domain = domain or entity_id.split(".")[0]
        self.device_class = device_class

class MockDeviceRegistryItems(dict):
    def __iter__(self):
        return iter(self.values())


class TestCorrelation(unittest.TestCase):
    def setUp(self):
        self.hass = MockHomeAssistant()
        
        # Reset mock registries
        self.devices = MockDeviceRegistryItems()
        self.entities = {}
        
        # Configure registry mocks
        self.dev_reg = MagicMock()
        self.dev_reg.devices = self.devices
        self.dev_reg.async_get = lambda dev_id: self.devices.get(dev_id)
        self.dev_reg.async_get_devices_for_composite_device_id = lambda comp_id: [d for d in self.devices.values() if getattr(d, 'composite_device_id', None) == comp_id or d.id == comp_id]
        mock_dr.async_get.return_value = self.dev_reg
        
        self.ent_reg = MagicMock()
        self.ent_reg.entities = self.entities
        self.ent_reg.async_get = lambda ent_id: self.entities.get(ent_id)
        self.ent_reg.async_entries_for_device = lambda did, include_disabled_entities=False: [e for e in self.entities.values() if e.device_id == did]
        mock_er.async_entries_for_device = lambda ent_reg, did, include_disabled_entities=False: [e for e in self.entities.values() if e.device_id == did]
        mock_er.async_get.return_value = self.ent_reg

    def test_correlation_by_mac_connection(self):
        # Device with MAC connection
        device = MockDevice("dev_1", "Test Device", connections={("mac", "aa:bb:cc:dd:ee:ff")})
        self.devices["dev_1"] = device
        
        res = find_correlated_device(self.hass, "aa:bb:cc:dd:ee:ff", "192.168.1.50", "Test-Device")
        self.assertEqual(res, device)

    def test_correlation_by_mac_identifier(self):
        # Device with MAC identifier
        device = MockDevice("dev_2", "Test Device 2", identifiers={("unifi", "aa:bb:cc:dd:ee:02")})
        self.devices["dev_2"] = device
        
        res = find_correlated_device(self.hass, "aa:bb:cc:dd:ee:02", "192.168.1.51", "Test-Device-2")
        self.assertEqual(res, device)

    def test_correlation_by_name_exact(self):
        # Device with matching normalized name
        device = MockDevice("dev_3", "My Living Room Speaker")
        self.devices["dev_3"] = device
        
        res = find_correlated_device(self.hass, None, None, "my-living-room-speaker")
        self.assertEqual(res, device)

    def test_dynamic_heuristic_substring_match(self):
        # Device representing a cloud device with a serial number in identifiers
        # E.g. Ecobee thermostat with identifier "123456789012"
        ecobee_device = MockDevice(
            "dev_ecobee", 
            "Downstairs Thermostat", 
            identifiers={("ecobee", "123456789012")}
        )
        self.devices["dev_ecobee"] = ecobee_device
        
        # SNMP name contains the serial number: "ecobee-123456789012"
        res = find_correlated_device(self.hass, None, None, "ecobee-123456789012")
        self.assertEqual(res, ecobee_device)

    def test_dynamic_heuristic_short_identifier_ignored(self):
        # Short identifier that could cause false positives (e.g. "123")
        false_device = MockDevice(
            "dev_false", 
            "False Match Device", 
            identifiers={("other_integration", "123")}
        )
        self.devices["dev_false"] = false_device
        
        res = find_correlated_device(self.hass, None, None, "ecobee-123")
        self.assertIsNone(res)

    def test_composite_device_resolution(self):
        # An empty split child device matched by MAC
        child_dev = MockDevice(
            "child_dev",
            "Hallway 1",
            identifiers={("snmp_network_manager", "78:1c:3c:d0:21:b4"), ("xsense", "SERIAL123")},
            manufacturer="X-Sense",
            model="SC07-WX",
            composite_device_id="comp_123",
            composite_primary_config_entry="entry_xsense",
        )
        child_dev.config_entries = {"entry_unifi"}
        
        # Primary device holding the actual entities
        primary_dev = MockDevice(
            "primary_dev",
            "Hallway 1",
            identifiers={("xsense", "SERIAL123")},
            manufacturer="X-Sense",
            model="SC07-WX",
            composite_device_id="comp_123",
            composite_primary_config_entry="entry_xsense",
        )
        primary_dev.config_entries = {"entry_xsense"}
        
        self.devices["child_dev"] = child_dev
        self.devices["primary_dev"] = primary_dev
        
        # Add entities to primary device
        battery_ent = MockEntity("sensor.hallway_1_battery", "primary_dev", "xsense", "u_batt", device_class="battery")
        self.entities[battery_ent.entity_id] = battery_ent
        
        # Correlating by MAC should return the primary device with entities
        res = find_correlated_device(self.hass, "78:1c:3c:d0:21:b4", "10.0.12.155", "Hallway 1")
        self.assertEqual(res.id, "primary_dev")
        
        # And get_all_device_entities should include entities from primary_dev
        all_ents = get_all_device_entities(self.ent_reg, self.dev_reg, child_dev)
        self.assertEqual(len(all_ents), 1)
        self.assertEqual(all_ents[0].entity_id, "sensor.hallway_1_battery")

    def test_resolve_device_state_battery_device(self):
        # Battery-powered device tracked by HA as available
        dev = MockDevice("dev_battery", "Hallway 1")
        battery_ent = MockEntity("sensor.hallway_1_battery", "dev_battery", "xsense", "u_batt", device_class="battery")
        
        mock_batt_state = MagicMock()
        mock_batt_state.state = "100"
        mock_batt_state.attributes = {"device_class": "battery"}
        self.hass.states.get = lambda eid: mock_batt_state
        
        state = resolve_device_state(self.hass, dev, [battery_ent], "down")
        self.assertEqual(state, "asleep")

    def test_resolve_device_state_unavailable_device(self):
        # Device whose entities are all unavailable in HA
        dev = MockDevice("dev_unavail", "Disconnected Device")
        unavail_ent = MockEntity("sensor.test_sensor", "dev_unavail", "test", "u_unavail")
        
        mock_unavail_state = MagicMock()
        mock_unavail_state.state = "unavailable"
        mock_unavail_state.attributes = {}
        self.hass.states.get = lambda eid: mock_unavail_state
        
        state = resolve_device_state(self.hass, dev, [unavail_ent], "down")
        self.assertEqual(state, "down")

    def test_resolve_device_state_standby_device(self):
        # TV / media player reporting off / standby in HA
        dev = MockDevice("dev_tv", "Living Room TV")
        tv_ent = MockEntity("media_player.living_room_tv", "dev_tv", "sony", "u_tv")
        
        mock_tv_state = MagicMock()
        mock_tv_state.state = "off"
        mock_tv_state.attributes = {}
        self.hass.states.get = lambda eid: mock_tv_state
        
        state = resolve_device_state(self.hass, dev, [tv_ent], "down")
        self.assertEqual(state, "asleep")

    def test_resolve_device_state_active_ac_device(self):
        # Smart switch / plug actively on in HA
        dev = MockDevice("dev_plug", "Kitchen Plug")
        plug_ent = MockEntity("switch.kitchen_plug", "dev_plug", "tplink", "u_plug")
        
        mock_plug_state = MagicMock()
        mock_plug_state.state = "on"
        mock_plug_state.attributes = {}
        self.hass.states.get = lambda eid: mock_plug_state
        
        state = resolve_device_state(self.hass, dev, [plug_ent], "down")
        self.assertEqual(state, "up")

    def test_correlation_waterguru_avoid_hacs(self):
        # Dummy HACS repository device with exact name "WaterGuru"
        hacs_dev = MockDevice("hacs_dev", "WaterGuru", identifiers={("hacs", "123456")})
        # Real hardware device with manufacturer "WaterGuru" and name "WaterGuru Pool"
        hw_dev = MockDevice(
            "waterguru_pool",
            "WaterGuru Pool",
            identifiers={("waterguru", "pod_uuid_123")},
            manufacturer="WaterGuru",
            model="SENSE",
        )
        self.devices["hacs_dev"] = hacs_dev
        self.devices["waterguru_pool"] = hw_dev

        # Endpoint with name "WaterGuru" should ignore the HACS device and match the real pool hardware device
        matched = find_correlated_device(self.hass, None, None, "WaterGuru")
        self.assertIsNotNone(matched)
        self.assertEqual(matched.id, "waterguru_pool")

        # Battery entity on the hardware device
        battery_ent = MockEntity("sensor.waterguru_pool_battery", "waterguru_pool", "waterguru", "u_bat", device_class="battery")
        mock_state = MagicMock()
        mock_state.state = "85"
        mock_state.attributes = {"device_class": "battery", "battery_level": 85}
        self.hass.states.get = lambda eid: mock_state

        # When offline on SNMP, the battery device should resolve to "asleep"
        state = resolve_device_state(self.hass, matched, [battery_ent], "down")
        self.assertEqual(state, "asleep")

    def test_correlation_lock_fuzzy_matching(self):
        # Hardware lock device in HA named "Front Door"
        lock_dev = MockDevice(
            "front_door_lock",
            "Front Door",
            identifiers={("schlage", "schlage_uuid_123")},
            manufacturer="Schlage",
            model="be499WB2",
        )
        self.devices["front_door_lock"] = lock_dev

        # Network node named "Front Door Lock" should match HA device "Front Door"
        matched = find_correlated_device(self.hass, None, None, "Front Door Lock")
        self.assertIsNotNone(matched)
        self.assertEqual(matched.id, "front_door_lock")

    def test_mobile_phone_online_on_wifi(self):
        # Mobile phone connected to Wi-Fi
        phone_dev = MockDevice("dev_phone", "Jamie's Phone", model="Pixel 10 Pro XL")
        gps_tracker = MockEntity("device_tracker.jamie_s_phone", "dev_phone", "mobile_app", "u_gps")
        wifi_sensor = MockEntity("sensor.jamie_s_phone_wi_fi_connection", "dev_phone", "mobile_app", "u_wifi")

        def mock_get(eid):
            m = MagicMock()
            if eid == "device_tracker.jamie_s_phone":
                m.state = "home"
                m.attributes = {"source_type": "gps"}
            elif eid == "sensor.jamie_s_phone_wi_fi_connection":
                m.state = "otispresley.com"
                m.attributes = {}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, phone_dev, [gps_tracker, wifi_sensor], "up")
        self.assertEqual(state, "up")

    def test_mobile_phone_away_when_wifi_off_on_cellular_at_home(self):
        # Phone at home via GPS, but Wi-Fi turned off (<not connected>) and on cellular
        phone_dev = MockDevice("dev_phone", "Jamie's Phone", model="Pixel 10 Pro XL")
        gps_tracker = MockEntity("device_tracker.jamie_s_phone", "dev_phone", "mobile_app", "u_gps")
        wifi_sensor = MockEntity("sensor.jamie_s_phone_wi_fi_connection", "dev_phone", "mobile_app", "u_wifi")
        net_sensor = MockEntity("sensor.jamie_s_phone_network_type", "dev_phone", "mobile_app", "u_net")

        def mock_get(eid):
            m = MagicMock()
            if eid == "device_tracker.jamie_s_phone":
                m.state = "home"
                m.attributes = {"source_type": "gps"}
            elif eid == "sensor.jamie_s_phone_wi_fi_connection":
                m.state = "<not connected>"
                m.attributes = {}
            elif eid == "sensor.jamie_s_phone_network_type":
                m.state = "cellular"
                m.attributes = {}
            return m

        self.hass.states.get = mock_get
        # Even if SNMP cache is down or up, phone reports disconnected Wi-Fi / cellular -> away
        state = resolve_device_state(self.hass, phone_dev, [gps_tracker, wifi_sensor, net_sensor], "down")
        self.assertEqual(state, "away")

    def test_mobile_phone_away_via_router_tracker(self):
        # Phone at home via GPS, but UniFi router tracker shows not_home
        phone_dev = MockDevice("dev_phone", "Jamie's Phone", model="Pixel 10 Pro XL")
        gps_tracker = MockEntity("device_tracker.jamie_s_phone", "dev_phone", "mobile_app", "u_gps")
        unifi_tracker = MockEntity("device_tracker.pixel_10_pro_xl_2", "dev_phone", "unifi", "u_unifi")

        def mock_get(eid):
            m = MagicMock()
            if eid == "device_tracker.jamie_s_phone":
                m.state = "home"
                m.attributes = {"source_type": "gps"}
            elif eid == "device_tracker.pixel_10_pro_xl_2":
                m.state = "not_home"
                m.attributes = {"source_type": "router"}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, phone_dev, [gps_tracker, unifi_tracker], "down")
        self.assertEqual(state, "away")

    def test_mobile_phone_away_via_gps(self):
        # Phone physically away from home (GPS not_home)
        phone_dev = MockDevice("dev_phone", "Jamie's Phone", model="Pixel 10 Pro XL")
        gps_tracker = MockEntity("device_tracker.jamie_s_phone", "dev_phone", "mobile_app", "u_gps")

        def mock_get(eid):
            m = MagicMock()
            if eid == "device_tracker.jamie_s_phone":
                m.state = "not_home"
                m.attributes = {"source_type": "gps"}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, phone_dev, [gps_tracker], "down")
        self.assertEqual(state, "away")

    def test_mobile_phone_down_when_unavailable(self):
        # Phone completely unavailable (powered off / dead battery)
        phone_dev = MockDevice("dev_phone", "Jamie's Phone", model="Pixel 10 Pro XL")
        gps_tracker = MockEntity("device_tracker.jamie_s_phone", "dev_phone", "mobile_app", "u_gps")

        def mock_get(eid):
            m = MagicMock()
            m.state = "unavailable"
            m.attributes = {"source_type": "gps"}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, phone_dev, [gps_tracker], "down")
        self.assertEqual(state, "down")

    def test_laptop_without_mobile_app_down_when_router_not_home(self):
        # Laptop without HA companion app/GPS whose router tracker is not_home -> down (not away)
        laptop_dev = MockDevice("dev_laptop", "Amy Worklaptop")
        unifi_tracker = MockEntity("device_tracker.amy_worklaptop_wifi", "dev_laptop", "unifi", "u_unifi")

        def mock_get(eid):
            m = MagicMock()
            m.state = "not_home"
            m.attributes = {"source_type": "router"}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, laptop_dev, [unifi_tracker], "down")
        self.assertEqual(state, "down")

    def test_phone_without_mobile_app_down_when_router_not_home_even_if_stale_arp(self):
        # Phone without HA companion app/GPS whose router tracker is not_home -> down even if stale ARP says up
        phone_dev = MockDevice("dev_workphone", "Jamie Workphone")
        unifi_tracker = MockEntity("device_tracker.jamie_workphone", "dev_workphone", "unifi", "u_unifi")

        def mock_get(eid):
            m = MagicMock()
            m.state = "not_home"
            m.attributes = {"source_type": "router"}
            return m

        self.hass.states.get = mock_get
        state = resolve_device_state(self.hass, phone_dev, [unifi_tracker], "up")
        self.assertEqual(state, "down")

    def test_find_correlated_device_ignores_service_entries(self):
        # Service entry (e.g. UniFi WLAN "otispresley.com") must not match physical gateway "hades.otispresley.com"
        wlan_service = MockDevice("unifi_wlan", "otispresley.com", manufacturer="Ubiquiti Networks", model="UniFi WLAN")
        wlan_service.entry_type = "service"
        wlan_service.identifiers = {("unifi", "62e704fa7d321d0019790103")}

        pfsense_gw = MockDevice("pfsense_gw", "Hades", manufacturer="netgate", model="pfSense")
        pfsense_gw.entry_type = None
        pfsense_gw.identifiers = {("pfsense", "bc501f67f8565c3bdc18")}

        self.dev_reg.devices = [wlan_service, pfsense_gw]
        matched = find_correlated_device(self.hass, "", "10.0.12.254", "hades.otispresley.com")
        self.assertNotEqual(matched.id if matched else None, "unifi_wlan")

    def test_read_local_arp_executor(self):
        import asyncio
        from unittest.mock import patch, mock_open
        from custom_components.snmp_network_manager.topology import read_local_arp

        sample_arp = "IP address HW type Flags HW address Mask Device\n10.0.12.50 0x1 0x2 AA:BB:CC:DD:EE:FF * eth0\n"
        with patch("builtins.open", mock_open(read_data=sample_arp)):
            arp = asyncio.run(self.hass.async_add_executor_job(read_local_arp))
            self.assertEqual(arp.get("AA:BB:CC:DD:EE:FF"), "10.0.12.50")

    def test_non_string_identifiers_and_connections_do_not_crash(self):
        import asyncio
        from custom_components.snmp_network_manager import TopologyEngine, websocket_get_topology

        int_dev = MockDevice(
            id="int_dev",
            name="Grandstream Switch",
            connections=[("mac", 12345), ("mac", None)],
            identifiers=[("other_domain", 999), ("snmp_switch_manager", None)],
        )
        self.dev_reg.devices = [int_dev]

        # Should not raise AttributeError: 'int' object has no attribute 'upper'
        matched = find_correlated_device(self.hass, "AA:BB:CC:DD:EE:FF", "10.0.12.99", "Grandstream")
        self.assertIsNone(matched)

        engine = MagicMock(spec=TopologyEngine)
        engine.store = MagicMock()
        async def _empty_load():
            return {}
        async def _last_snapshot():
            return {
                "graph": {
                    "nodes": {
                        "n1": {"kind": "device", "attrs": {"mac": 12345, "name": "Switch"}}
                    }
                }
            }
        engine.store.async_load = _empty_load
        engine.get_last_snapshot = _last_snapshot
        self.hass.data = {"snmp_network_manager": {"engine": engine}}
        conn = MagicMock()
        asyncio.run(websocket_get_topology(self.hass, conn, {"id": 1, "type": "snmp_network_manager/get_topology"}))
        conn.send_result.assert_called_once()

    def test_non_string_entity_unique_id_and_helpers(self):
        from custom_components.snmp_network_manager.topology import (
            format_friendly_name,
            normalize_mac,
            normalize_name,
        )

        int_ent = MockEntity("sensor.int_uid", "int_dev", "upnp", 98765)
        self.entities[int_ent.entity_id] = int_ent
        int_dev = MockDevice(
            id="int_dev",
            name=None,
            connections={("mac", 54321)},
            identifiers={("upnp", 12345)},
        )
        self.devices["int_dev"] = int_dev

        self.assertIsNone(find_correlated_device(self.hass, "AA:BB:CC:DD:EE:FF", "10.0.12.99", "Router"))
        self.assertEqual(normalize_mac(12345), "12345")
        self.assertEqual(normalize_mac(None), "")
        self.assertEqual(normalize_mac(True), "")
        self.assertEqual(normalize_name(12345), "12345")
        self.assertEqual(format_friendly_name(12345), "12345")

    def test_parse_mac_and_parse_ip_binary_pysnmp_values(self):
        from custom_components.snmp_network_manager.topology import parse_ip, parse_mac

        class FakeOctetString:
            def __init__(self, raw: bytes, pretty: str = ""):
                self._raw = raw
                self._pretty = pretty

            def asOctets(self):
                return self._raw

            def prettyPrint(self):
                return self._pretty

            def __str__(self):
                return self._raw.decode("latin-1")

        # Binary MAC starting with 0x20 (space) and ending with 0x0A (newline)
        ws_mac = FakeOctetString(b"\x20\xa4\x3c\x11\x22\x0a", "0x20a43c11220a")
        self.assertEqual(parse_mac(ws_mac), "20:A4:3C:11:22:0A")
        self.assertEqual(parse_mac("0x186472001122"), "18:64:72:00:11:22")
        self.assertEqual(parse_mac(12345), "")

        # PySNMP IpAddress whose __str__() is raw 4-byte Latin-1
        ip_obj = FakeOctetString(b"\xc0\xa8\x0a\x32", "192.168.10.50")
        self.assertEqual(parse_ip(ip_obj), "192.168.10.50")
        self.assertEqual(parse_ip("10.0.12.1"), "10.0.12.1")
        self.assertEqual(parse_ip(12345), "")

    def test_resolve_lldp_local_port_cisco_ios_xe(self):
        from custom_components.snmp_network_manager.topology import resolve_lldp_local_port

        ifname_map = {10105: "Gi1/0/5"}
        ifdescr_map = {10105: "GigabitEthernet1/0/5"}
        baseport_map = {5: 10105}

        # Direct match via lldpLocPortId
        port_key, display, if_idx = resolve_lldp_local_port(
            5, {5: "Gi1/0/5"}, {5: "GigabitEthernet1/0/5"}, ifname_map, ifdescr_map, baseport_map
        )
        self.assertEqual((port_key, display, if_idx), ("Gi1/0/5", "Gi1/0/5", 10105))

        # Match via lldpLocPortDesc when lldpLocPortId is absent
        port_key2, display2, if_idx2 = resolve_lldp_local_port(
            5, {}, {5: "GigabitEthernet1/0/5"}, ifname_map, ifdescr_map, {}
        )
        self.assertEqual((port_key2, display2, if_idx2), ("Gi1/0/5", "Gi1/0/5", 10105))

        # Fallback via dot1dBasePortIfIndex when lldpLocPortTable is empty
        port_key3, display3, if_idx3 = resolve_lldp_local_port(
            5, {}, {}, ifname_map, {}, baseport_map
        )
        self.assertEqual((port_key3, display3, if_idx3), ("Gi1/0/5", "Gi1/0/5", 10105))

    def test_multi_nic_does_not_cross_bind_to_conflicting_mac_device(self):
        from custom_components.snmp_network_manager.topology import has_conflicting_mac

        # HA device_tracker bound to the Wi-Fi NIC only
        wifi_tracker_dev = MockDevice(
            id="laptop_wifi_dev",
            name="Amy Worklaptop",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "40:c7:3c:45:d5:71")},
            identifiers={("unifi", "40:c7:3c:45:d5:71")},
        )
        self.devices["laptop_wifi_dev"] = wifi_tracker_dev
        tracker_ent = MockEntity(
            "device_tracker.usintalphdb4n94",
            "laptop_wifi_dev",
            "unifi",
            "40:c7:3c:45:d5:71",
        )
        self.entities[tracker_ent.entity_id] = tracker_ent

        mock_state = MagicMock()
        mock_state.entity_id = "device_tracker.usintalphdb4n94"
        mock_state.state = "home"
        mock_state.attributes = {"ip": "10.0.12.231"}
        self.hass.states.async_all.return_value = [mock_state]

        # Wi-Fi NIC matches its own tracker cleanly
        self.assertFalse(has_conflicting_mac(wifi_tracker_dev, "40C73C45D571"))
        matched_wifi = find_correlated_device(
            self.hass, "40:C7:3C:45:D5:71", "10.0.12.231", "Amy Worklaptop"
        )
        self.assertEqual(matched_wifi, wifi_tracker_dev)

        # Wired NIC with a different MAC must NOT cross-bind to the Wi-Fi tracker by name or IP
        self.assertTrue(has_conflicting_mac(wifi_tracker_dev, "D4A2CD1F88A6"))
        matched_wired = find_correlated_device(
            self.hass, "D4:A2:CD:1F:88:A6", "10.0.12.231", "Amy Worklaptop"
        )
        self.assertIsNone(matched_wired)

        # Cloud/non-MAC device (no CONNECTION_NETWORK_MAC) still correlates by name
        cloud_dev = MockDevice(
            id="cloud_laptop_dev",
            name="Cloud Worklaptop",
            identifiers={("mobile_app", "uuid_123456")},
        )
        self.devices["cloud_laptop_dev"] = cloud_dev
        self.assertFalse(has_conflicting_mac(cloud_dev, "D4A2CD1F88A6"))
        matched_cloud = find_correlated_device(
            self.hass, "D4:A2:CD:1F:88:A6", "Unknown", "Cloud Worklaptop"
        )
        self.assertEqual(matched_cloud, cloud_dev)

    def test_fetch_topology_fdb_timeout_retry_and_lldp_non_clobber(self):
        import asyncio
        from unittest.mock import patch
        from custom_components.snmp_network_manager.topology import (
            OID_BASE_MAC,
            OID_FDB_PORT,
            OID_IF_DESCR,
            OID_IF_NAME,
            OID_LLDP_LOC_PORT_ID,
            OID_LLDP_REM_CHASSIS_ID,
            OID_LLDP_REM_SYS_CAP_ENABLED,
            OID_LLDP_REM_SYS_NAME,
            OID_Q_FDB_PORT,
            TopologyEngine,
        )

        # Poll 1: Q-BRIDGE times out -> must NOT permanently blacklist FDB
        # Poll 2: Q-BRIDGE succeeds + Catalyst LLDP port 5 -> Gi1/0/5 links AP without clobbering AP node
        poll_count = {"n": 0}

        class FakeClient:
            def __init__(self, host, mode):
                self.host = host
                self.mode = mode

            async def _async_get_one(self, oid):
                if oid == OID_BASE_MAC:
                    return "AA:11:22:33:44:55" if self.mode == "sw" else "BB:11:22:33:44:55"
                if oid == "1.3.6.1.2.1.1.1.0":
                    return "Cisco Catalyst Switch" if self.mode == "sw" else "ArubaOS (MODEL: 535)"
                return None

            async def _async_walk(self, oid):
                if self.mode == "ap":
                    if oid == OID_IF_NAME:
                        return [(f"{OID_IF_NAME}.1", "Eth0")]
                    return []
                # Switch mode
                if oid == OID_IF_NAME:
                    return []  # Force ifDescr fallback
                if oid == OID_IF_DESCR:
                    return [(f"{OID_IF_DESCR}.10105", "Gi1/0/5")]
                if oid == "1.3.6.1.2.1.17.1.4.1.2":
                    return [("1.3.6.1.2.1.17.1.4.1.2.5", "10105")]
                if oid == OID_LLDP_REM_SYS_NAME:
                    return [(f"{OID_LLDP_REM_SYS_NAME}.0.5.1", "AP-LivingRoom")]
                if oid == OID_LLDP_REM_CHASSIS_ID:
                    return [(f"{OID_LLDP_REM_CHASSIS_ID}.0.5.1", "BB:11:22:33:44:55")]
                if oid == OID_LLDP_REM_SYS_CAP_ENABLED:
                    return [(f"{OID_LLDP_REM_SYS_CAP_ENABLED}.0.5.1", b"\x14")]
                if oid == OID_LLDP_LOC_PORT_ID:
                    return [(f"{OID_LLDP_LOC_PORT_ID}.5", "Gi1/0/5")]
                if oid == OID_Q_FDB_PORT:
                    if poll_count["n"] == 1:
                        raise TimeoutError("transient timeout")
                    # Client CC:DD:EE:01:02:03 learned on bridge port 5 (Gi1/0/5)
                    return [(f"{OID_Q_FDB_PORT}.1.204.221.238.1.2.3", "5")]
                if oid == OID_FDB_PORT:
                    return []
                return []

        sw_entry = MagicMock()
        sw_entry.title = "Core Switch"
        sw_entry.data = {"host": "10.0.0.1"}
        sw_entry.runtime_data = MagicMock(client=FakeClient("10.0.0.1", "sw"))

        ap_entry = MagicMock()
        ap_entry.title = "AP-LivingRoom"
        ap_entry.data = {"host": "10.0.0.2"}
        ap_entry.runtime_data = MagicMock(client=FakeClient("10.0.0.2", "ap"))

        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.return_value = [ap_entry, sw_entry]
        self.hass.config_entries.async_get_entry.return_value = None
        self.hass.states.async_all.return_value = []

        engine = TopologyEngine(self.hass, entry_id=None)

        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            poll_count["n"] = 1
            asyncio.run(engine.fetch_topology())
            # Transient timeout must NOT blacklist Core Switch
            self.assertNotIn("Core Switch", engine.unsupported_fdb_devices)

            poll_count["n"] = 2
            snap = asyncio.run(engine.fetch_topology())

        graph = snap["graph"]
        nodes = graph["nodes"]
        edges = graph["edges"]

        # AP node should retain its configured IP (not clobbered by LLDP) and be preserved despite known_macs
        ap_nodes = [n for nid, n in nodes.items() if n.get("attrs", {}).get("is_ap")]
        self.assertEqual(len(ap_nodes), 1)
        self.assertEqual(ap_nodes[0]["attrs"]["ip"], "10.0.0.2")

        # Client on Gi1/0/5 should be mapped directly to the AP (not Core Switch) because lldpLocPortId matched!
        client_edges = [e for e in edges if e.get("src") == "endpoint:CC:DD:EE:01:02:03"]
        self.assertEqual(len(client_edges), 1)
        self.assertTrue(client_edges[0]["dst"].startswith("device:ap:"))
        self.assertEqual(client_edges[0]["attrs"].get("type"), "wifi")

    def test_device_tracker_device_info_dataclass_no_subscript_mutation(self):
        from dataclasses import dataclass
        from unittest.mock import patch
        import custom_components.snmp_network_manager.device_tracker as dt_mod

        @dataclass
        class StrictDeviceInfo:
            connections: set | None = None
            identifiers: set | None = None
            name: str | None = None
            via_device_id: str | None = None

        switch_dev = MockDevice(
            id="switch_dev_123",
            name="Core Switch",
            identifiers={("snmp_switch_manager", "10.0.0.1")},
        )
        self.devices["switch_dev_123"] = switch_dev
        dt_mod._SWITCH_DEVICE_ID_CACHE.clear()

        tracker = dt_mod.SnmpDeviceTracker(
            "entry_1",
            {
                "mac": "AA:BB:CC:DD:EE:FF",
                "name": "Test Client",
                "ip": "10.0.0.50",
                "switch_name": "Core Switch",
                "port_name": "Gi1/0/1",
            },
        )
        tracker.hass = self.hass

        with patch.object(dt_mod.dr, "DeviceInfo", StrictDeviceInfo):
            info_with_switch = tracker.device_info
            self.assertEqual(info_with_switch.via_device_id, "switch_dev_123")
            self.assertEqual(info_with_switch.name, "Test Client")

            tracker._switch_name = "Unknown"
            info_without_switch = tracker.device_info
            self.assertIsNone(info_without_switch.via_device_id)

    def test_aruba_instant_ai_ap_mib_mapping_and_strict_fdb_index(self):
        import asyncio
        from unittest.mock import patch
        from custom_components.snmp_network_manager.topology import (
            OID_ARUBA_AI_AP_IP,
            OID_ARUBA_AI_AP_MAC,
            OID_ARUBA_AI_AP_NAME,
            OID_ARUBA_AI_CLIENT_AP_IP,
            OID_ARUBA_AI_CLIENT_IP,
            OID_ARUBA_AI_CLIENT_MAC,
            OID_ARUBA_AI_CLIENT_NAME,
            OID_BASE_MAC,
            OID_IF_NAME,
            OID_LLDP_LOC_PORT_ID,
            OID_LLDP_REM_CHASSIS_ID,
            OID_LLDP_REM_SYS_CAP_ENABLED,
            OID_LLDP_REM_SYS_NAME,
            OID_Q_FDB_PORT,
            OID_SYS_OBJECT_ID,
            TopologyEngine,
            is_aruba_instant_device,
            parse_aruba_instant_tables,
        )

        self.assertTrue(
            is_aruba_instant_device(
                "AOS-8 (MODEL: 535), Version 8.13.3.1-8.13.3.1 LSR",
                ".1.3.6.1.4.1.14823.1.2.102",
            )
        )
        self.assertFalse(is_aruba_instant_device("Cisco IOS-XE", ".1.3.6.1.4.1.9.1.2694"))

        aps, clients = parse_aruba_instant_tables(
            [(f"{OID_ARUBA_AI_AP_MAC}.1", b"\xbc\x9f\xe4\xc7\xa4\x08")],
            [(f"{OID_ARUBA_AI_AP_NAME}.1", "Aruba Main")],
            [(f"{OID_ARUBA_AI_AP_IP}.1", "192.168.84.41")],
            [(f"{OID_ARUBA_AI_CLIENT_MAC}.10.20.30.163.216.101", b"\x0a\x14\x1e\xa3\xd8\x65")],
            [(f"{OID_ARUBA_AI_CLIENT_IP}.10.20.30.163.216.101", "192.168.84.101")],
            [(f"{OID_ARUBA_AI_CLIENT_AP_IP}.10.20.30.163.216.101", "192.168.84.41")],
            [(f"{OID_ARUBA_AI_CLIENT_NAME}.10.20.30.163.216.101", "iphone-living")],
        )
        self.assertIn("192.168.84.41", aps)
        self.assertIn("0A141EA3D865", clients)
        self.assertEqual(clients["0A141EA3D865"]["ap_ip"], "192.168.84.41")

        # Full TopologyEngine test: Catalyst C9200L + Aruba Master (.41) + Aruba Member (.43)
        class FakeArubaClient:
            def __init__(self, host, role):
                self.host = host
                self.role = role

            async def _async_get_one(self, oid):
                if oid == OID_BASE_MAC:
                    return {
                        "cat": "AA:00:00:00:00:01",
                        "ap_main": "BC:9F:E4:C7:A4:08",
                        "ap_tv": "BC:9F:E4:C7:9F:0A",
                    }[self.role]
                if oid == "1.3.6.1.2.1.1.1.0":
                    if self.role == "cat":
                        return "Cisco Catalyst C9200L IOS-XE 17.9.5"
                    return "AOS-8 (MODEL: 535), Version 8.13.3.1-8.13.3.1 LSR"
                if oid == OID_SYS_OBJECT_ID:
                    return ".1.3.6.1.4.1.9.1.2694" if self.role == "cat" else ".1.3.6.1.4.1.14823.1.2.102"
                return None

            async def _async_walk(self, oid):
                if self.role == "cat":
                    if oid == OID_IF_NAME:
                        return [(f"{OID_IF_NAME}.2", "Gi1/0/2"), (f"{OID_IF_NAME}.3", "Gi1/0/3")]
                    if oid == OID_LLDP_LOC_PORT_ID:
                        return [(f"{OID_LLDP_LOC_PORT_ID}.2", "Gi1/0/2"), (f"{OID_LLDP_LOC_PORT_ID}.3", "Gi1/0/3")]
                    if oid == OID_LLDP_REM_SYS_NAME:
                        return [
                            (f"{OID_LLDP_REM_SYS_NAME}.0.2.18", "Aruba Main"),
                            (f"{OID_LLDP_REM_SYS_NAME}.0.3.19", "Aruba TV Room"),
                        ]
                    if oid == OID_LLDP_REM_CHASSIS_ID:
                        return [
                            (f"{OID_LLDP_REM_CHASSIS_ID}.0.2.18", b"\xbc\x9f\xe4\xc7\xa4\x08"),
                            (f"{OID_LLDP_REM_CHASSIS_ID}.0.3.19", b"\xbc\x9f\xe4\xc7\x9f\x0a"),
                        ]
                    if oid == OID_LLDP_REM_SYS_CAP_ENABLED:
                        return [
                            (f"{OID_LLDP_REM_SYS_CAP_ENABLED}.0.2.18", b"\x10\x00"),
                            (f"{OID_LLDP_REM_SYS_CAP_ENABLED}.0.3.19", b"\x10\x00"),
                        ]
                    if oid == OID_Q_FDB_PORT:
                        # Both Wi-Fi clients seen on Catalyst uplink Gi1/0/2 + one misaligned bogus OID (8 suffix parts)
                        return [
                            (f"{OID_Q_FDB_PORT}.1.10.20.30.163.216.101", "2"),
                            (f"{OID_Q_FDB_PORT}.1.10.20.30.74.193.52", "2"),
                            (f"{OID_Q_FDB_PORT}.1.99.228.249.240.160.10.20", "2"),
                        ]
                    return []

                if self.role == "ap_main":
                    if oid == OID_ARUBA_AI_AP_MAC:
                        return [
                            (f"{OID_ARUBA_AI_AP_MAC}.1", b"\xbc\x9f\xe4\xc7\xa4\x08"),
                            (f"{OID_ARUBA_AI_AP_MAC}.2", b"\xbc\x9f\xe4\xc7\x9f\x0a"),
                        ]
                    if oid == OID_ARUBA_AI_AP_NAME:
                        return [
                            (f"{OID_ARUBA_AI_AP_NAME}.1", "Aruba Main"),
                            (f"{OID_ARUBA_AI_AP_NAME}.2", "Aruba TV Room"),
                        ]
                    if oid == OID_ARUBA_AI_AP_IP:
                        return [
                            (f"{OID_ARUBA_AI_AP_IP}.1", "192.168.84.41"),
                            (f"{OID_ARUBA_AI_AP_IP}.2", "192.168.84.43"),
                        ]
                    if oid == OID_ARUBA_AI_CLIENT_MAC:
                        return [
                            (f"{OID_ARUBA_AI_CLIENT_MAC}.10.20.30.163.216.101", b"\x0a\x14\x1e\xa3\xd8\x65"),
                            (f"{OID_ARUBA_AI_CLIENT_MAC}.10.20.30.74.193.52", b"\x0a\x14\x1e\x4a\xc1\x34"),
                        ]
                    if oid == OID_ARUBA_AI_CLIENT_IP:
                        return [
                            (f"{OID_ARUBA_AI_CLIENT_IP}.10.20.30.163.216.101", "192.168.84.101"),
                            (f"{OID_ARUBA_AI_CLIENT_IP}.10.20.30.74.193.52", "192.168.84.102"),
                        ]
                    if oid == OID_ARUBA_AI_CLIENT_AP_IP:
                        return [
                            (f"{OID_ARUBA_AI_CLIENT_AP_IP}.10.20.30.163.216.101", "192.168.84.41"),
                            (f"{OID_ARUBA_AI_CLIENT_AP_IP}.10.20.30.74.193.52", "192.168.84.43"),
                        ]
                    if oid == OID_ARUBA_AI_CLIENT_NAME:
                        return [
                            (f"{OID_ARUBA_AI_CLIENT_NAME}.10.20.30.163.216.101", "main-phone"),
                            (f"{OID_ARUBA_AI_CLIENT_NAME}.10.20.30.74.193.52", "tv-tablet"),
                        ]
                return []

        cat_entry = MagicMock(title="Catalyst C9200L", data={"host": "192.168.84.2"})
        cat_entry.runtime_data = MagicMock(client=FakeArubaClient("192.168.84.2", "cat"))
        ap_main_entry = MagicMock(title="Aruba Main", data={"host": "192.168.84.41"})
        ap_main_entry.runtime_data = MagicMock(client=FakeArubaClient("192.168.84.41", "ap_main"))
        ap_tv_entry = MagicMock(title="Aruba TV Room", data={"host": "192.168.84.43"})
        ap_tv_entry.runtime_data = MagicMock(client=FakeArubaClient("192.168.84.43", "ap_tv"))

        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.return_value = [cat_entry, ap_main_entry, ap_tv_entry]
        self.hass.config_entries.async_get_entry.return_value = None
        self.hass.states.async_all.return_value = []

        engine = TopologyEngine(self.hass, entry_id=None)
        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            snap = asyncio.run(engine.fetch_topology())

        nodes = snap["graph"]["nodes"]
        edges = snap["graph"]["edges"]

        # Misaligned 8-part Q-BRIDGE OID must NOT create phantom endpoint E4:F9:F0:A0:0A:14
        self.assertNotIn("endpoint:E4:F9:F0:A0:0A:14", nodes)

        # Client 1 -> Aruba Main (.41), Client 2 -> Aruba TV Room (.43), both type == "wifi"
        c1_edges = [e for e in edges if e.get("src") == "endpoint:0A:14:1E:A3:D8:65"]
        c2_edges = [e for e in edges if e.get("src") == "endpoint:0A:14:1E:4A:C1:34"]
        self.assertEqual(len(c1_edges), 1)
        self.assertEqual(len(c2_edges), 1)
        self.assertEqual(c1_edges[0]["attrs"].get("type"), "wifi")
        self.assertEqual(c2_edges[0]["attrs"].get("type"), "wifi")
        self.assertEqual(nodes[c1_edges[0]["dst"]]["attrs"]["ip"], "192.168.84.41")
        self.assertEqual(nodes[c2_edges[0]["dst"]]["attrs"]["ip"], "192.168.84.43")

    def test_derive_switch_device_slug_area_prefixed_and_fallback(self):
        """derive_switch_device_slug detects area-prefixed entity IDs from uptime sensor or switch entities."""
        from custom_components.snmp_network_manager.topology import (
            derive_switch_device_slug,
        )

        # Case 1: Area-prefixed uptime sensor (e.g. OCI Cloud Lab Theater / Study areas)
        self.entities["e1"] = MagicMock(
            device_id="dev_bonus",
            platform="snmp_switch_manager",
            entity_id="switch.theater_switch_bonuscloset_gi1_0_1",
        )
        self.entities["e2"] = MagicMock(
            device_id="dev_bonus",
            platform="snmp_switch_manager",
            entity_id="sensor.theater_switch_bonuscloset_uptime",
        )
        # Case 2: Only switch entities (common prefix extraction)
        self.entities["e3"] = MagicMock(
            device_id="dev_study",
            platform="snmp_switch_manager",
            entity_id="switch.study_switch_study_gi1_0_1",
        )
        self.entities["e4"] = MagicMock(
            device_id="dev_study",
            platform="snmp_switch_manager",
            entity_id="switch.study_switch_study_gi1_0_2",
        )

        self.assertEqual(
            derive_switch_device_slug(self.ent_reg, "dev_bonus", "SWITCH-BONUSCLOSET"),
            "theater_switch_bonuscloset",
        )
        self.assertEqual(
            derive_switch_device_slug(self.ent_reg, "dev_study", "switch-study"),
            "study_switch_study",
        )
        self.assertEqual(
            derive_switch_device_slug(self.ent_reg, "dev_missing", "hades.otispresley.com"),
            "hades_otispresley_com",
        )

    def test_fetch_topology_surfaces_port_errors_and_area_slug(self):
        """fetch_topology attaches IF-MIB port errors/deltas to edges & switch nodes and preserves area-prefixed device_slug."""
        import asyncio
        from unittest.mock import patch
        from custom_components.snmp_network_manager.topology import (
            OID_IF_IN_DISCARDS,
            OID_IF_IN_ERRORS,
            OID_IF_NAME,
            OID_IF_OUT_DISCARDS,
            OID_IF_OUT_ERRORS,
            OID_Q_FDB_PORT,
            TopologyEngine,
        )

        sw_dev = MockDevice(
            id="dev_bonus_1",
            name="SWITCH-BONUSCLOSET",
        )
        sw_dev.config_entries = {"entry_bonus"}
        self.devices["dev_bonus_1"] = sw_dev
        self.entities["e_up"] = MagicMock(
            device_id="dev_bonus_1",
            platform="snmp_switch_manager",
            entity_id="sensor.theater_switch_bonuscloset_uptime",
            disabled_by=None,
            hidden_by=None,
        )
        self.entities["e_p6"] = MagicMock(
            device_id="dev_bonus_1",
            platform="snmp_switch_manager",
            entity_id="switch.theater_switch_bonuscloset_gi1_0_6",
            disabled_by=None,
            hidden_by=None,
        )

        poll_num = {"n": 0}

        class FakeSwitchClient:
            host = "172.28.0.1"
            cache = {}

            async def _async_get_one(self, oid):
                if oid == "1.3.6.1.2.1.1.1.0":
                    return "Dell EMC N3048EP-ON"
                return None

            async def _async_walk(self, oid):
                if oid == OID_IF_NAME:
                    return [(f"{OID_IF_NAME}.6", "Gi1/0/6")]
                if oid == "1.3.6.1.2.1.17.1.4.1.2":
                    return [("1.3.6.1.2.1.17.1.4.1.2.6", "6")]
                if oid == OID_Q_FDB_PORT:
                    # Endpoint E0:DA:DC:04:00:3D on VLAN 12 port 6
                    return [(f"{OID_Q_FDB_PORT}.12.224.218.220.4.0.61", "6")]
                if oid == OID_IF_IN_ERRORS:
                    return [(f"{OID_IF_IN_ERRORS}.6", "10" if poll_num["n"] == 1 else "40")]
                if oid == OID_IF_OUT_ERRORS:
                    return [(f"{OID_IF_OUT_ERRORS}.6", "5" if poll_num["n"] == 1 else "35")]
                if oid == OID_IF_IN_DISCARDS:
                    return [(f"{OID_IF_IN_DISCARDS}.6", "0" if poll_num["n"] == 1 else "10")]
                if oid == OID_IF_OUT_DISCARDS:
                    return [(f"{OID_IF_OUT_DISCARDS}.6", "0" if poll_num["n"] == 1 else "10")]
                return []

        sw_entry = MagicMock(
            entry_id="entry_bonus",
            title="SWITCH-BONUSCLOSET",
            domain="snmp_switch_manager",
            data={"host": "172.28.0.1"},
        )
        sw_entry.runtime_data = MagicMock(client=FakeSwitchClient())

        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.return_value = [sw_entry]
        self.hass.config_entries.async_get_entry.side_effect = (
            lambda eid: sw_entry if eid == "entry_bonus" else None
        )
        self.hass.states.async_all.return_value = []

        engine = TopologyEngine(self.hass, entry_id=None)
        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            poll_num["n"] = 1
            snap1 = asyncio.run(engine.fetch_topology())
            poll_num["n"] = 2
            snap2 = asyncio.run(engine.fetch_topology())

        # Area-prefixed device_slug preserved
        sw_node = snap2["graph"]["nodes"]["device:SWITCH-BONUSCLOSET"]
        self.assertEqual(sw_node["attrs"]["device_slug"], "theater_switch_bonuscloset")
        self.assertTrue(sw_node["attrs"]["active_port_errors"])
        self.assertEqual(sw_node["attrs"]["port_errors_total"], 75)
        self.assertEqual(len(sw_node["attrs"]["stressed_ports"]), 1)
        self.assertEqual(sw_node["attrs"]["stressed_ports"][0]["port"], "Gi1/0/6")

        # Baseline poll 1 has has_port_errors=True, active_port_errors=False (no prior sample)
        e1 = next(e for e in snap1["graph"]["edges"] if e.get("src") == "endpoint:E0:DA:DC:04:00:3D")
        self.assertTrue(e1["attrs"]["has_port_errors"])
        self.assertFalse(e1["attrs"]["active_port_errors"])

        # Poll 2 reflects active Port Stress delta (+30 in + 30 out = +60 errors, +20 discards)
        e2 = next(e for e in snap2["graph"]["edges"] if e.get("src") == "endpoint:E0:DA:DC:04:00:3D")
        self.assertTrue(e2["attrs"]["active_port_errors"])
        self.assertEqual(e2["attrs"]["error_delta"], 60)
        self.assertEqual(e2["attrs"]["discard_delta"], 20)
        self.assertEqual(e2["attrs"]["in_errors"], 40)
        self.assertEqual(e2["attrs"]["out_errors"], 35)

    def test_composite_device_shared_identifier_resolves_xsense_asleep(self):
        """Duplicate HA devices sharing a non-network identifier (e.g. X-Sense) resolve entities and report asleep instead of down."""
        from custom_components.snmp_network_manager.topology import (
            get_primary_device,
        )

        # Empty duplicate device holding SNMP MAC + X-Sense serial
        dev_empty = MockDevice(
            "dev_xs_empty",
            "Hallway 1",
            identifiers={
                ("snmp_network_manager", "78:1c:3c:d0:21:b4"),
                ("xsense", "3B247B78D22811F09D36F919F3A412BD"),
            },
            manufacturer="X-Sense",
            model="SC07-WX",
        )
        # Sibling device holding the exact same X-Sense serial + live entities
        dev_rich = MockDevice(
            "dev_xs_rich",
            "Hallway 1",
            identifiers={("xsense", "3B247B78D22811F09D36F919F3A412BD")},
            manufacturer="X-Sense",
            model="SC07-WX",
        )
        self.devices["dev_xs_empty"] = dev_empty
        self.devices["dev_xs_rich"] = dev_rich

        smoke_ent = MockEntity(
            "binary_sensor.hallway_1_smoke", "dev_xs_rich", "xsense", "xs_smoke_1", "binary_sensor"
        )
        batt_ent = MockEntity(
            "sensor.hallway_1_battery", "dev_xs_rich", "xsense", "xs_batt_1", "sensor", device_class="battery"
        )
        self.entities["binary_sensor.hallway_1_smoke"] = smoke_ent
        self.entities["sensor.hallway_1_battery"] = batt_ent

        self.hass.states.get = lambda eid: {
            "binary_sensor.hallway_1_smoke": MagicMock(state="off", attributes={}),
            "sensor.hallway_1_battery": MagicMock(state="100", attributes={"device_class": "battery"}),
        }.get(eid)

        primary = get_primary_device(self.dev_reg, self.ent_reg, dev_empty)
        self.assertEqual(primary.id, "dev_xs_rich")

        all_ents = get_all_device_entities(self.ent_reg, self.dev_reg, primary, include_disabled=False)
        self.assertEqual(len(all_ents), 2)
        state = resolve_device_state(self.hass, primary, all_ents, "down")
        self.assertEqual(state, "asleep")

    def test_unifi_runtime_maps_disabled_tracker_wireless_client_to_ap(self):
        """Step 5.1 maps active UniFi wireless clients (e.g. Dryer with disabled device_tracker) to their AP."""
        import asyncio
        import time
        from types import SimpleNamespace
        from unittest.mock import patch
        from custom_components.snmp_network_manager.topology import TopologyEngine

        ap_dev = MockDevice(
            "dev_ap_master",
            "AP Master",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "9c:05:d6:af:37:d1")},
            manufacturer="Ubiquiti",
            model="U7 Pro",
        )
        self.devices["dev_ap_master"] = ap_dev

        unifi_client = SimpleNamespace(
            mac="34:55:e5:41:37:b6",
            access_point_mac="9c:05:d6:af:37:d1",
            is_wired=False,
            blocked=False,
            ip="10.0.12.181",
            name="Dryer Laundryroom",
            hostname="dryer-laundryroom",
            last_seen=time.time(),
            raw={"ap_mac": "9c:05:d6:af:37:d1"},
        )
        unifi_entry = MagicMock(
            domain="unifi",
            options={"detection_time": 300},
            runtime_data=SimpleNamespace(
                api=SimpleNamespace(clients={"34:55:e5:41:37:b6": unifi_client})
            ),
        )

        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.side_effect = (
            lambda dom: [unifi_entry] if dom == "unifi" else []
        )
        self.hass.config_entries.async_get_entry.return_value = None
        self.hass.states.async_all.return_value = []

        engine = TopologyEngine(self.hass, entry_id=None)
        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            snap = asyncio.run(engine.fetch_topology())

        nodes = snap["graph"]["nodes"]
        edges = snap["graph"]["edges"]
        self.assertIn("endpoint:34:55:E5:41:37:B6", nodes)
        self.assertEqual(nodes["endpoint:34:55:E5:41:37:B6"]["attrs"]["state"], "up")
        dryer_edges = [e for e in edges if e.get("src") == "endpoint:34:55:E5:41:37:B6"]
        self.assertEqual(len(dryer_edges), 1)
        self.assertEqual(dryer_edges[0]["dst"], "device:ap:9C05D6AF37D1")
        self.assertEqual(dryer_edges[0]["attrs"]["type"], "wifi")

    def test_frontend_sibling_nic_combining_rules(self):
        """Card _getSiblingNics never combines dual-WiFi with different IPs or conflicting hardware integrations, but still pairs Wired+WiFi NICs."""
        import quickjs

        js_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "custom_components",
                "snmp_network_manager",
                "frontend",
                "snmp-network-manager-card.js",
            )
        )
        with open(js_path, "r", encoding="utf-8") as f:
            src = f.read().replace("import.meta.url", '"http://localhost/card.js?v=0.1.8"')

        ctx = quickjs.Context()
        ctx.eval(
            """
            class HTMLElement { attachShadow() { return { innerHTML: '', querySelector: () => null, getElementById: () => null }; } }
            const customElements = { _m: {}, get(k) { return this._m[k]; }, define(k, v) { this._m[k] = v; } };
            const window = {};
            """
        )
        ctx.eval(src)
        res = ctx.eval(
            """
            const CardCls = customElements.get('snmp-network-manager-card');
            const card = Object.create(CardCls.prototype);
            card._nodes = {
                'device:ap:MASTER': { kind: 'device', attrs: { name: 'AP Master', is_ap: true } },
                'device:switch-study': { kind: 'device', attrs: { name: 'switch-study' } },
                // Case 1: Two Wi-Fi endpoints with different IPs sharing room name 'Master'
                'endpoint:AA:1': { kind: 'endpoint', attrs: { name: 'Master', ip: '10.0.12.111', device_id: 'd_diffuser', device_domain: 'tuya', state: 'up' } },
                'endpoint:AA:2': { kind: 'endpoint', attrs: { name: 'Master', ip: '10.0.12.157', device_id: 'd_xsense', device_domain: 'xsense', state: 'asleep' } },
                // Case 2: Wired Reolink camera + Wi-Fi X-Sense sharing room name 'Foyer'
                'endpoint:BB:1': { kind: 'endpoint', attrs: { name: 'Foyer', ip: '10.0.12.121', device_id: 'd_reolink', device_domain: 'reolink', state: 'up' } },
                'endpoint:BB:2': { kind: 'endpoint', attrs: { name: 'Foyer', ip: '10.0.12.152', device_id: 'd_xs_foyer', device_domain: 'xsense', state: 'asleep' } },
                // Case 3: Genuine multi-NIC laptop (Wired SNMP tracker + Wi-Fi UniFi tracker)
                'endpoint:CC:1': { kind: 'endpoint', attrs: { name: 'Jamie Workdfn', ip: '10.0.12.110', device_id: 'd_snmp', device_domain: null, state: 'up' } },
                'endpoint:CC:2': { kind: 'endpoint', attrs: { name: 'Jamie Workdfn', ip: '10.0.12.177', device_id: 'd_unifi', device_domain: null, state: 'down' } },
            };
            card._edges = [
                { kind: 'fdb', src: 'endpoint:AA:1', dst: 'device:ap:MASTER', attrs: { type: 'wifi' } },
                { kind: 'fdb', src: 'endpoint:AA:2', dst: 'device:ap:MASTER', attrs: { type: 'wifi' } },
                { kind: 'fdb', src: 'endpoint:BB:1', dst: 'device:switch-study', attrs: { bridge_port: 'Gi1/0/36' } },
                { kind: 'fdb', src: 'endpoint:BB:2', dst: 'device:ap:MASTER', attrs: { type: 'wifi' } },
                { kind: 'fdb', src: 'endpoint:CC:1', dst: 'device:switch-study', attrs: { bridge_port: 'Gi1/0/2' } },
                { kind: 'fdb', src: 'endpoint:CC:2', dst: 'device:ap:MASTER', attrs: { type: 'wifi' } },
            ];
            JSON.stringify({
                dualWifi: card._getSiblingNics('endpoint:AA:1', card._nodes['endpoint:AA:1']).map(x => x.id),
                foyerDiffHw: card._getSiblingNics('endpoint:BB:1', card._nodes['endpoint:BB:1']).map(x => x.id),
                workdfn: card._getSiblingNics('endpoint:CC:1', card._nodes['endpoint:CC:1']).map(x => x.id),
            });
            """
        )
        import json

        parsed = json.loads(res)
        self.assertEqual(parsed["dualWifi"], [])
        self.assertEqual(parsed["foyerDiffHw"], [])
        self.assertEqual(parsed["workdfn"], ["endpoint:CC:2"])

    def test_multi_nic_overall_state_backend_and_frontend(self):
        """jamie-workdfn with Wired=up and WiFi=down reports overall_state='up' in both topology.py and card JS without merging dual-WiFi devices."""
        import json
        import quickjs
        from custom_components.snmp_network_manager.topology import (
            compute_multi_nic_overall_states,
        )

        nodes = {
            "device:switch-study": {"kind": "device", "attrs": {"name": "switch-study"}},
            "device:ap:STUDY": {"kind": "device", "attrs": {"name": "AP Study", "is_ap": True}},
            # Multi-NIC laptop: Wired up, Wi-Fi down
            "endpoint:00:E0:4C:68:0B:29": {
                "kind": "endpoint",
                "attrs": {"name": "Jamie Workdfn", "ip": "10.0.12.110", "device_id": "d_snmp", "device_domain": None, "state": "up"},
            },
            "endpoint:44:A3:BB:96:18:56": {
                "kind": "endpoint",
                "attrs": {"name": "Jamie Workdfn", "ip": "10.0.12.177", "device_id": "d_unifi", "device_domain": None, "state": "down"},
            },
            # Two separate Wi-Fi devices with different IPs sharing room name 'Study' -> must NOT borrow up state!
            "endpoint:68:25:DD:E3:18:A0": {
                "kind": "endpoint",
                "attrs": {"name": "Study", "ip": "10.0.12.101", "device_id": "d_fan", "device_domain": "tplink", "state": "up"},
            },
            "endpoint:80:F3:DA:8F:19:1C": {
                "kind": "endpoint",
                "attrs": {"name": "Study", "ip": "10.0.12.159", "device_id": "d_xs", "device_domain": "xsense", "state": "down"},
            },
        }
        edges = [
            {"kind": "fdb", "src": "endpoint:00:E0:4C:68:0B:29", "dst": "device:switch-study", "attrs": {"bridge_port": "Gi1/0/2"}},
            {"kind": "fdb", "src": "endpoint:44:A3:BB:96:18:56", "dst": "device:ap:STUDY", "attrs": {"type": "wifi"}},
            {"kind": "fdb", "src": "endpoint:68:25:DD:E3:18:A0", "dst": "device:ap:STUDY", "attrs": {"type": "wifi"}},
            {"kind": "fdb", "src": "endpoint:80:F3:DA:8F:19:1C", "dst": "device:ap:STUDY", "attrs": {"type": "wifi"}},
        ]

        compute_multi_nic_overall_states(nodes, edges)

        # jamie-workdfn Wi-Fi NIC keeps individual state='down' while overall_state='up'
        self.assertEqual(nodes["endpoint:44:A3:BB:96:18:56"]["attrs"]["state"], "down")
        self.assertEqual(nodes["endpoint:44:A3:BB:96:18:56"]["attrs"]["overall_state"], "up")
        self.assertEqual(nodes["endpoint:00:E0:4C:68:0B:29"]["attrs"]["overall_state"], "up")
        # Separate dual-WiFi 'Study' devices are NOT combined and keep no cross-borrowed overall_state
        self.assertNotIn("overall_state", nodes["endpoint:80:F3:DA:8F:19:1C"]["attrs"])

        # Verify card _getEffectiveNodeState matches
        js_path = os.path.abspath(
            os.path.join(
                os.path.dirname(__file__),
                "..",
                "custom_components",
                "snmp_network_manager",
                "frontend",
                "snmp-network-manager-card.js",
            )
        )
        with open(js_path, "r", encoding="utf-8") as f:
            src = f.read().replace("import.meta.url", '"http://localhost/card.js?v=0.1.8"')
        ctx = quickjs.Context()
        ctx.eval(
            """
            class HTMLElement { attachShadow() { return { innerHTML: '', querySelector: () => null, getElementById: () => null }; } }
            const customElements = { _m: {}, get(k) { return this._m[k]; }, define(k, v) { this._m[k] = v; } };
            const window = {};
            """
        )
        ctx.eval(src)
        js_res = json.loads(
            ctx.eval(
                f"""
                const CardCls = customElements.get('snmp-network-manager-card');
                const card = Object.create(CardCls.prototype);
                card._nodes = {json.dumps(nodes)};
                card._edges = {json.dumps(edges)};
                JSON.stringify({{
                    workdfnWifiEff: card._getEffectiveNodeState('endpoint:44:A3:BB:96:18:56', card._nodes['endpoint:44:A3:BB:96:18:56']),
                    studyXsEff: card._getEffectiveNodeState('endpoint:80:F3:DA:8F:19:1C', card._nodes['endpoint:80:F3:DA:8F:19:1C'])
                }});
                """
            )
        )
        self.assertEqual(js_res["workdfnWifiEff"], "up")
        self.assertEqual(js_res["studyXsEff"], "down")

    def test_wireless_mesh_ap_not_purged_and_clients_not_orphaned(self):
        """Wireless mesh AP (e.g. AP Garage) learned via FDB is promoted before purge, meshed to parent AP, and retains its clients."""
        import asyncio
        import time
        from types import SimpleNamespace
        from unittest.mock import patch
        from custom_components.snmp_network_manager.topology import (
            OID_IF_NAME,
            OID_Q_FDB_PORT,
            TopologyEngine,
        )

        ap_gym = MockDevice(
            "dev_ap_gym",
            "AP Gym",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "d0:21:f9:1f:7e:70")},
            manufacturer="Ubiquiti",
            model="U7 Pro",
        )
        ap_garage = MockDevice(
            "dev_ap_garage",
            "AP Garage",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "d0:21:f9:ff:05:04")},
            manufacturer="Ubiquiti",
            model="U6 Mesh",
        )
        self.devices["dev_ap_gym"] = ap_gym
        self.devices["dev_ap_garage"] = ap_garage

        class FakeSw:
            host = "172.28.0.1"
            cache = {}

            async def _async_get_one(self, oid):
                return "Dell EMC N3048EP-ON" if oid == "1.3.6.1.2.1.1.1.0" else None

            async def _async_walk(self, oid):
                if oid == OID_IF_NAME:
                    return [(f"{OID_IF_NAME}.15", "Gi1/0/15")]
                if oid == "1.3.6.1.2.1.17.1.4.1.2":
                    return [("1.3.6.1.2.1.17.1.4.1.2.15", "15")]
                if oid == OID_Q_FDB_PORT:
                    # AP Garage learned via FDB on port 15 (initially kind="endpoint")
                    return [(f"{OID_Q_FDB_PORT}.12.208.33.249.255.5.4", "15")]
                return []

        sw_entry = MagicMock(
            entry_id="entry_sw",
            title="SWITCH-BONUSCLOSET",
            domain="snmp_switch_manager",
            data={"host": "172.28.0.1"},
            runtime_data=SimpleNamespace(client=FakeSw()),
        )
        u_client = SimpleNamespace(
            mac="98:25:4a:2f:09:c9",
            access_point_mac="d0:21:f9:ff:05:04",
            is_wired=False,
            blocked=False,
            ip="10.0.12.161",
            name="Deck Outlet",
            hostname="deck-outlet",
            last_seen=time.time(),
            raw={"ap_mac": "d0:21:f9:ff:05:04"},
        )
        u_ap_garage = SimpleNamespace(
            mac="d0:21:f9:ff:05:04",
            raw={"mac": "d0:21:f9:ff:05:04", "uplink": {"type": "wireless", "uplink_mac": "d0:21:f9:1f:7e:70"}},
        )
        u_ap_gym = SimpleNamespace(
            mac="d0:21:f9:1f:7e:70",
            raw={"mac": "d0:21:f9:1f:7e:70", "uplink": {"type": "wire", "uplink_mac": "20:04:0f:29:ca:06"}},
        )
        unifi_entry = MagicMock(
            domain="unifi",
            options={"detection_time": 300},
            runtime_data=SimpleNamespace(
                api=SimpleNamespace(
                    clients={"98:25:4a:2f:09:c9": u_client},
                    devices={"d0:21:f9:ff:05:04": u_ap_garage, "d0:21:f9:1f:7e:70": u_ap_gym},
                )
            ),
        )

        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.side_effect = (
            lambda dom: [sw_entry] if dom == "snmp_switch_manager" else ([unifi_entry] if dom == "unifi" else [])
        )
        self.hass.config_entries.async_get_entry.return_value = None
        self.hass.states.async_all.return_value = []

        engine = TopologyEngine(self.hass, entry_id=None)
        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            snap = asyncio.run(engine.fetch_topology())

        nodes = snap["graph"]["nodes"]
        edges = snap["graph"]["edges"]
        # AP Garage must survive as device:ap:D021F9FF0504 and keep Deck Outlet attached (zero orphans!)
        self.assertIn("device:ap:D021F9FF0504", nodes)
        self.assertEqual(nodes["device:ap:D021F9FF0504"]["kind"], "device")
        deck_edges = [e for e in edges if e.get("src") == "endpoint:98:25:4A:2F:09:C9"]
        self.assertEqual(len(deck_edges), 1)
        self.assertEqual(deck_edges[0]["dst"], "device:ap:D021F9FF0504")

    def test_is_generic_placeholder_name(self):
        self.assertTrue(is_generic_placeholder_name(None))
        self.assertTrue(is_generic_placeholder_name(""))
        self.assertTrue(is_generic_placeholder_name("02:00:00:00:02:01"))
        self.assertTrue(is_generic_placeholder_name("02-00-00-00-02-06"))
        self.assertTrue(is_generic_placeholder_name("10.250.1.50"))
        self.assertFalse(is_generic_placeholder_name("Lab Laptop"))
        self.assertFalse(is_generic_placeholder_name("Lab Streamer"))

    def test_find_correlated_device_generic_mac_name_matches_roaming_device(self):
        laptop = MockDevice("dev_laptop", "Lab Laptop", connections={("mac", "02:00:00:00:02:01")})
        self.devices["dev_laptop"] = laptop

        res = find_correlated_device(self.hass, "02:00:00:00:02:01", "10.250.1.50", "02:00:00:00:02:01")
        self.assertEqual(res, laptop)

    def test_get_primary_device_prefers_hardware_over_snmp_tracker_device(self):
        snm_dev = MockDevice(
            "dev_snm",
            "02:00:00:00:02:06",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "02:00:00:00:02:06")},
            identifiers={("snmp_network_manager", "02:00:00:00:02:06")},
        )
        hw_dev = MockDevice(
            "dev_hw",
            "Lab Streamer",
            connections={(mock_dr.CONNECTION_NETWORK_MAC, "02:00:00:00:02:06")},
            identifiers=set(),
        )
        self.devices["dev_snm"] = snm_dev
        self.devices["dev_hw"] = hw_dev
        self.entities["device_tracker.02_00_00_00_02_06"] = MockEntity(
            "device_tracker.02_00_00_00_02_06",
            "dev_snm",
            "snmp_network_manager",
            "02:00:00:00:02:06",
        )

        self.assertEqual(get_primary_device(self.dev_reg, self.ent_reg, snm_dev), hw_dev)

    def test_lldp_remaps_to_stored_ap_and_drops_superseded_historical_lldp(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import patch

        from custom_components.snmp_network_manager.topology import (
            OID_IF_NAME,
            OID_LLDP_LOC_PORT_ID,
            OID_LLDP_REM_CHASSIS_ID,
            OID_LLDP_REM_SYS_CAP_ENABLED,
            OID_LLDP_REM_SYS_NAME,
            TopologyEngine,
        )

        ap_dev = MockDevice(
            "dev_ap_main",
            "Lab AP Main",
            connections={("mac", "02:00:00:00:01:01")},
            manufacturer="Ubiquiti Networks",
            model="U6PRO",
        )
        self.devices["dev_ap_main"] = ap_dev

        class FakeSw:
            host = "172.29.0.100"
            cache = {}

            async def _async_get_one(self, oid):
                return "Dell EMC N3048EP-ON" if oid == "1.3.6.1.2.1.1.1.0" else None

            async def _async_walk(self, oid):
                if oid == OID_IF_NAME:
                    return [(f"{OID_IF_NAME}.1", "Gi1/0/1")]
                if oid == "1.3.6.1.2.1.17.1.4.1.2":
                    return [("1.3.6.1.2.1.17.1.4.1.2.1", "1")]
                if oid == OID_LLDP_LOC_PORT_ID:
                    return [(f"{OID_LLDP_LOC_PORT_ID}.1", "Gi1/0/1")]
                if oid == OID_LLDP_REM_CHASSIS_ID:
                    return [(f"{OID_LLDP_REM_CHASSIS_ID}.100.1.1", b"\x02\x00\x00\x00\x01\x01")]
                if oid == OID_LLDP_REM_SYS_NAME:
                    return [(f"{OID_LLDP_REM_SYS_NAME}.100.1.1", "Lab AP Main")]
                if oid == OID_LLDP_REM_SYS_CAP_ENABLED:
                    return [(f"{OID_LLDP_REM_SYS_CAP_ENABLED}.100.1.1", b"\x30\x00")]
                return []

        sw_entry = MagicMock(
            entry_id="entry_sw",
            title="48-Port Managed PoE Switch",
            domain="snmp_switch_manager",
            data={"host": "172.29.0.100"},
            runtime_data=SimpleNamespace(client=FakeSw()),
        )
        self.hass.config_entries = MagicMock()
        self.hass.config_entries.async_entries.side_effect = (
            lambda dom: [sw_entry] if dom == "snmp_switch_manager" else []
        )
        self.hass.config_entries.async_get_entry.return_value = None
        self.hass.states.async_all.return_value = []

        stored = {
            "nodes": {
                "device:ap:020000000101": {
                    "kind": "device",
                    "attrs": {
                        "mac": "02:00:00:00:01:01",
                        "name": "Lab AP Main",
                        "is_ap": True,
                        "state": "up",
                    },
                },
                "device:lab-gateway": {
                    "kind": "device",
                    "attrs": {
                        "mac": "02:00:00:00:99:01",
                        "name": "lab-gateway",
                        "state": "down",
                    },
                },
            },
            "last_snapshot": {
                "graph": {
                    "edges": [
                        {
                            "kind": "lldp",
                            "src": "device:48-Port Managed PoE Switch",
                            "dst": "device:lab-gateway",
                            "attrs": {"bridge_port": "Gi1/0/1", "port_name": "Gi1/0/1"},
                        }
                    ]
                }
            },
        }

        engine = TopologyEngine(self.hass, entry_id=None)

        async def _load():
            return stored

        engine.store.async_load = _load
        with patch("custom_components.snmp_network_manager.topology.read_local_arp", return_value={}):
            snap = asyncio.run(engine.fetch_topology())

        edges = snap["graph"]["edges"]
        ap_edges = [
            e
            for e in edges
            if e.get("src") == "device:48-Port Managed PoE Switch"
            and e.get("dst") == "device:ap:020000000101"
        ]
        gw_edges = [e for e in edges if e.get("dst") == "device:lab-gateway"]
        self.assertEqual(len(ap_edges), 1)
        self.assertEqual(ap_edges[0]["attrs"]["bridge_port"], "Gi1/0/1")
        self.assertEqual(gw_edges, [])


if __name__ == "__main__":
    unittest.main()



