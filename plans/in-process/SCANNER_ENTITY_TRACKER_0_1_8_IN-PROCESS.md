# 0.1.8: SNMP device trackers report home / not_home (fork)

Issue: asucrews/snmp-network-manager (tracking issue, see below). Branch: `fix/scanner-entity-tracker`.

## Goal and scope

Every SNMP device tracker (`device_tracker.*` from this integration) shows `unknown` and always has.
`SnmpDeviceTracker` subclasses `TrackerEntity`, the GPS/position tracker. Its state comes from
latitude/longitude/location_name, which this integration never sets, so HA reports `unknown` and the
`is_connected` property the class defines is never read. The class should be a `ScannerEntity`, whose
state is `home` / `not_home` from `is_connected`.

In scope: `device_tracker.py` base class and the properties that change with it, initial state from the
cached snapshot, unit tests, version 0.1.8 + CHANGELOG. Out of scope: topology.py logic, the card,
upstream PR.

## Decisions

1. Base class `ScannerEntity`, imported from `homeassistant.components.device_tracker` (the
   `device_tracker.config_entry` path is deprecated in 2026.12, removal 2027.6).
2. Keep the existing unique ID `{entry_id}_tracker_{mac}`. `ScannerEntity.unique_id` is a property that
   returns `mac_address`, so override `unique_id` to return `self._attr_unique_id`. Changing it would
   orphan the existing tracker entities and create duplicates.
3. Keep new trackers enabled by default (user choice). `ScannerEntity` sets
   `_attr_entity_registry_enabled_default = False`; set it back to `True` on the class.
4. Keep the explicit `device_info` (MAC connection + DOMAIN identifier + via switch). With device info
   provided, HA does not log the "does not provide device info for its ScannerEntity" warning
   (2027.11 break; same topic as ccpk1/firewalla-local-ha#70).
5. Expose `mac_address` (lowercase, `dr.format_mac` style) and `ip_address` (`None` when the IP is
   `"Unknown"`) through the ScannerEntity properties. Keep `extra_state_attributes` as today
   (`mac` upper-case, `ip`, `switch`, `port`) so the visible `mac`/`ip` attribute values do not change:
   extra attributes are applied after state attributes and win on the same key.
6. `is_connected` returns `self._state == "home"` (unchanged). Initial state: the snapshot pre-populate
   path passes the node's `state` into the device dict, and `__init__` maps it the same way
   `async_update_state` does (`down` / `away` → `not_home`, anything else → `home`; missing → `home`,
   as today). This avoids every tracker reporting `home` from startup until the first poll.
7. Version 0.1.8 in `manifest.json`, CHANGELOG entry. Released from the fork as tag `v0.1.8`; the user
   switches Marketplace to `asucrews/snmp-network-manager` (user choice). No upstream PR.

## Allowed visible changes

- All SNMP tracker states: `unknown` → `home` / `not_home`.
- Tracker attribute `tracking_type`: `position` → `connection`; `in_zones`: `[]` → `["zone.home"]` when
  home; `host_name` absent (no hostname set). `source_type` stays `router`; `mac`, `ip`, `switch`,
  `port` keep today's values.
- Entity IDs, unique IDs, names, devices and enabled state: unchanged.
- Nothing else in the integration (map, sensors, card) changes.

## Verification

- V1 (local): `ruff check .`, `python -m compileall custom_components/snmp_network_manager`,
  `python3 -m unittest discover tests` all pass (CI runs the same).
- V2 (tests): new tests cover: state `home` / `not_home` from `is_connected`; unique_id unchanged
  format; `entity_registry_enabled_default` is True; snapshot `state: down` → `not_home` at init;
  `ip_address` is None for `"Unknown"`; extra attributes unchanged.
- V3 (live, after the user installs 0.1.8 and restarts): no SNMP tracker is `unknown` (excluding
  `unavailable` during startup); a device that is up shows `home`; the entity count and entity IDs match
  before (86 trackers on Dec 22); no new `device_tracker` errors or ScannerEntity device-info warnings in
  the log; the map still loads.

## Tasks in order

- T1: `device_tracker.py`: base class `ScannerEntity` with decisions 1–6. Snapshot pre-populate passes
  `state`.
- T2: tests: add `ScannerEntity` to the HA stubs in `tests/test_correlation.py` (keep `TrackerEntity` so
  nothing else breaks) and a new `tests/test_device_tracker.py` covering V2. Run V1.
- T3: `manifest.json` version 0.1.8, CHANGELOG `[0.1.8]` entry (Fixed section, same style).

## Checkpoints

- CP1 after T3: report commits, V1 output, diff summary. Then review, merge to `main`, tag `v0.1.8`
  and publish a GitHub release (coordinator, after approval).

## Gotchas

- `ScannerEntity.state_attributes` is `@final`; do not override it. Use `extra_state_attributes`.
- `ip_address` / `mac_address` are cached properties keyed on `_attr_ip_address` / `_attr_mac_address`;
  set the `_attr_` values (setting them invalidates the cache) rather than overriding the properties.
- `ScannerEntity.async_prepare_to_add_to_hass` registers connected MACs for DHCP discovery when
  `mac_address`, `unique_id`, `is_connected` and `ip_address` are set; that is fine.
- The HA test stubs set `TrackerEntity = object`; a `ScannerEntity = object` stub means base-class
  behaviour (state) is not exercised by the unit tests. Test `is_connected` and the attributes directly;
  the real state mapping is checked live in V3.

## Review log

- CP1 (e32b40b..9e76bc9): implementer Antigravity Gemini 4 Hydrogen (T1 9758873, T2 880bb51, T3 9e76bc9).
  Pre-review Sonnet: PASS (V1 re-run: ruff clean, compileall OK, 35 tests OK). Codex out of credits →
  Opus review: APPROVED, no blocking findings (checked against HA 2026.12.3 entity/entity_platform code).
- Follow-up notes (non-blocking):
  - F1: `async_update_state` keeps the last IP when a poll has no IP (old code could write `None`). Unplanned
    but accepted.
  - F2: missing `state` → `home` at init but `not_home` on poll (pre-existing); topology always sets `state`.
  - F3: connected trackers with a real IP are now reported to HA DHCP discovery (standard ScannerEntity);
    may show "discovered" prompts after install. Watch during V3.
  - F4: unit tests stub ScannerEntity, so the real state mapping is only checked live (V3).
