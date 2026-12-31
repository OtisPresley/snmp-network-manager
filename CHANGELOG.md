# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.2.0] - 2026-12-31

### 🐛 Fixed
- 🗺️ **LLDP AP Edge Remapping on Discovery Merge (`topology.py`, `tests/test_correlation.py`)**: Rewrote edge `src`/`dst` endpoints when a newly discovered LLDP node merges into an existing canonical stored node ID (e.g., `device:ap:<mac>`) and deduplicated remapped edges preferring live edges over historical ones, preventing orphaned Access Points.
- 🧹 **Superseded Historical LLDP Edge Pruning (`topology.py`, `tests/test_correlation.py`)**: Tracked live `(switch, bridge_port)` LLDP neighbors per poll and skipped restoring stale historical LLDP edges on those same ports so swapped or moved hardware does not leave ghost links behind.
- 📡 **FDB-Only AP Uplink Preservation (`topology.py`)**: Reparented live wired FDB edges onto canonical AP nodes when an AP has no LLDP uplink before purging duplicate infrastructure endpoint nodes in Step 5.7, preventing floating/unconnected APs on switches without LLDP.
- 🏷️ **Generic Placeholder Name Correlation & Enrichment (`topology.py`, `tests/test_correlation.py`)**: Added `is_generic_placeholder_name()` so raw MAC/IP placeholder names no longer trigger roaming-device name mismatch vetoes during MAC correlation, upgrade cleanly to real UniFi client names, and never overwrite friendly names during HA device enrichment.
- 🔗 **Hardware Integration Device Preference (`topology.py`, `tests/test_correlation.py`)**: Updated `get_primary_device()` to prefer hardware integration devices (`is_hardware_integration_device()`) over `snmp_network_manager` tracker devices when multiple HA device registry entries share a MAC address.

---

## [0.1.11] - 2026-12-29

### 🐛 Fixed
- 🗺️ **Automatic Lovelace Card Registration (`frontend.py`)**: Migrated frontend card loading from mutating `lovelace.resources` to Home Assistant's official `add_extra_js_url()` API so the topology card auto-loads reliably across both Storage and YAML Lovelace modes regardless of component load order.

### ⚡ Improved
- 🛡️ **Home Assistant 2026.8+ & HACS Strict Conformance (`topology.py`, `__init__.py`, `snmp-network-manager-card.js`, `manifest.json`)**: Migrated linked integration icons to Home Assistant's Brands Proxy (`/api/brands/integration/...` with `brands/access_token`), removed deprecated `remove_config_entry_id` mutations on foreign-owned devices, enforced executor-only `/proc/net/arp` reads, added HACS `categories` metadata, and standardized CI on the shared strict HACS conformance workflow.

## [0.1.10] - 2026-12-29

### ✨ Added
- 🗺️ **Visual Port Error Badges & Spotlight Mode on Map (`snmp-network-manager-card.js`)**: Added crimson/coral error-edge styling, clickable midpoint `!` SVG badges on errored edges (tracking smoothly with Force layout & drag), switch corner error-count badges, and a clickable **Port Errors** summary pill that spotlights errored edges/switches and shows a port-by-port breakdown strip.
- 🔗 **Consolidated Multi-NIC Map Nodes (`snmp-network-manager-card.js`)**: Consolidated verified multi-NIC sibling endpoints (e.g., Wired + Wi-Fi on the same desktop/laptop) into **1 Map node with 1 link per interface** (with combined IP tooltips and synced drag), while keeping List and Grouped views per-interface.

### 🐛 Fixed
- 📡 **Wireless Mesh AP Retention & Orphan Client Prevention (`topology.py`, `snmp-network-manager-card.js`)**: Promoted `is_ap` nodes to `kind="device"` and `device:ap:<MAC>` *before* Step 5.7 infrastructure endpoint purge so wireless mesh APs learned via FDB (e.g., `AP Garage`) are never purged or leave their clients orphaned, added Step 5.1b UniFi runtime wireless mesh uplink resolution (`AP Garage -> AP Gym`), and ensured AP `(N)` client count badges count only unique consolidated endpoint clients (excluding wireless mesh AP peers).
- 🌐 **Per-MAC IP Preservation for Multi-NIC Devices (`topology.py`)**: Scoped `extract_ip_from_entities()` to the endpoint's own `matching_device` and MAC, preventing composite sibling NICs from overwriting a known per-MAC ARP/UniFi IP address.
- ⚠️ **Accurate Port Error Counting (`topology.py`)**: Excluded pure buffer `out_discards` (with zero RX/TX errors) from flagging `has_port_errors` / `stressed_ports`, while retaining discard counters in edge tooltips.

## [0.1.9] - 2026-12-29

### ✨ Added
- ⚠️ **Switch Port Error & Discard Telemetry on Topology Edges (`topology.py`, `snmp-network-manager-card.js`)**: Polled IF-MIB `ifInErrors`, `ifOutErrors`, `ifInDiscards`, and `ifOutDiscards` (merged with `snmp_switch_manager` client caches) with per-poll counter deltas, highlighting active port-error edges in animated red and historical error edges in amber with tooltips, summary bar counts, switch hover summaries, and List/Grouped badges.

### 🐛 Fixed
- 🔌 **Area-Prefixed Switch Card Correlation (`topology.py`, `snmp-network-manager-card.js`)**: Derived exact `snmp_switch_manager` entity prefixes (`derive_switch_device_slug()` + client-side `_resolveSwitchCardPrefix()`) and preferred `config_entry_id` matching so clicking switch map icons on area-prefixed HA setups never fails with `"Auto-discovery found no matching ports"`.
- 📶 **Live UniFi Runtime Wireless Mapping (`topology.py`)**: Added Step 5.1 to map active wireless clients from loaded `unifi` config entries (`entry.runtime_data.api.clients`) even when individual client `device_tracker` entities are `disabled_by: integration`.
- 🔋 **Duplicate Multi-Entry HA Device Entity Resolution (`topology.py`)**: Extended `get_composite_devices()` to match sibling HA devices sharing non-network integration identifiers or exact MAC connections so battery-powered devices (e.g., X-Sense smoke alarms) and multi-integration appliances resolve their live entities and report `asleep`/`up` accurately instead of `down`.
- 🧩 **Strict Multi-NIC Grouping & Overall Online/Down Status (`topology.py`, `snmp-network-manager-card.js`)**: Prevented `_getSiblingNics()` and backend `compute_multi_nic_overall_states()` from combining dual Wi-Fi endpoints with different IPs or distinct hardware integrations sharing a room name, and reflected the best overall state (`up > asleep > away > down`) consistently across Map, List, Grouped, Summary Bar, and Device Details views while preserving per-interface status.

## [0.1.8] - 2026-12-29

### ⚡ Improved
- 🏷️ **Single-Source Version Resolution (`frontend.py`, `snmp-network-manager-card.js`)**: Derived the frontend cache-busting fallback version directly from `manifest.json` and read the card bundle console version dynamically from `import.meta.url` (`?v=`), eliminating duplicate hardcoded version strings.

### 🐛 Fixed
- 📡 **Device Tracker `home` / `not_home` State Reporting (`device_tracker.py`)**: Subclassed `ScannerEntity` instead of `TrackerEntity` so `is_connected` drives `home` / `not_home` states instead of reporting `unknown`, preserved existing `{entry_id}_tracker_{mac}` unique IDs, enabled state by default, `device_info`, and `extra_state_attributes`, exposed `mac_address` and `ip_address`, and seeded initial tracker state from the cached snapshot.

## [0.1.7] - 2026-12-13

### ✨ Added
- 🔌 **Multi-NIC Network Interfaces Section (`snmp-network-manager-card.js`)**: The Device Details modal now groups sibling endpoints (same linked HA device or same name) into a **Network Interfaces** list showing each NIC's Wi-Fi/Wired type, MAC, IP, state, and switch/AP port, with a **View** button to jump between NICs and an overall best-state header badge.
- 📡 **Aruba Instant (`AI-AP-MIB`) Wireless Client Mapping (`topology.py`)**: Automatically detects Aruba Instant APs/Virtual Controllers (`sysObjectID` `1.3.6.1.4.1.14823.*` / `AOS-8`) and walks `aiAccessPointTable` and `aiClientTable` to map Wi-Fi clients directly to their associated AP nodes (fixing `#4`).

### ⚡ Improved
- 🔌 **Bounded SNMP Concurrency & Conditional Fallbacks (`topology.py`)**: Throttled per-device SNMP queries to 4 concurrent streams to avoid overwhelming embedded switch agents, added `ifDescr` fallback when `ifName` is empty, only walked `BRIDGE-MIB` when `Q-BRIDGE-MIB` returns empty, and replaced single-strike `unsupported_fdb_devices` blacklisting with error-aware retry tracking.
- 🗺️ **Enterprise LLDP Port & Chassis Resolution (`topology.py`)**: Added IEEE 802.1AB `lldpLocPortId` / `lldpLocPortDesc` + `dot1dBasePortIfIndex` local-port resolution (fixing Cisco IOS-XE `local_port` vs `ifIndex` mismatches), `lldpRemChassisId` neighbor matching, non-clobbering LLDP node updates, and cycle-safe FDB fallback linking for unlinked switches and APs.

### 🐛 Fixed
- 🛡️ **Non-String Registry Identifier & Connection Crashes (`__init__.py`, `topology.py`, `device_tracker.py`)**: Hardened MAC/name normalization, device correlation, and topology enrichment against integer, `None`, and non-string Home Assistant `identifiers`, `connections`, `unique_id`, and node attributes (fixing `#2` and `#3`), and guarded Step 7.5 per-node correlation against aborting snapshot saves.
- 📡 **Binary PySNMP `IpAddress` & `OctetString` Parsing (`topology.py`)**: Added `parse_ip()` and updated `parse_mac()` to read `asOctets()` before string stripping so binary MACs starting/ending with whitespace bytes (`0x20`, `0x0A`) and PySNMP `IpAddress` values decode cleanly.
- 💻 **Multi-NIC Cross-Binding Isolation (`topology.py`)**: Prevented secondary NICs on multi-NIC devices (e.g., an unplugged wired Ethernet dock MAC) from cross-binding by name or IP to an HA `device_tracker` bound to a different NIC's MAC address, and self-healed stale cross-bound attributes so each NIC tracks its own IP, state, and `last_seen` independently.
- 📶 **Preserved Monitored AP Nodes Across Polls (`topology.py`)**: Restricted `known_macs` node cleanup strictly to `endpoint` nodes so SNMP-monitored Access Points are never deleted on subsequent polls.
- 🧩 **Home Assistant `DeviceInfo` Dataclass Compatibility (`device_tracker.py`)**: Passed `via_device_id` directly as a keyword argument to `dr.DeviceInfo(...)` instead of mutating `info["via_device_id"]`, resolving the Home Assistant 2027.12 deprecation warning.
- 🧹 **Strict FDB OID Index Validation (`topology.py`)**: Validated exact `Q-BRIDGE-MIB` (7-part) and `BRIDGE-MIB` (6-part) OID index suffixes and `0–255` octet bounds so misaligned enterprise FDB rows cannot produce phantom endpoint MACs.

## [0.1.6] - 2026-11-14

### Fixed
- 🔤 **Saved Layout Coordinate Validation (`snmp-network-manager-card.js`)**: Coerced saved layout `x` and `y` coordinates with `Number()` and skipped non-finite values in `_calculateLayout` before interpolating them into SVG `x1`/`y1`/`x2`/`y2` and `transform` attributes, and escaped `deviceId` in device link `href` attributes.
- 🔗 **Consistent MAC Normalization (`__init__.py`)**: Used shared `normalize_mac()` in `websocket_link_device` when matching device registry connections/identifiers and normalizing stored manual mappings.
- 📡 **Offline State Resolution for Devices Without Companion App & ARP Cache (`topology.py`)**:
  - Excluded non-GPS router/network `device_tracker` entities in `not_home`/`away` state from setting `ha_available = True` in `resolve_device_state()`, preventing laptops and phones without the Home Assistant Companion App or GPS tracking from showing as `Away` instead of `Offline` (`down`) when disconnected from the network.
  - Stopped adding switch ARP cache entries to `active_macs` during topology collection so recently shut-down or disconnected devices with stale switch ARP entries are properly ping-checked and transition to `Offline` (`down`) instead of remaining `Online` (`up`).
- 🔄 **Startup Polling Recovery (`sensor.py`)**: Rescheduled the initial 10-second polling timer in `_schedule_next_update` when Home Assistant is still starting up (`not self.hass.is_running`), preventing background topology polling from stopping permanently on slower startups.
- 🛡️ **Service Device Exclusion & Gateway FDB Linking (`topology.py`)**: Excluded Home Assistant `service` devices (`entry_type == "service"`, such as UniFi WLAN entries) from physical hardware device correlation so gateways like `hades.otispresley.com` are not renamed to domain service names, and linked gateways discovered in switch FDBs when no LLDP edge exists.

## [0.1.5] - 2026-11-06

### Fixed
- 🔤 **Card Config Injection**: Validated color config values (`*_color`) with `CSS.supports("color", value)` (falling back to defaults) and coerced `width`/`height` with `Number()` before they are interpolated into `<style>` blocks, `style=` attributes and `viewBox` in `snmp-network-manager-card.js`.

## [0.1.4] - 2026-11-05

### Fixed
- 🔤 **Comprehensive Attribute XSS Escaping**: 
  - Escaped DOM element `id` attributes (`hoverId`, `edgeId`, `nodeKey`) in `snmp-network-manager-card.js` for SVG map node and edge elements to prevent potential attribute breakout and script execution from arbitrary remote LLDP system names (`device:<sysName>`).
  - Escaped `icon` attribute bindings in `<ha-icon>` elements for custom icons, device icons, child icons, and switch icons.
  - Escaped search query `value` attributes in list and grouped search bars.

---

## [0.1.3] - 2026-11-04

### Fixed
- 🛡️ **Shared Device Registry Protection**: 
  - Restricted device registry removals and detachment in `topology.py` (`async_sync_device_registry` and `enrich_topology`) to devices solely owned by this integration. Shared devices belonging to other integrations (UniFi, router, mobile app, etc.) are now safely detached using `remove_config_entry_id` without deleting the device or wiping external entities.
  - Restricted manual link and unlink operations in `__init__.py` (`websocket_link_device`) to only move entities created by this integration (`platform == DOMAIN`), leaving other integrations' entities, names, identifiers, and connections intact.
  - Prevented overwriting device registry `name` attributes for shared devices in `device_tracker.py` during entity setup and state updates.
- 🎯 **Scoped Entity Cleanup**: Filtered legacy topology sensor registry cleanups in `sensor.py` strictly by `platform == DOMAIN` and the current `config_entry_id`.
- 🔒 **WebSocket Security & Command Validation**:
  - Enforced `@websocket_api.require_admin` on `snmp_network_manager/exclude_device`, `snmp_network_manager/link_device`, and `snmp_network_manager/ping_device`.
  - Added strict IP validation via `ipaddress.ip_address()` in both `websocket_ping_device` and `async_ping` to prevent injection of malicious arguments or options into the ping command.
- 🔤 **Frontend XSS Prevention & HTML Escaping**: Added HTML escaping across `snmp-network-manager-card.js` for all network-discovered and user-supplied strings, including node names, hostnames, IP addresses, MAC addresses, port names, switch names, integration titles, and SVG map/list/grouped view tooltips and labels.

---

## [0.1.2] - 2026-10-24

### Fixed
- 🗺️ **Map View State Synchronization**: Eliminated conflicting frontend `device_tracker` state overrides in `snmp-network-manager-card.js`. Map nodes now directly render using authoritative backend-correlated `node.attrs.state`, resolving discrepancies between Map view, Grouped view, List view, and Device Details modal.
- ⚡ **Non-blocking Event Loop Executor (`topology.py`)**: Wrapped `read_local_arp()` in `hass.async_add_executor_job` to prevent event loop blocking file I/O warnings when reading `/proc/net/arp`.
- 🛠️ **Device Registry Deprecation**: Replaced `device_registry.devices` mapping check with direct iteration in `get_composite_devices()`, eliminating the Home Assistant 2027.9.0 deprecation warning.
- 📋 **HACS Submission Compliance**: Updated `manifest.json` documentation URL to point to `https://github.com/OtisPresley/snmp-network-manager`.

### Added
- 🔄 **Debounced Real-Time Topology Refetching**: Added debounced topology updates in `snmp-network-manager-card.js` on linked entity state changes and client roaming events.

---

## [0.1.1] - 2026-10-24

### Fixed
- 📱 **Mobile Roaming Device Away Detection**:
  - Differentiated GPS geofence (`source_type: "gps"`) from actual local network connectivity.
  - Integrated mobile companion app Wi-Fi (`sensor.<device>_wi_fi_connection`), SSID, and cellular network sensors.
  - Aggregated composite roaming devices (e.g. UniFi client trackers + mobile app entities) so cellular or disconnected phones show `away` even when located at home.
- 🎨 **Layout Button Controls**: Fixed Delete Layout button visibility and enhanced battery device state resolution.

---

## [0.1.0] - 2026-10-20

### Added
- 🗺️ **Interactive Network Topology Map**: Dynamic SVG map card featuring pan, zoom, auto-layout, node dragging, and port-level link details.
- 🔌 **Native SNMP Switch Manager Synergy**: Directly interfaces with configured `snmp_switch_manager` switch clients, walking Bridge-MIB (`1.3.6.1.2.1.17.4.3.1.2`), Q-BRIDGE-MIB (`1.3.6.1.2.1.17.7.1.2.2.1.2`), and LLDP (`1.0.8802.1.1.2.1.4.1.1.9`) to map physical port connections.
- 📶 **Universal Wireless Client Mapping**: Correlates wireless endpoints to connected Access Points using live entity state attributes across UniFi, pfSense, Omada, ASUS, OpenWrt, or generic router integrations without manual configuration or external dependencies.
- 💤 **Smart Asleep vs. Down State Resolution**: Distinguishes active, sleeping/battery-standby (`asleep`), and truly unreachable (`down`) network nodes via native Home Assistant entity tracking.
- 🏷️ **End-to-End Friendly Naming**: Normalizes MAC addresses, reverse DNS lookups, and registry entries into clean, human-friendly names (e.g., `jamie's-macbook-pro` -> `Jamie's Macbook Pro`).
- 🔄 **Composite Device Merging & Entity Binding**: Correlates multi-interface or multi-integration endpoints into primary Home Assistant devices, exposing controls and status in one place.
- ⏱️ **Historical Edge & State Persistence**: Preserves historical topology links across restarts and tracks per-node state change history.
- 🚫 **Granular Exclusions & Purge Rules**: Config Flow options to exclude devices by MAC, IP, or Name regex, with automated cleanup of stale offline nodes.
- ⚡ **Zero-Overhead Asynchronous Architecture**: Optimized asynchronous table walks and event-driven dispatcher updates that never block the Home Assistant event loop.
