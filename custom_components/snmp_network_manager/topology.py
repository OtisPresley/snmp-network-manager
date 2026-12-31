"""Topology Engine for SNMP Network Manager."""
import asyncio
import ipaddress
import logging
import re
import socket
import time
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

# OIDs
OID_IF_DESCR = "1.3.6.1.2.1.2.2.1.2"  # ifDescr (IF-MIB fallback for ifName)
OID_IF_NAME = "1.3.6.1.2.1.31.1.1.1.1"  # ifName (ifXTable)
OID_LLDP_LOC_PORT_ID = "1.0.8802.1.1.2.1.3.7.1.3"  # lldpLocPortId
OID_LLDP_LOC_PORT_DESC = "1.0.8802.1.1.2.1.3.7.1.4"  # lldpLocPortDesc
OID_LLDP_REM_CHASSIS_ID = "1.0.8802.1.1.2.1.4.1.1.5"  # lldpRemChassisId
OID_LLDP_REM_SYS_NAME = "1.0.8802.1.1.2.1.4.1.1.9"  # lldpRemSysName
OID_LLDP_REM_SYS_CAP_ENABLED = "1.0.8802.1.1.2.1.4.1.1.12"  # lldpRemSysCapEnabled
OID_FDB_PORT = "1.3.6.1.2.1.17.4.3.1.2"  # dot1dTpFdbPort (Bridge-MIB)
OID_Q_FDB_PORT = "1.3.6.1.2.1.17.7.1.2.2.1.2"  # dot1qTpFdbPort (Q-BRIDGE-MIB)
OID_ARP_MAC = "1.3.6.1.2.1.4.22.1.2"  # ipNetToMediaPhysAddress (Index: if.IP, Val: MAC)
OID_BASE_MAC = "1.3.6.1.2.1.17.1.1.0"  # dot1dBaseBridgeAddress
OID_SYS_OBJECT_ID = "1.3.6.1.2.1.1.2.0"  # sysObjectID
OID_IF_IN_DISCARDS = "1.3.6.1.2.1.2.2.1.13"  # ifInDiscards
OID_IF_IN_ERRORS = "1.3.6.1.2.1.2.2.1.14"  # ifInErrors
OID_IF_OUT_DISCARDS = "1.3.6.1.2.1.2.2.1.19"  # ifOutDiscards
OID_IF_OUT_ERRORS = "1.3.6.1.2.1.2.2.1.20"  # ifOutErrors

# Aruba Instant (AI-AP-MIB) Enterprise OIDs
OID_ARUBA_ENTERPRISE_PREFIX = "1.3.6.1.4.1.14823."
OID_ARUBA_AI_AP_MAC = "1.3.6.1.4.1.14823.2.3.3.1.2.1.1.1"
OID_ARUBA_AI_AP_NAME = "1.3.6.1.4.1.14823.2.3.3.1.2.1.1.2"
OID_ARUBA_AI_AP_IP = "1.3.6.1.4.1.14823.2.3.3.1.2.1.1.3"
OID_ARUBA_AI_CLIENT_MAC = "1.3.6.1.4.1.14823.2.3.3.1.2.4.1.1"
OID_ARUBA_AI_CLIENT_IP = "1.3.6.1.4.1.14823.2.3.3.1.2.4.1.3"
OID_ARUBA_AI_CLIENT_AP_IP = "1.3.6.1.4.1.14823.2.3.3.1.2.4.1.4"
OID_ARUBA_AI_CLIENT_NAME = "1.3.6.1.4.1.14823.2.3.3.1.2.4.1.5"

MAX_SNMP_CONCURRENCY_PER_DEVICE = 4
FDB_EMPTY_THRESHOLD = 3
FDB_RETRY_INTERVAL_POLLS = 10


def is_aruba_instant_device(sys_descr, sys_object_id=None) -> bool:
    """Return True if sysDescr or sysObjectID identifies an Aruba Instant AP/VC."""
    if sys_object_id is not None and not isinstance(sys_object_id, bool):
        oid_str = str(sys_object_id).strip().lstrip(".")
        if oid_str.startswith(OID_ARUBA_ENTERPRISE_PREFIX):
            return True
    if sys_descr is not None and not isinstance(sys_descr, bool):
        descr_lower = str(sys_descr).lower()
        if "aruba" in descr_lower or "aos-8" in descr_lower or "aos-10" in descr_lower:
            return True
    return False


def _oid_suffix(oid_str: str, base_oid: str) -> str | None:
    """Return the suffix after base_oid + '.' (handling optional leading dots)."""
    clean_oid = str(oid_str or "").strip().lstrip(".")
    clean_base = base_oid.lstrip(".") + "."
    if clean_oid.startswith(clean_base):
        return clean_oid[len(clean_base):]
    return None


def parse_aruba_instant_tables(
    ap_macs,
    ap_names,
    ap_ips,
    client_macs,
    client_ips,
    client_ap_ips,
    client_names,
) -> tuple[dict[str, dict], dict[str, dict]]:
    """Parse Aruba Instant AI-AP-MIB AP and wireless client tables.

    Returns:
        (aruba_aps_by_ip, aruba_clients_by_clean_mac)
    """
    ap_rows: dict[str, dict] = {}
    for oid_str, val in ap_macs or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_AP_MAC)
        if sfx:
            mac = parse_mac(val)
            if mac:
                ap_rows.setdefault(sfx, {})["mac"] = mac
    for oid_str, val in ap_names or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_AP_NAME)
        if sfx and val is not None:
            name = str(val).strip()
            if name:
                ap_rows.setdefault(sfx, {})["name"] = name
    for oid_str, val in ap_ips or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_AP_IP)
        if sfx:
            ip = parse_ip(val)
            if ip:
                ap_rows.setdefault(sfx, {})["ip"] = ip

    aruba_aps: dict[str, dict] = {}
    for row in ap_rows.values():
        if row.get("ip"):
            aruba_aps[row["ip"]] = row

    client_rows: dict[str, dict] = {}
    for oid_str, val in client_macs or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_CLIENT_MAC)
        if sfx:
            mac = parse_mac(val)
            if mac:
                client_rows.setdefault(sfx, {})["mac"] = mac
    for oid_str, val in client_ips or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_CLIENT_IP)
        if sfx:
            ip = parse_ip(val)
            if ip and ip != "0.0.0.0":
                client_rows.setdefault(sfx, {})["ip"] = ip
    for oid_str, val in client_ap_ips or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_CLIENT_AP_IP)
        if sfx:
            ap_ip = parse_ip(val)
            if ap_ip and ap_ip != "0.0.0.0":
                client_rows.setdefault(sfx, {})["ap_ip"] = ap_ip
    for oid_str, val in client_names or []:
        sfx = _oid_suffix(oid_str, OID_ARUBA_AI_CLIENT_NAME)
        if sfx and val is not None:
            cname = str(val).strip()
            if cname and cname.lower() != "unknown":
                client_rows.setdefault(sfx, {})["name"] = cname

    aruba_clients: dict[str, dict] = {}
    for sfx, row in client_rows.items():
        mac = row.get("mac")
        if not mac:
            # Fallback: decode 6-octet client MAC from the OID index suffix
            parts = sfx.split(".")
            if len(parts) == 6:
                try:
                    octets = [int(p) for p in parts]
                    if all(0 <= o <= 255 for o in octets):
                        mac = ":".join(f"{o:02X}" for o in octets)
                        row["mac"] = mac
                except ValueError:
                    pass
        if not mac or not row.get("ap_ip"):
            continue
        clean_mac = normalize_mac(mac)
        if len(clean_mac) == 12:
            aruba_clients[clean_mac] = row

    return aruba_aps, aruba_clients

_DNS_CACHE = {}
_DNS_CACHE_TTL = 3600  # 1 hour

STORAGE_KEY = "snmp_network_topology_db"
STORAGE_VERSION = 1

def normalize_mac(mac) -> str:
    """Normalize a MAC address or identifier by stripping delimiters and uppercasing."""
    if mac is None or isinstance(mac, bool):
        return ""
    s = str(mac).strip()
    if not s:
        return ""
    return s.replace(":", "").replace("-", "").upper()

def is_access_point_name(name) -> bool:
    """Check if a device name indicates an access point."""
    if not name or isinstance(name, bool):
        return False
    s = str(name)
    norm = s.lower()
    return norm.startswith("ap ") or norm == "ap" or s.startswith("AP") or norm.startswith("ap-") or norm.startswith("ap_")

def extract_ip_from_entities(
    hass: HomeAssistant, entities: list, target_mac: str | None = None
) -> str | None:
    """Extract primary IP address from entity state attributes if available."""
    norm_target_mac = normalize_mac(target_mac) if target_mac else ""
    for ent in entities:
        state_val = hass.states.get(ent.entity_id)
        if state_val:
            if norm_target_mac:
                ent_mac = state_val.attributes.get("mac") or state_val.attributes.get("mac_address")
                if ent_mac and normalize_mac(str(ent_mac)) != norm_target_mac:
                    continue
            ip_attr = state_val.attributes.get("ip") or state_val.attributes.get("ip_address") or state_val.attributes.get("host")
            if ip_attr and str(ip_attr) != "Unknown":
                return str(ip_attr)
    return None

def normalize_name(name) -> str:
    """Normalize names for comparison."""
    if name is None or isinstance(name, bool):
        return ""
    s = str(name)
    if not s:
        return ""
    return re.sub(r'[^a-z0-9]', '', s.lower())

def format_friendly_name(n) -> str:
    """Format a friendly name from a host or domain name."""
    if n is None or isinstance(n, bool):
        return ""
    s = str(n)
    if not s:
        return ""
    if re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', s):
        return s.upper()
    if "-" in s or "_" in s or s.islower():
        formatted = s.replace("-", " ").replace("_", " ").title()
        formatted = re.sub(r"([A-Za-z])'S\b", r"\1's", formatted)
        return formatted
    return s

def is_ip_address(s: str) -> bool:
    """Check if a string is a standard IPv4 address."""
    if not s or not isinstance(s, str):
        return False
    return bool(re.match(r'^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$', s.strip()))

_MAC_NAME_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$")


def is_generic_placeholder_name(val: str | None) -> bool:
    """Return True if val is empty, a raw MAC address, or an IP address."""
    if not val:
        return True
    s = str(val).strip()
    if not s:
        return True
    return bool(_MAC_NAME_RE.match(s)) or is_ip_address(s) or s in ("10", "192")


def to_bytes(val) -> bytes:
    """Safely convert any type to bytes for MAC address parsing in Python 3."""
    if val is None:
        return b""
    if hasattr(val, "asOctets"):
        try:
            raw = val.asOctets()
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw)
        except Exception:
            pass
    if isinstance(val, (bytes, bytearray)):
        return bytes(val)
    if isinstance(val, str):
        return bytes([ord(c) for c in val])
    if isinstance(val, (list, tuple)):
        return bytes(val)
    try:
        return bytes(val)
    except Exception:
        return b""

def parse_mac(val) -> str:
    """Parse a MAC address from various SNMP and PySNMP formats."""
    if val is None or isinstance(val, (bool, int)):
        return ""
    if hasattr(val, "asOctets"):
        try:
            raw = val.asOctets()
            if isinstance(raw, (bytes, bytearray)):
                if len(raw) == 6:
                    return ":".join([f"{b:02X}" for b in raw])
                val = raw.decode("utf-8", errors="ignore")
        except Exception:
            pass
    elif isinstance(val, (bytes, bytearray)):
        if len(val) == 6:
            return ":".join([f"{b:02X}" for b in val])
        try:
            val = val.decode("utf-8", errors="ignore")
        except Exception:
            pass

    raw_str = str(val)
    if not raw_str:
        return ""
    val_str = raw_str.strip()
    if val_str.lower().startswith("0x"):
        val_str = val_str[2:]
    cleaned = re.sub(r'[^A-Fa-f0-9]', '', val_str)
    if len(cleaned) == 12:
        return ":".join([cleaned[i:i+2].upper() for i in range(0, 12, 2)])

    if len(raw_str) == 6:
        try:
            char_bytes = bytes([ord(c) for c in raw_str])
            return ":".join([f"{b:02X}" for b in char_bytes])
        except Exception:
            pass

    return ""


def parse_ip(val) -> str:
    """Parse an IPv4 address from PySNMP IpAddress, 4-byte OctetString/bytes, or string."""
    if val is None or isinstance(val, (bool, int)):
        return ""
    if hasattr(val, "asOctets"):
        try:
            raw = val.asOctets()
            if isinstance(raw, (bytes, bytearray)) and len(raw) == 4:
                candidate = ".".join(str(b) for b in raw)
                ipaddress.ip_address(candidate)
                return candidate
        except Exception:
            pass
    if hasattr(val, "prettyPrint"):
        try:
            pp = str(val.prettyPrint()).strip()
            if is_ip_address(pp):
                ipaddress.ip_address(pp)
                return pp
        except Exception:
            pass
    if isinstance(val, (bytes, bytearray)):
        if len(val) == 4:
            candidate = ".".join(str(b) for b in val)
            try:
                ipaddress.ip_address(candidate)
                return candidate
            except ValueError:
                return ""
        val = val.decode("utf-8", errors="ignore")

    raw_str = str(val)
    val_str = raw_str.strip()
    if is_ip_address(val_str):
        try:
            ipaddress.ip_address(val_str)
            return val_str
        except ValueError:
            return ""
    if len(raw_str) == 4:
        try:
            raw4 = bytes([ord(c) for c in raw_str])
            candidate = ".".join(str(b) for b in raw4)
            ipaddress.ip_address(candidate)
            return candidate
        except Exception:
            pass
    return ""


def get_device_by_mac(dev_reg: dr.DeviceRegistry, mac: str) -> dr.DeviceEntry | None:
    """Find a device entry by MAC connection without using deprecated async_get_device."""
    clean_mac = normalize_mac(mac)
    if not clean_mac:
        return None
    for dev in dev_reg.devices:
        for c_type, c_val in dev.connections:
            if c_type == dr.CONNECTION_NETWORK_MAC and c_val is not None:
                if normalize_mac(c_val) == clean_mac:
                    return dev
    return None


def get_device_config_entry_ids(dev) -> list[str]:
    """Get config entry IDs for a device supporting both modern and legacy HA."""
    if not dev:
        return []
    entry_id = getattr(dev, "config_entry_id", None)
    if entry_id:
        return [entry_id]
    if not hasattr(type(dev), "config_entry_id"):
        entries = getattr(dev, "config_entries", None)
        if entries:
            return list(entries)
    return []


def get_composite_devices(dev_reg, dev) -> list:
    """Return all device entries belonging to the same composite device as the given device."""
    if not dev:
        return []
    comp_id = getattr(dev, "composite_device_id", None)
    devices = list(dev_reg.devices)
    if comp_id:
        if hasattr(dev_reg, "async_get_devices_for_composite_device_id"):
            comp_devices = dev_reg.async_get_devices_for_composite_device_id(comp_id)
            if comp_devices:
                matched = list(comp_devices)
            else:
                matched = [d for d in devices if getattr(d, "composite_device_id", None) == comp_id or d.id == comp_id]
        else:
            matched = [d for d in devices if getattr(d, "composite_device_id", None) == comp_id or d.id == comp_id]
    else:
        matched = [dev]
        for d in devices:
            if d.id != dev.id and getattr(d, "composite_device_id", None) == dev.id:
                matched.append(d)

    seen_ids = {d.id for d in matched}

    # Include sibling HA devices sharing the same non-network integration identifier (e.g. duplicate
    # X-Sense/smart-home device entries) or exact MAC connection (e.g. UniFi + LocalThings/SmartThings)
    ignored_ident_domains = {"snmp_network_manager", "snmp_switch_manager", "hacs"}
    shared_idents: set[tuple[str, str]] = set()
    shared_macs: set[str] = set()
    for m_dev in matched:
        for ident in getattr(m_dev, "identifiers", ()) or ():
            if len(ident) >= 2 and ident[0] not in ignored_ident_domains and ident[1] is not None:
                shared_idents.add((str(ident[0]), str(ident[1])))
        for c_type, c_val in getattr(m_dev, "connections", ()) or ():
            if c_type == dr.CONNECTION_NETWORK_MAC and c_val is not None:
                cm = normalize_mac(c_val)
                if cm:
                    shared_macs.add(cm)

    if shared_idents or shared_macs:
        for d in devices:
            if d.id in seen_ids:
                continue
            hit = False
            if shared_idents:
                for ident in getattr(d, "identifiers", ()) or ():
                    if len(ident) >= 2 and ident[0] not in ignored_ident_domains and ident[1] is not None:
                        if (str(ident[0]), str(ident[1])) in shared_idents:
                            hit = True
                            break
            if not hit and shared_macs:
                for c_type, c_val in getattr(d, "connections", ()) or ():
                    if c_type == dr.CONNECTION_NETWORK_MAC and c_val is not None:
                        cm = normalize_mac(c_val)
                        if cm and cm in shared_macs:
                            hit = True
                            break
            if hit:
                matched.append(d)
                seen_ids.add(d.id)

    # Also include devices that share the exact same normalized name for roaming devices (e.g. UniFi tracker device + mobile_app device)
    dev_n = normalize_name(getattr(dev, "name_by_user", None) or dev.name or "")
    roaming_keywords = ("laptop", "phone", "ipad", "iphone", "macbook", "workstation", "pc", "desktop", "tablet", "computer", "watch")
    if dev_n and any(k in dev_n for k in roaming_keywords):
        for d in devices:
            if d.id not in seen_ids:
                d_n = normalize_name(getattr(d, "name_by_user", None) or d.name or "")
                if d_n == dev_n:
                    matched.append(d)
                    seen_ids.add(d.id)
    return matched


def get_primary_device(dev_reg, ent_reg, dev):
    """Return the primary or most populated device entry in a composite group."""
    if not dev:
        return dev
    comp_devices = get_composite_devices(dev_reg, dev)
    if len(comp_devices) <= 1:
        return dev
    hw_candidates = [d for d in comp_devices if is_hardware_integration_device(d)]
    candidates = hw_candidates if hw_candidates else comp_devices
    # 1. Prefer device matching composite_primary_config_entry
    primary_config_entry = getattr(dev, "composite_primary_config_entry", None)
    if primary_config_entry:
        for d in candidates:
            if primary_config_entry in get_device_config_entry_ids(d):
                return d
    # 2. Prefer device with the most non-disabled entities
    best_dev = dev if dev in candidates else candidates[0]
    best_count = 0
    if ent_reg:
        def _get_entries(d_id):
            if hasattr(er, "async_entries_for_device"):
                return er.async_entries_for_device(ent_reg, d_id, include_disabled_entities=False)
            if hasattr(ent_reg, "async_entries_for_device"):
                return ent_reg.async_entries_for_device(d_id, include_disabled_entities=False)
            return []
        best_count = len(_get_entries(best_dev.id))
        for d in candidates:
            count = len(_get_entries(d.id))
            if count > best_count:
                best_dev = d
                best_count = count
    return best_dev


def get_all_device_entities(ent_reg, dev_reg, dev, include_disabled: bool = False) -> list:
    """Get all entity entries for a device, including any composite sibling devices."""
    if not dev or not ent_reg:
        return []
    comp_devices = get_composite_devices(dev_reg, dev) if dev_reg else [dev]
    entities = []
    seen = set()
    for d in comp_devices:
        if hasattr(er, "async_entries_for_device"):
            d_entries = er.async_entries_for_device(ent_reg, d.id, include_disabled_entities=include_disabled)
        elif hasattr(ent_reg, "async_entries_for_device"):
            d_entries = ent_reg.async_entries_for_device(d.id, include_disabled_entities=include_disabled)
        else:
            d_entries = []
        for ent in d_entries:
            if ent.entity_id not in seen:
                seen.add(ent.entity_id)
                entities.append(ent)
    return entities


def is_access_point_device(dev) -> bool:
    """Determine if a Home Assistant device entry represents a wireless access point."""
    if not dev:
        return False
    model = str(dev.model or "").lower()
    manuf = str(dev.manufacturer or "").lower()
    name = str(dev.name_by_user or dev.name or "").lower()

    # Generic keywords indicating access point or wireless mesh node
    ap_keywords = [
        "access point", "accesspoint", "wap", "a.p.", "wireless-ap", "wireless ap",
        "mesh", "extender", "repeater", "booster", "satellite", "airport"
    ]
    if any(k in model or k in name or k in manuf for k in ap_keywords):
        return True

    combined = f"{model} {name}"
    # Word-boundary check for standalone "ap"/"iap" or common AP prefixes (eap, uap, wap, etc.)
    words = set(re.findall(r'[a-z0-9]+', combined))
    if any(w in words for w in ("ap", "iap", "eap", "uap", "wap", "aimesh", "deco", "orbi")):
        return True

    if re.search(r'\b(?:i?ap|eap|uap|wap)\d{2,4}\b', combined):
        return True

    return False


def is_switch_device(name: str, sys_descr: str, dev) -> bool:
    """Determine if a device is a switch (and therefore not a primary gateway)."""
    name_lower = str(name).lower() if name else ""
    if "switch" in name_lower or "stack" in name_lower:
        return True

    if sys_descr:
        descr_lower = str(sys_descr).lower()
        if "switch" in descr_lower or "stack" in descr_lower or "layer 3" in descr_lower:
            return True

    if dev:
        model = str(dev.model).lower() if dev.model else ""
        manuf = str(dev.manufacturer).lower() if dev.manufacturer else ""
        dev_n = str(dev.name).lower() if dev.name else ""
        if "switch" in model or "switch" in manuf or "switch" in dev_n:
            return True

    return False


def is_hardware_integration_device(dev) -> bool:
    """Check if a device has identifiers from a physical hardware integration (ignoring SNMP and package managers)."""
    if not dev:
        return False
    entry_type = getattr(dev, "entry_type", None)
    if entry_type == dr.DeviceEntryType.SERVICE or entry_type == "service":
        return False
    idents = getattr(dev, "identifiers", None)
    if not idents:
        return True
    ignored = {"snmp_network_manager", "snmp_switch_manager", "hacs"}
    return any(ident[0] not in ignored for ident in idents)


def has_conflicting_mac(dev, normalized_mac: str) -> bool:
    """Return True if dev has explicit MAC connection(s) and none match normalized_mac.

    Prevents a secondary NIC on a multi-NIC endpoint (e.g. an unplugged wired
    dock MAC) from cross-binding by name or IP to an HA device_tracker bound to
    a different NIC's MAC address.
    """
    if not normalized_mac or not dev:
        return False
    dev_macs = {
        normalize_mac(c_val)
        for c_type, c_val in getattr(dev, "connections", ())
        if c_type == dr.CONNECTION_NETWORK_MAC and c_val is not None and normalize_mac(c_val)
    }
    return bool(dev_macs) and normalized_mac not in dev_macs


def get_name_words(val: str) -> set:
    """Extract lowercase alphanumeric word tokens of length >= 2 from a name."""
    if not val:
        return set()
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", str(val).lower())
    return {w for w in cleaned.split() if len(w) > 1}


def find_correlated_device(hass: HomeAssistant, mac: str, ip: str, name: str):
    """Find a matching Home Assistant device for an SNMP endpoint."""
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    
    normalized_mac = normalize_mac(mac)
    
    def _has_rich_entities(device_id):
        if not device_id or not ent_reg:
            return False
        d_entries = []
        if hasattr(er, "async_entries_for_device"):
            d_entries = er.async_entries_for_device(ent_reg, device_id, include_disabled_entities=False)
        elif hasattr(ent_reg, "async_entries_for_device"):
            d_entries = ent_reg.async_entries_for_device(device_id, include_disabled_entities=False)
        return any(
            getattr(e, "domain", None) != "device_tracker"
            and getattr(e, "platform", None) not in ("snmp_network_manager", "snmp_switch_manager", "hacs")
            for e in d_entries
        )

    roaming_keywords = {"laptop", "phone", "ipad", "iphone", "macbook", "workstation", "pc", "desktop", "tablet", "computer"}

    def _find_by_name(node_name, require_rich=False):
        if not node_name:
            return None
        t_name = normalize_name(node_name)
        if len(t_name) <= 2:
            return None
        t_words = get_name_words(node_name)
        is_roam = any(k in t_words for k in roaming_keywords)

        # 4a. Exact name match against physical hardware devices
        for dev in dev_reg.devices:
            dev_name = dev.name_by_user or dev.name
            if dev_name and normalize_name(dev_name) == t_name:
                if is_hardware_integration_device(dev) and not has_conflicting_mac(dev, normalized_mac):
                    if not require_rich or _has_rich_entities(dev.id):
                        return dev

        if not is_roam:
            # 4b. Manufacturer match + name containment (e.g. node 'WaterGuru' and dev 'WaterGuru Pool', manuf 'WaterGuru')
            for dev in dev_reg.devices:
                if not is_hardware_integration_device(dev) or has_conflicting_mac(dev, normalized_mac):
                    continue
                manuf = normalize_name(dev.manufacturer)
                dev_name = dev.name_by_user or dev.name
                if manuf and manuf == t_name and len(t_name) >= 4:
                    if dev_name and t_name in normalize_name(dev_name):
                        if not require_rich or _has_rich_entities(dev.id):
                            return dev

            # 4c. Multi-word token subset match (e.g. dev 'Front Door' [2 words] in node 'Front Door Lock' [3 words])
            fuzzy_matches = []
            for dev in dev_reg.devices:
                if not is_hardware_integration_device(dev) or has_conflicting_mac(dev, normalized_mac):
                    continue
                dev_name = dev.name_by_user or dev.name
                dev_words = get_name_words(dev_name)
                if len(dev_words) >= 2 and dev_words.issubset(t_words):
                    if not require_rich or _has_rich_entities(dev.id):
                        fuzzy_matches.append((dev, len(dev_words)))
                elif len(t_words) >= 2 and t_words.issubset(dev_words):
                    if not require_rich or _has_rich_entities(dev.id):
                        fuzzy_matches.append((dev, len(t_words)))

            if fuzzy_matches:
                fuzzy_matches.sort(key=lambda x: x[1], reverse=True)
                return fuzzy_matches[0][0]

        return None

    def _finalize_device(dev):
        if not dev:
            return None
        primary = get_primary_device(dev_reg, ent_reg, dev)
        # If the matched device has no rich entities (e.g. only bare device_tracker from UniFi),
        # prefer a hardware device matching by name that has rich entities (sensors, battery, locks, etc.)
        if primary and name and not _has_rich_entities(primary.id):
            rich_dev = _find_by_name(name, require_rich=True)
            if rich_dev:
                return get_primary_device(dev_reg, ent_reg, rich_dev)
        return primary

    # 1. Search by MAC connection or identifier first
    if normalized_mac:
        for dev in dev_reg.devices:
            for conn in dev.connections:
                if len(conn) > 1 and conn[1] is not None and normalize_mac(conn[1]) == normalized_mac:
                    if is_hardware_integration_device(dev):
                        # Check name compatibility to prevent incorrect merges of roaming adapters
                        if name and dev.name and not is_generic_placeholder_name(name):
                            n1 = normalize_name(name)
                            n2 = normalize_name(dev.name)
                            # Only enforce name check for personal roaming devices (laptops, phones, tablets, etc.)
                            is_roaming = any(k in n1 or k in n2 for k in roaming_keywords)
                            if is_roaming:
                                if len(n1) > 2 and len(n2) > 2 and n1 not in n2 and n2 not in n1:
                                    continue
                        return _finalize_device(dev)
            for ident in dev.identifiers:
                if len(ident) > 1 and ident[1] is not None and normalize_mac(ident[1]) == normalized_mac:
                    if is_hardware_integration_device(dev):
                        # Check name compatibility to prevent incorrect merges of roaming adapters
                        if name and dev.name and not is_generic_placeholder_name(name):
                            n1 = normalize_name(name)
                            n2 = normalize_name(dev.name)
                            # Only enforce name check for personal roaming devices (laptops, phones, tablets, etc.)
                            is_roaming = any(k in n1 or k in n2 for k in roaming_keywords)
                            if is_roaming:
                                if len(n1) > 2 and len(n2) > 2 and n1 not in n2 and n2 not in n1:
                                    continue
                        return _finalize_device(dev)

    # 2. Search by Entity Registry unique_id containing the MAC (other integrations)
    if normalized_mac:
        for entity in ent_reg.entities.values():
            if entity.platform != "snmp_network_manager" and entity.unique_id is not None:
                uniq = normalize_mac(entity.unique_id)
                if uniq and normalized_mac in uniq:
                    if entity.device_id:
                        dev = dev_reg.async_get(entity.device_id)
                        if dev and is_hardware_integration_device(dev):
                            # Check name compatibility to prevent incorrect merges of roaming adapters
                            if name and dev.name and not is_generic_placeholder_name(name):
                                n1 = normalize_name(name)
                                n2 = normalize_name(dev.name)
                                # Only enforce name check for personal roaming devices (laptops, phones, tablets, etc.)
                                is_roaming = any(k in n1 or k in n2 for k in roaming_keywords)
                                if is_roaming:
                                    if len(n1) > 2 and len(n2) > 2 and n1 not in n2 and n2 not in n1:
                                        continue
                            return _finalize_device(dev)

    # 3. Search by IP address
    ip_to_search = str(ip) if (ip and str(ip) != "Unknown") else None
                
    if ip_to_search:
        # Scan states for matching IP (either state value or attributes)
        for state in hass.states.async_all():
            is_match = str(state.state) == ip_to_search
            
            if not is_match:
                ip_attr = state.attributes.get("ip") or state.attributes.get("ip_address") or state.attributes.get("host")
                if ip_attr is not None and str(ip_attr) == ip_to_search:
                    is_match = True
                    
            if is_match:
                entry = ent_reg.async_get(state.entity_id)
                if entry and entry.device_id:
                    dev = dev_reg.async_get(entry.device_id)
                    if dev and is_hardware_integration_device(dev) and not has_conflicting_mac(dev, normalized_mac):
                        return _finalize_device(dev)

    # 4. Search by normalized name match
    if name:
        matched_by_name = _find_by_name(name)
        if matched_by_name:
            return _finalize_device(matched_by_name)
                            
        # 5. Dynamic heuristic: match normalized identifier value substring inside normalized SNMP name
        target_name = normalize_name(name)
        for dev in dev_reg.devices:
            if not is_hardware_integration_device(dev) or has_conflicting_mac(dev, normalized_mac):
                continue
            for ident in dev.identifiers:
                domain_name = ident[0]
                ident_val = str(ident[1])
                if domain_name in ("snmp_network_manager", "snmp_switch_manager", "hacs"):
                    continue
                norm_ident = normalize_name(ident_val)
                # Require minimum length of 6 characters to prevent false matches on short integers/booleans
                if len(norm_ident) >= 6 and norm_ident in target_name:
                    return _finalize_device(dev)
                            
    return None


def resolve_device_state(hass: HomeAssistant, matching_device, dev_entities, current_snmp_state: str) -> str:
    """Resolve the real-time state of a device based on HA registry and SNMP status."""
    if not matching_device:
        return current_snmp_state

    integrations = set()
    for entry_id in get_device_config_entry_ids(matching_device):
        entry = hass.config_entries.async_get_entry(entry_id) if hass else None
        if entry:
            integrations.add(entry.domain)

    # Portable classification
    is_mobile_phone = False
    is_laptop_tablet = False
    is_portable = "mobile_app" in integrations

    dev_model = str(matching_device.model or "").lower()
    dev_mfg = str(matching_device.manufacturer or "").lower()
    dev_name_lower = str(matching_device.name_by_user or matching_device.name or "").lower()

    mobile_keywords = ["phone", "iphone", "android", "mobile", "watch", "pixel", "galaxy"]
    portable_stationary_keywords = ["tablet", "ipad", "laptop", "macbook", "notebook", "chromebook", "surface", "kindle", "e-reader"]

    if any(kw in dev_model or kw in dev_mfg or kw in dev_name_lower for kw in mobile_keywords):
        is_mobile_phone = True
    if any(kw in dev_model or kw in dev_mfg or kw in dev_name_lower for kw in portable_stationary_keywords):
        is_laptop_tablet = True

    # A device is portable if it is mobile or a laptop/tablet or has mobile_app
    is_portable = is_portable or is_mobile_phone or is_laptop_tablet

    # Determine if device is battery-powered based on HA entities/attributes
    is_battery_powered = False
    for ent in dev_entities:
        ent_dc = getattr(ent, "device_class", None) or getattr(ent, "original_device_class", None)
        t_key = getattr(ent, "translation_key", None) or ""
        if ent_dc == "battery" or t_key in ("battery", "battery_level") or "battery" in ent.entity_id.lower():
            is_battery_powered = True
            break
        ent_state = hass.states.get(ent.entity_id) if hass else None
        if ent_state:
            attrs = ent_state.attributes
            if (
                attrs.get("device_class") == "battery"
                or "battery" in attrs
                or "battery_level" in attrs
                or "battery_state" in attrs
                or "battery_percentage" in attrs
            ):
                is_battery_powered = True
                break

    ha_available = False
    has_network_home_tracker = False
    has_network_away_tracker = False
    has_gps_away_tracker = False
    wifi_connected = False
    wifi_disconnected = False
    is_on_cellular = False
    is_standby = False

    for ent in dev_entities:
        if getattr(ent, "platform", None) == "snmp_network_manager":
            continue
        ent_state = hass.states.get(ent.entity_id) if hass else None
        if not ent_state:
            continue

        st = ent_state.state
        domain = getattr(ent, "domain", None) or ent.entity_id.split(".")[0]
        if st not in ["unavailable", "unknown"]:
            # A non-GPS device_tracker (router/network/bluetooth) reporting not_home/away
            # means the device is unreachable on the network, not that HA has live telemetry.
            is_away_network_tracker = (
                domain == "device_tracker"
                and ent_state.attributes.get("source_type") != "gps"
                and st in ["not_home", "away"]
            )
            if not is_away_network_tracker:
                ha_available = True
            if domain in ("media_player", "vacuum", "climate", "switch", "light"):
                if st in ["off", "standby", "idle", "paused"]:
                    is_standby = True

        ent_id_lower = ent.entity_id.lower()

        # 1. Device Trackers
        if domain == "device_tracker":
            source_type = ent_state.attributes.get("source_type")
            if source_type == "gps":
                if st in ["not_home", "away"]:
                    has_gps_away_tracker = True
            else:
                # Router / Network / Bluetooth tracker (e.g. UniFi, SNMP, router, bluetooth)
                if st == "home":
                    has_network_home_tracker = True
                elif st in ["not_home", "away"]:
                    has_network_away_tracker = True

        # 2. Mobile App Wi-Fi and Cellular Connection Sensors
        if "wi_fi_connection" in ent_id_lower or ent_id_lower.endswith("_ssid") or "wifi_connection" in ent_id_lower:
            val = str(st).strip().lower() if st is not None else ""
            if val and val not in ("<not connected>", "not connected", "disconnected", "unavailable", "unknown", "none", "off"):
                wifi_connected = True
            elif val in ("<not connected>", "not connected", "disconnected"):
                wifi_disconnected = True
        elif "network_type" in ent_id_lower:
            val = str(st).strip().lower() if st is not None else ""
            if val == "cellular":
                is_on_cellular = True
            elif val == "wifi":
                wifi_connected = True
        elif "wi_fi_state" in ent_id_lower or "wifi_state" in ent_id_lower or "on_home_wi_fi" in ent_id_lower:
            if st == "off":
                wifi_disconnected = True
            elif st == "on":
                wifi_connected = True

    # State transitions based on Home Assistant tracked state and SNMP status
    if not is_portable:
        # Stationary devices (switches, plugs, TVs, smart locks, pool sensors, etc.):
        # When ha_available is True: battery-powered devices and devices in standby (off/idle) are Asleep; active devices are Up.
        # When ha_available is False: Home Assistant cannot communicate with the device, so it is Offline (down).
        if current_snmp_state == "up" or has_network_home_tracker:
            return "up"
        if ha_available:
            if is_battery_powered or is_standby:
                return "asleep"
            else:
                return "up"
        else:
            return "down"

    # Portable devices (laptops, tablets, mobile phones, watches)
    # Determine local network connection presence
    has_local_connection = (
        (current_snmp_state == "up" or has_network_home_tracker or wifi_connected)
        and not wifi_disconnected
        and not is_on_cellular
        and not has_network_away_tracker
    )

    if is_mobile_phone and not is_laptop_tablet:
        # Pure mobile phones / watches:
        if has_local_connection:
            return "up"
        # If explicitly away from home geofence, or disconnected from Wi-Fi / on cellular / network tracker away
        if has_gps_away_tracker or is_on_cellular or wifi_disconnected or has_network_away_tracker:
            return "away" if ha_available else "down"
        # If not seen on local SNMP and no network/wifi presence
        if current_snmp_state != "up" and not has_network_home_tracker and not wifi_connected:
            return "away" if ha_available else "down"
        # Fallback if HA reports available via GPS home but no local network activity
        if ha_available:
            return "away"
        return "down"
    else:
        # Laptops / tablets:
        if has_local_connection:
            return "up"
        if has_gps_away_tracker or has_network_away_tracker:
            return "away" if ha_available else "down"
        if ha_available:
            return "asleep"
        return "down"

def read_local_arp() -> dict:
    """Read host ARP cache from /proc/net/arp as fallback."""
    mac_to_ip = {}
    try:
        with open("/proc/net/arp", "r") as f:
            lines = f.readlines()
            for line in lines[1:]:
                parts = line.split()
                if len(parts) >= 4:
                    ip = parts[0]
                    mac = parts[3].upper()
                    if mac != "00:00:00:00:00:00":
                        mac_to_ip[mac] = ip
    except Exception:
        pass
    return mac_to_ip

def resolve_lldp_local_port(
    local_port: int,
    lldp_loc_port_id: dict[int, str],
    lldp_loc_port_desc: dict[int, str],
    ifname_map: dict[int, str],
    ifdescr_map: dict[int, str],
    baseport_map: dict[int, int],
) -> tuple[str, str, int | None]:
    """Resolve an LLDP local port number to (port_key, display_name, if_index).

    On enterprise switches (e.g. Cisco IOS-XE), lldpRemLocalPortNum indexes
    lldpLocPortTable (1..28) rather than ifIndex (10101..10128). Resolving via
    lldpLocPortId/lldpLocPortDesc and dot1dBasePortIfIndex ensures LLDP and FDB
    use the exact same physical interface name.
    """
    name_to_ifidx: dict[str, int] = {}
    for idx, pname in ifname_map.items():
        if pname:
            name_to_ifidx.setdefault(pname.strip().lower(), idx)
    for idx, pdesc in ifdescr_map.items():
        if pdesc:
            name_to_ifidx.setdefault(pdesc.strip().lower(), idx)

    loc_id = (lldp_loc_port_id.get(local_port) or "").strip()
    loc_desc = (lldp_loc_port_desc.get(local_port) or "").strip()

    for candidate in (loc_id, loc_desc):
        if candidate:
            matched_idx = name_to_ifidx.get(candidate.lower())
            if matched_idx is not None:
                resolved = ifname_map.get(matched_idx) or candidate
                return resolved, resolved, matched_idx

    bp_if_idx = baseport_map.get(local_port)
    if bp_if_idx is not None and bp_if_idx in ifname_map:
        resolved = ifname_map[bp_if_idx]
        return resolved, resolved, bp_if_idx

    if local_port in ifname_map:
        resolved = ifname_map[local_port]
        return resolved, resolved, local_port

    if loc_id and not re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', loc_id):
        return loc_id, loc_id, None

    if loc_desc:
        return loc_desc, loc_desc, None

    return str(local_port), f"Port {local_port}", None


def derive_switch_device_slug(ent_reg, device_id: str | None, fallback_name: str) -> str:
    """Derive the exact entity prefix used by snmp_switch_manager for a switch device.

    Home Assistant may prepend an area slug to entity IDs (e.g.
    `switch.theater_switch_bonuscloset_gi1_0_1` and
    `sensor.theater_switch_bonuscloset_uptime`), which differs from the bare
    hostname slug (`switch_bonuscloset`). Inspecting the device's registered
    `snmp_switch_manager` entities yields the exact prefix expected by
    `snmp-switch-manager-card`.
    """
    fallback = str(fallback_name or "").lower().replace("-", "_").replace(" ", "_").replace(".", "_")
    if not ent_reg or not device_id:
        return fallback
    try:
        entries = er.async_entries_for_device(ent_reg, device_id, include_disabled_entities=True)
    except Exception:
        return fallback

    ssm_entries = [e for e in entries if getattr(e, "platform", None) == "snmp_switch_manager"]
    if not ssm_entries:
        ssm_entries = list(entries)

    # 1. Most reliable: diagnostic sensors (<prefix>_uptime / <prefix>_device_info)
    for ent in ssm_entries:
        eid = str(getattr(ent, "entity_id", "") or "")
        if not eid.startswith("sensor."):
            continue
        obj_id = eid.split(".", 1)[1]
        for suffix in ("_uptime", "_device_info"):
            if obj_id.endswith(suffix) and len(obj_id) > len(suffix):
                return obj_id[: -len(suffix)]

    # 2. Fallback: longest common underscore-delimited prefix across switch.* entities
    sw_objs = [
        str(getattr(ent, "entity_id", "")).split(".", 1)[1]
        for ent in ssm_entries
        if str(getattr(ent, "entity_id", "")).startswith("switch.")
    ]
    if len(sw_objs) >= 2:
        token_lists = [s.split("_") for s in sw_objs]
        common: list[str] = []
        for parts in zip(*token_lists):
            if len(set(parts)) == 1:
                common.append(parts[0])
            else:
                break
        if common:
            prefix_str = "_".join(common)
            return re.sub(
                r"_(?:gi|ge|te|fa|fo|tw|hu|eth|igc|igb|em|ix|port|po|vl|vlan)\d+(?:_\d+)*$",
                "",
                prefix_str,
                flags=re.IGNORECASE,
            ) or prefix_str
    elif len(sw_objs) == 1:
        parts = sw_objs[0].split("_")
        if len(parts) > 1:
            return "_".join(parts[:-1])

    return fallback


def _counter32_delta(cur: int, prev: int | None) -> int:
    """Compute monotonic 32-bit counter delta (returns 0 on first sample or reset)."""
    if prev is None:
        return 0
    delta = cur - prev
    if delta < 0:
        if prev >= (1 << 31):
            return delta + (1 << 32)
        return 0
    return delta


def compute_multi_nic_overall_states(merged_nodes: dict, edges: list) -> None:
    """Compute overall device state across valid multi-NIC sibling endpoints.

    Preserves each NIC's individual state in `attrs["state"]` (so per-interface
    views still accurately show e.g. Wired=up, Wi-Fi=down) while recording the
    best overall state (`up > asleep > away > down`) in `attrs["overall_state"]`
    for multi-NIC devices. Applies the same strict sibling rules as the frontend:
    never merges two Wi-Fi NICs with different known IPs or distinct physical HA
    integration devices that merely share a room name.
    """
    state_rank = {"up": 4, "asleep": 3, "away": 2, "down": 1}

    wifi_nids: set[str] = set()
    for edge in edges or []:
        src = edge.get("src")
        dst = edge.get("dst")
        if not src or src not in merged_nodes:
            continue
        dst_node = merged_nodes.get(dst) or {}
        if (
            edge.get("attrs", {}).get("type") == "wifi"
            or dst_node.get("attrs", {}).get("is_ap")
            or (dst and ":ap:" in str(dst))
        ):
            wifi_nids.add(src)

    endpoints: list[tuple[str, dict]] = [
        (nid, node)
        for nid, node in merged_nodes.items()
        if node.get("kind") == "endpoint"
    ]

    def _clean_ip(attrs: dict) -> str:
        ip_s = str(attrs.get("ip") or "").strip()
        return ip_s if ip_s and ip_s.lower() != "unknown" else ""

    def _are_siblings(nid_a: str, node_a: dict, nid_b: str, node_b: dict) -> bool:
        a = node_a.get("attrs", {})
        b = node_b.get("attrs", {})
        ip_a, ip_b = _clean_ip(a), _clean_ip(b)
        wifi_a = nid_a in wifi_nids or bool(a.get("is_wireless"))
        wifi_b = nid_b in wifi_nids or bool(b.get("is_wireless"))

        # Rule 1: Never combine two Wi-Fi interfaces with different known IPs
        if wifi_a and wifi_b and ip_a and ip_b and ip_a != ip_b:
            return False

        dev_a = a.get("device_id") or None
        dev_b = b.get("device_id") or None
        if dev_a and dev_b and dev_a == dev_b:
            return True

        name_a = normalize_name(a.get("name", ""))
        name_b = normalize_name(b.get("name", ""))
        if (
            not name_a
            or name_a == "unknown"
            or re.match(r"^[0-9a-f]{12}$", name_a)
            or name_a != name_b
        ):
            return False

        dom_a = a.get("device_domain") or None
        dom_b = b.get("device_domain") or None
        if dom_a and dom_b and dom_a != dom_b:
            return False
        if (dom_a or dom_b) and dev_a and dev_b and dev_a != dev_b:
            if not ip_a or not ip_b or ip_a != ip_b:
                return False

        same_ip = bool(ip_a and ip_b and ip_a == ip_b)
        complementary = wifi_a != wifi_b
        return complementary or same_ip

    for nid, node in endpoints:
        attrs = node.setdefault("attrs", {})
        own_state = str(attrs.get("state") or "down")
        best_state = own_state
        best_rank = state_rank.get(own_state, 0)
        has_sibling = False
        for other_nid, other_node in endpoints:
            if other_nid == nid:
                continue
            if _are_siblings(nid, node, other_nid, other_node):
                has_sibling = True
                o_state = str(other_node.get("attrs", {}).get("state") or "down")
                o_rank = state_rank.get(o_state, 0)
                if o_rank > best_rank:
                    best_state = o_state
                    best_rank = o_rank
        if has_sibling:
            attrs["overall_state"] = best_state
        else:
            attrs.pop("overall_state", None)


class TopologyEngine:
    """Manages topology discovery and graph construction."""

    def __init__(self, hass: HomeAssistant, entry_id: str = None):
        """Initialize the engine."""
        self.hass = hass
        self.entry_id = entry_id
        self.store = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self.unsupported_fdb_devices = set()
        self._fdb_empty_counts: dict[str, int] = {}
        self._fdb_skip_counts: dict[str, int] = {}
        self._prev_port_errors: dict[tuple[str, int], dict[str, int]] = {}
        self.last_api_request_time = 0

    async def _async_resolve_dns(self, ip: str, mac_to_name: dict, mac_upper: str) -> str:
        """Resolve IP address to hostname via reverse DNS with caching."""
        if not ip or ip == "Unknown":
            return "Unknown"
        now = time.time()
        cached_name, cached_time = _DNS_CACHE.get(ip, (None, 0))
        if cached_name and (now - cached_time < _DNS_CACHE_TTL):
            dns_name = cached_name
        else:
            try:
                name_res = await self.hass.async_add_executor_job(
                    socket.gethostbyaddr, ip
                )
                dns_name = name_res[0]
                _DNS_CACHE[ip] = (dns_name, now)
            except Exception:
                _DNS_CACHE[ip] = (None, now)
                dns_name = mac_to_name.get(mac_upper, ip)

        if not dns_name or dns_name == ip:
            dns_name = mac_to_name.get(mac_upper, ip)

        return dns_name or "Unknown"

    def _apply_node_deduplication(self, existing_node: dict, new_ip: str, new_name: str, mac: str, context: str = "Discovery") -> None:
        """Apply standardized deduplication rules when merging node updates."""
        existing_attrs = existing_node.setdefault("attrs", {})
        existing_ip = existing_attrs.get("ip", "Unknown")
        existing_name = existing_attrs.get("name", "")

        # Rule 2: MAC & IP match, Name different -> update name
        if existing_ip != "Unknown" and existing_ip == new_ip:
            if existing_name != new_name and new_name:
                _LOGGER.debug("Deduplication [%s Rule 2]: updating name of %s from '%s' to '%s'", context, mac, existing_name, new_name)
                existing_attrs["name"] = format_friendly_name(new_name)

        # Rule 3: MAC & Name match, IP different -> update IP
        if existing_name and existing_name == new_name:
            if existing_ip != new_ip and new_ip != "Unknown":
                _LOGGER.debug("Deduplication [%s Rule 3]: updating IP of %s from '%s' to '%s'", context, mac, existing_ip, new_ip)
                existing_attrs["ip"] = new_ip

        # Active IP drift update
        if new_ip != "Unknown" and new_ip != existing_ip:
            _LOGGER.debug("Deduplication [%s IP update]: updating IP of MAC %s from '%s' to '%s'", context, mac, existing_ip, new_ip)
            existing_attrs["ip"] = new_ip

    async def get_switch_clients(self):
        """Get all clients from snmp_switch_manager."""
        clients = []
        entries = self.hass.config_entries.async_entries("snmp_switch_manager")
        for entry in entries:
            runtime = getattr(entry, "runtime_data", None)
            if runtime and hasattr(runtime, "client"):
                clients.append((entry.title, runtime.client, entry))
        return clients

    async def fetch_topology(self):
        """Fetch topology data from all switches."""
        clients = await self.get_switch_clients()
        
        # Fetch all switch data in parallel concurrently
        tasks = [self._async_fetch_switch_raw_data(name, client) for name, client, entry in clients]
        raw_results = await asyncio.gather(*tasks)
        
        switch_data = {}
        for (name, client, entry), data in zip(clients, raw_results):
            if data:
                switch_data[name] = data
        
        # Load stored data for persistence and skip lists
        stored_data = await self.store.async_load() or {}
        raw_mappings = stored_data.get("manual_device_mappings", {})
        self.manual_device_mappings = {
            normalize_mac(k): v
            for k, v in raw_mappings.items()
            if normalize_mac(k)
        }
        
        dev_reg = dr.async_get(self.hass)
        ent_reg = er.async_get(self.hass)

        nodes = {}
        edges = []
        
        # Populate switch interface MACs from Device Registry connections first
        known_macs = set()
        known_mac_to_switch_id = {}
        pending_gateway_fdb_links = []
        for dev in dev_reg.devices:
            is_switch = False
            for entry_id in get_device_config_entry_ids(dev):
                entry = self.hass.config_entries.async_get_entry(entry_id)
                if entry and entry.domain == "snmp_switch_manager":
                    is_switch = True
                    break
            if is_switch:
                for conn_type, conn_val in dev.connections:
                    if conn_type == dr.CONNECTION_NETWORK_MAC and conn_val is not None:
                        parsed_conn_mac = parse_mac(conn_val) or str(conn_val).upper()
                        if parsed_conn_mac:
                            known_macs.add(parsed_conn_mac)
        
        # Fallback MAC-to-IP from host's ARP table /proc/net/arp
        mac_to_ip = await self.hass.async_add_executor_job(read_local_arp) if self.hass else {}
        mac_to_name = {}
        active_macs = set()
        
        # Deduplication sets (Using normalized names)
        seen_names = set()
        seen_ips = set()

        # 1. Fetch ARP and identify switches
        for name, client, entry in clients:
            seen_names.add(normalize_name(name))
            
            data = switch_data.get(name) or {}
            arp_entries = data.get("arp_mac") or []
            if not arp_entries:
                arp_entries = data.get("arp_phys") or []
            _LOGGER.info("Found %d ARP entries on %s", len(arp_entries), name)
            
            for oid_str, val in arp_entries:
                parts = oid_str.split(".")
                if len(parts) >= 4:
                    ip_parts = parts[-4:]
                    ip = ".".join(ip_parts)
                    
                    mac = parse_mac(val)
                    if mac:
                        mac_upper = mac.upper()
                        mac_to_ip[mac_upper] = ip

            # Fetch base MAC and add to known_macs
            base_mac_val = data.get("base_mac")
            if base_mac_val:
                base_mac = parse_mac(base_mac_val)
                if base_mac:
                    known_macs.add(base_mac.upper())
                    known_mac_to_switch_id[base_mac.upper()] = f"device:{name}"
                
            # Fetch all network interface MACs for this switch using ifPhysAddress
            if_macs = data.get("if_macs") or []
            parsed_macs = []
            for oid_str, val in if_macs:
                if_mac = parse_mac(val)
                if if_mac:
                    if_mac_upper = if_mac.upper()
                    known_macs.add(if_mac_upper)
                    known_mac_to_switch_id[if_mac_upper] = f"device:{name}"
                    parsed_macs.append(if_mac_upper)
            _LOGGER.info("Fetched %d interface MACs for %s: %s", len(parsed_macs), name, parsed_macs)

        # Map to track which LLDP neighbor is on which switch port
        port_to_neighbor = {}

        # 2. Fetch LLDP and FDB
        for name, client, entry in clients:
            _LOGGER.info("Fetching topology from %s", name)
            data = switch_data.get(name) or {}
            
            switch_id = f"device:{name}"
            host_ip = getattr(client, "host", None) or (entry.data or {}).get("host") or "Unknown"
            is_ap_device = is_access_point_name(name)
            nodes[switch_id] = {
                "kind": "device", 
                "attrs": {
                    "name": name,
                    "ip": host_ip,
                    "integration": "snmp_switch_manager",
                    "device_slug": name.lower().replace("-", "_").replace(" ", "_").replace(".", "_")
                }
            }
            if is_ap_device:
                nodes[switch_id]["attrs"]["is_ap"] = True
            
            # Find HA device for the switch itself (prefer exact config_entry_id match, then normalized name)
            matching_dev = None
            try:
                entry_id_val = getattr(entry, "entry_id", None)
                if entry_id_val:
                    for dev in dev_reg.devices:
                        if entry_id_val in get_device_config_entry_ids(dev):
                            matching_dev = dev
                            break
                if not matching_dev:
                    short_name_clean = normalize_name(name)
                    for dev in dev_reg.devices:
                        if dev.name:
                            dev_name_clean = normalize_name(dev.name)
                            if dev_name_clean == short_name_clean or dev_name_clean == short_name_clean.replace("switch", "") or short_name_clean == dev_name_clean.replace("switch", ""):
                                matching_dev = dev
                                break
                if matching_dev:
                    nodes[switch_id]["attrs"]["device_id"] = matching_dev.id
                    nodes[switch_id]["attrs"]["device_slug"] = derive_switch_device_slug(
                        ent_reg, matching_dev.id, name
                    )

                    dev_model = str(matching_dev.model or "").lower()
                    dev_manuf = str(matching_dev.manufacturer or "").lower()
                    dev_name = str(matching_dev.name or "").lower()

                    # Check if this device registry entry suggests it's an AP
                    if is_access_point_device(matching_dev):
                        nodes[switch_id]["attrs"]["is_ap"] = True

                    # Check if this device registry entry suggests it's a gateway
                    if any(k in dev_manuf or k in dev_model or k in dev_name for k in ["router", "gateway", "firewall"]):
                        nodes[switch_id]["attrs"]["is_gateway"] = True

                    entities = er.async_entries_for_device(ent_reg, matching_dev.id)
                    if entities:
                        preferred_sw_ent = next(
                            (e for e in entities if e.entity_id.endswith("_uptime")),
                            entities[0],
                        )
                        nodes[switch_id]["attrs"]["entity_id"] = preferred_sw_ent.entity_id
            except Exception as e:
                _LOGGER.error("Error finding switch device: %s", e)
            
            # Check if this switch/device is actually a gateway dynamically
            is_gateway = False
            try:
                # Check 1: Check client name
                name_lower = str(name).lower()
                if "gateway" in name_lower or "router" in name_lower or "firewall" in name_lower:
                    is_gateway = True
                    
                # Check 2: SNMP SysDescr
                if not is_gateway:
                    sys_descr = data.get("sys_descr")
                    if sys_descr:
                        sys_descr_str = str(sys_descr).lower()
                        if any(k in sys_descr_str for k in ["router", "gateway", "firewall"]):
                            is_gateway = True
                            
                # Check 3: Check IP addresses (public IP presence)
                if not is_gateway:
                    ip_entries = data.get("ip_addrs") or []
                    for oid_str, val in ip_entries:
                        # 3a. Try parsing IP from OID suffix (OID index represents IP)
                        parts = oid_str.split(".")
                        if len(parts) >= 4:
                            ip_str = ".".join(parts[-4:])
                            try:
                                ip_obj = ipaddress.ip_address(ip_str)
                                if not ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local and not ip_obj.is_unspecified and not ip_obj.is_multicast:
                                    is_gateway = True
                                    break
                            except ValueError:
                                pass
                        
                        # 3b. Fallback: Parse IP from the value itself
                        if not is_gateway and val is not None:
                            val_str = parse_ip(val)
                            if val_str:
                                try:
                                    ip_obj = ipaddress.ip_address(val_str)
                                    if not ip_obj.is_private and not ip_obj.is_loopback and not ip_obj.is_link_local and not ip_obj.is_unspecified and not ip_obj.is_multicast:
                                        is_gateway = True
                                        break
                                except ValueError:
                                    continue

                # Check 4: SNMP ipForwarding OID (1 = forwarding/router)
                if not is_gateway:
                    ip_fwd = data.get("ip_forwarding")
                    if ip_fwd == "1" or ip_fwd == 1:
                        is_gateway = True
                        
                # Overrides: switches with "switch" in the name/metadata are not gateways
                sys_descr_val = data.get("sys_descr")
                if is_gateway and is_switch_device(name, sys_descr_val, matching_dev):
                    is_gateway = False
            except Exception as gw_err:
                _LOGGER.debug("Error during dynamic gateway check for %s: %s", name, gw_err)
                
            if is_gateway:
                nodes[switch_id]["attrs"]["is_gateway"] = True
            else:
                nodes[switch_id]["attrs"]["is_gateway"] = False
            
            # Fetch ifName (with ifDescr fallback) to map ifIndex to physical name
            ifname_map = {}
            ifnames = data.get("if_names") or []
            for oid_str, val in ifnames:
                parts = oid_str.split(".")
                if parts:
                    try:
                        idx = int(parts[-1])
                        val_str = str(val).strip()
                        if val_str:
                            ifname_map[idx] = val_str
                    except ValueError:
                        continue

            ifdescr_map = {}
            ifdescrs = data.get("if_descrs") or []
            for oid_str, val in ifdescrs:
                parts = oid_str.split(".")
                if parts:
                    try:
                        idx = int(parts[-1])
                        val_str = str(val).strip()
                        if val_str:
                            ifdescr_map[idx] = val_str
                            if idx not in ifname_map:
                                ifname_map[idx] = val_str
                    except ValueError:
                        continue

            # Fetch interface speeds
            ifspeed_map = {}
            ifhighspeeds = data.get("if_highspeeds") or []
            for oid_str, val in ifhighspeeds:
                parts = oid_str.split(".")
                if parts:
                    try:
                        idx = int(parts[-1])
                        ifspeed_map[idx] = int(val)
                    except ValueError:
                        continue

            if not ifspeed_map:
                ifspeeds = data.get("if_speeds") or []
                for oid_str, val in ifspeeds:
                    parts = oid_str.split(".")
                    if parts:
                        try:
                            idx = int(parts[-1])
                            ifspeed_map[idx] = int(int(val) / 1000000)
                        except ValueError:
                            continue

            # Build per-port interface error & discard telemetry (from SNMP walk + switch client cache)
            iferrors_map: dict[int, dict[str, int | bool]] = {}
            raw_err_cols: dict[int, dict[str, int]] = {}
            cached_if_errors = (getattr(client, "cache", None) or {}).get("interface_errors") or {}
            if isinstance(cached_if_errors, dict):
                for c_idx, c_row in cached_if_errors.items():
                    if not isinstance(c_row, dict):
                        continue
                    try:
                        idx_i = int(c_idx)
                    except (TypeError, ValueError):
                        continue
                    rec = raw_err_cols.setdefault(idx_i, {})
                    for src_k, dst_k in (
                        ("rx_errors", "in_errors"),
                        ("tx_errors", "out_errors"),
                        ("rx_discards", "in_discards"),
                        ("tx_discards", "out_discards"),
                    ):
                        if c_row.get(src_k) is not None:
                            try:
                                rec[dst_k] = int(c_row[src_k])
                            except (TypeError, ValueError):
                                pass

            for data_key, field_name in (
                ("if_in_errors", "in_errors"),
                ("if_out_errors", "out_errors"),
                ("if_in_discards", "in_discards"),
                ("if_out_discards", "out_discards"),
            ):
                for oid_str, val in (data.get(data_key) or []):
                    parts = oid_str.split(".")
                    if not parts:
                        continue
                    try:
                        idx_i = int(parts[-1])
                        int_val = int(val)
                    except (TypeError, ValueError):
                        continue
                    raw_err_cols.setdefault(idx_i, {})[field_name] = int_val

            stressed_ports: list[dict[str, int | str | bool]] = []
            switch_err_total = 0
            switch_active_errs = False
            for idx_i, cols in raw_err_cols.items():
                in_e = int(cols.get("in_errors", 0))
                out_e = int(cols.get("out_errors", 0))
                in_d = int(cols.get("in_discards", 0))
                out_d = int(cols.get("out_discards", 0))
                prev = self._prev_port_errors.get((name, idx_i))
                err_delta = _counter32_delta(in_e, prev["in_errors"] if prev else None) + _counter32_delta(
                    out_e, prev["out_errors"] if prev else None
                )
                disc_delta = _counter32_delta(in_d, prev["in_discards"] if prev else None) + _counter32_delta(
                    out_d, prev["out_discards"] if prev else None
                )
                self._prev_port_errors[(name, idx_i)] = {
                    "in_errors": in_e,
                    "out_errors": out_e,
                    "in_discards": in_d,
                    "out_discards": out_d,
                }
                tot_e = in_e + out_e
                if tot_e > 0 or err_delta > 0:
                    entry_err: dict[str, int | bool] = {
                        "in_errors": in_e,
                        "out_errors": out_e,
                        "in_discards": in_d,
                        "out_discards": out_d,
                        "port_errors_total": tot_e,
                        "error_delta": err_delta,
                        "discard_delta": disc_delta,
                        "has_port_errors": tot_e > 0,
                        "active_port_errors": err_delta > 0,
                    }
                    iferrors_map[idx_i] = entry_err
                    switch_err_total += tot_e
                    if entry_err["active_port_errors"]:
                        switch_active_errs = True
                    stressed_ports.append(
                        {
                            "if_index": idx_i,
                            "port": ifname_map.get(idx_i, f"Port {idx_i}"),
                            "in_errors": in_e,
                            "out_errors": out_e,
                            "in_discards": in_d,
                            "out_discards": out_d,
                            "error_delta": err_delta,
                            "discard_delta": disc_delta,
                            "active": bool(entry_err["active_port_errors"]),
                        }
                    )

            if stressed_ports:
                stressed_ports.sort(key=lambda r: (not r["active"], -(int(r["error_delta"]) + int(r["in_errors"]) + int(r["out_errors"]))))
                nodes[switch_id]["attrs"]["port_errors_total"] = switch_err_total
                nodes[switch_id]["attrs"]["active_port_errors"] = switch_active_errs
                nodes[switch_id]["attrs"]["stressed_ports"] = stressed_ports[:12]
            else:
                nodes[switch_id]["attrs"]["port_errors_total"] = 0
                nodes[switch_id]["attrs"]["active_port_errors"] = False
                nodes[switch_id]["attrs"]["stressed_ports"] = []

            def _attach_port_errors(edge_attrs: dict, idx_candidate: int | None) -> None:
                if idx_candidate is not None and idx_candidate in iferrors_map:
                    edge_attrs.update(iferrors_map[idx_candidate])

            # Fetch dot1dBasePortIfIndex to map Bridge Port to ifIndex (used by both LLDP and FDB)
            baseport_map = {}
            baseports = data.get("baseports") or []
            for oid_str, val in baseports:
                parts = oid_str.split(".")
                if parts:
                    try:
                        idx = int(parts[-1])
                        baseport_map[idx] = int(val)
                    except ValueError:
                        continue

            # Fetch LLDP
            try:
                lldp_loc_port_id: dict[int, str] = {}
                for oid_str, val in (data.get("lldp_loc_port_id") or []):
                    parts = oid_str.split(".")
                    if parts:
                        try:
                            lldp_loc_port_id[int(parts[-1])] = str(val).strip()
                        except ValueError:
                            continue

                lldp_loc_port_desc: dict[int, str] = {}
                for oid_str, val in (data.get("lldp_loc_port_desc") or []):
                    parts = oid_str.split(".")
                    if parts:
                        try:
                            lldp_loc_port_desc[int(parts[-1])] = str(val).strip()
                        except ValueError:
                            continue

                lldp_caps = {}
                lldp_caps_list = data.get("lldp_caps") or []
                for oid_str, val in lldp_caps_list:
                    parts = oid_str.split(".")
                    if len(parts) >= 2:
                        try:
                            l_port = int(parts[-2])
                            r_idx = int(parts[-1])
                            lldp_caps[(l_port, r_idx)] = val
                        except Exception:
                            pass

                lldp_chassis: dict[tuple[int, int], str] = {}
                for oid_str, val in (data.get("lldp_rem_chassis") or []):
                    parts = oid_str.split(".")
                    if len(parts) >= 2:
                        try:
                            l_port = int(parts[-2])
                            r_idx = int(parts[-1])
                            c_mac = parse_mac(val)
                            if c_mac:
                                lldp_chassis[(l_port, r_idx)] = c_mac
                        except Exception:
                            pass

                lldp_rem_names: dict[tuple[int, int], str] = {}
                for oid_str, val in (data.get("lldp_names") or []):
                    parts = oid_str.split(".")
                    rem_name = str(val).strip()
                    if rem_name and len(parts) >= 3:
                        try:
                            l_port = int(parts[-2])
                            r_idx = int(parts[-1])
                            lldp_rem_names[(l_port, r_idx)] = rem_name
                        except ValueError:
                            continue

                def is_wlan_ap(val) -> bool:
                    try:
                        val_bytes = to_bytes(val)
                        if val_bytes:
                            # In standard LLDP System Capabilities Enabled bit map, bit 3 (0x10) is WLAN AP
                            return bool(val_bytes[0] & 0x10)
                    except Exception:
                        pass
                    return False

                lldp_keys = list(dict.fromkeys(list(lldp_rem_names.keys()) + list(lldp_chassis.keys())))
                for local_port, rem_index in lldp_keys:
                    rem_name = lldp_rem_names.get((local_port, rem_index), "")
                    rem_chassis_mac = lldp_chassis.get((local_port, rem_index), "")
                    if not rem_name and not rem_chassis_mac:
                        continue

                    short_name = rem_name.split(".")[0] if rem_name else rem_chassis_mac
                    rem_node_id = None
                    if rem_chassis_mac and rem_chassis_mac in known_mac_to_switch_id:
                        rem_node_id = known_mac_to_switch_id[rem_chassis_mac]
                    elif short_name:
                        short_norm = normalize_name(short_name)
                        for existing_nid, existing_node in nodes.items():
                            if existing_nid.startswith("device:") and normalize_name(existing_node.get("attrs", {}).get("name", "")) == short_norm:
                                rem_node_id = existing_nid
                                break
                    if not rem_node_id:
                        rem_node_id = f"device:{short_name}"

                    if rem_node_id == switch_id:
                        continue

                    # Preserve existing configured node attributes instead of clobbering them
                    if rem_node_id not in nodes:
                        nodes[rem_node_id] = {"kind": "device", "attrs": {"name": short_name}}
                    else:
                        nodes[rem_node_id].setdefault("attrs", {}).setdefault("name", short_name)
                    if rem_chassis_mac and not nodes[rem_node_id]["attrs"].get("mac"):
                        nodes[rem_node_id]["attrs"]["mac"] = rem_chassis_mac
                    seen_names.add(normalize_name(short_name))

                    # HA Correlation for APs (by name, capabilities, or chassis MAC)
                    is_ap = bool(nodes[rem_node_id]["attrs"].get("is_ap")) or is_access_point_name(short_name)

                    caps_val = lldp_caps.get((local_port, rem_index))
                    if caps_val and is_wlan_ap(caps_val):
                        is_ap = True
                        _LOGGER.info("Identified %s as an AP via LLDP capabilities", short_name)

                    if is_ap:
                        nodes[rem_node_id]["attrs"]["is_ap"] = True
                        if not nodes[rem_node_id]["attrs"].get("device_id"):
                            matched_ap_dev = get_device_by_mac(dev_reg, rem_chassis_mac) if rem_chassis_mac else None
                            if not matched_ap_dev and short_name:
                                short_name_clean = normalize_name(short_name)
                                for dev in dev_reg.devices:
                                    if dev.name and normalize_name(dev.name) == short_name_clean:
                                        matched_ap_dev = dev
                                        break
                            if matched_ap_dev:
                                nodes[rem_node_id]["attrs"]["device_id"] = matched_ap_dev.id
                                entities = er.async_entries_for_device(ent_reg, matched_ap_dev.id)
                                if entities:
                                    active_entities = [e for e in entities if not e.disabled_by and not e.hidden_by]
                                    preferred = None
                                    for e in active_entities:
                                        if e.domain == "button" and ("restart" in e.entity_id or "reboot" in e.entity_id):
                                            preferred = e
                                            break
                                    if not preferred:
                                        for e in active_entities:
                                            if e.domain in ["switch", "light", "media_player"]:
                                                preferred = e
                                                break
                                    if not preferred and active_entities:
                                        preferred = active_entities[0]
                                    if not preferred and entities:
                                        preferred = entities[0]
                                    if preferred:
                                        nodes[rem_node_id]["attrs"]["entity_id"] = preferred.entity_id

                    local_port_name, port_name_val, resolved_if_idx = resolve_lldp_local_port(
                        local_port,
                        lldp_loc_port_id,
                        lldp_loc_port_desc,
                        ifname_map,
                        ifdescr_map,
                        baseport_map,
                    )
                    port_to_neighbor[(switch_id, local_port_name)] = rem_node_id

                    edge_attrs = {
                        "bridge_port": port_name_val,
                        "port_name": port_name_val
                    }
                    err_if_idx = resolved_if_idx if resolved_if_idx is not None else local_port
                    speed = ifspeed_map.get(err_if_idx)
                    if speed is not None:
                        edge_attrs["speed"] = speed
                    _attach_port_errors(edge_attrs, err_if_idx)

                    _LOGGER.debug("Created LLDP edge: %s -> %s on port %s", switch_id, rem_node_id, local_port_name)
                    edges.append({
                        "kind": "lldp",
                        "src": switch_id,
                        "dst": rem_node_id,
                        "attrs": edge_attrs
                    })
            except Exception as e:
                _LOGGER.error("Failed to process LLDP from %s: %s", name, e)
                
            # Fetch ifOperStatus to check if ports are actually up
            ifstatus_map = {}
            ifstatus = data.get("if_operstatus") or []
            for oid_str, val in ifstatus:
                parts = oid_str.split(".")
                if parts:
                    try:
                        idx = int(parts[-1])
                        ifstatus_map[idx] = int(val)
                    except ValueError:
                        continue
                
            # Fetch FDB
            try:
                if name in self.unsupported_fdb_devices:
                    skip_count = self._fdb_skip_counts.get(name, 0) + 1
                    if skip_count < FDB_RETRY_INTERVAL_POLLS:
                        self._fdb_skip_counts[name] = skip_count
                        _LOGGER.debug(
                            "Skipping FDB poll for %s (%d/%d until retry)",
                            name, skip_count, FDB_RETRY_INTERVAL_POLLS,
                        )
                        continue
                    self._fdb_skip_counts[name] = 0
                    self.unsupported_fdb_devices.discard(name)
                    _LOGGER.debug("Retrying FDB poll for previously empty device %s", name)
                    
                q_fdb_raw = data.get("q_fdb")
                fdb_raw = data.get("fdb")
                fdb_entries = q_fdb_raw
                using_q_mib = True
                
                if not fdb_entries:
                    _LOGGER.info("Q-BRIDGE-MIB returned no FDB entries for %s, falling back to Bridge-MIB", name)
                    fdb_entries = fdb_raw or []
                    using_q_mib = False
                    
                if fdb_entries:
                    self._fdb_empty_counts[name] = 0
                    self._fdb_skip_counts[name] = 0
                    self.unsupported_fdb_devices.discard(name)
                else:
                    # Only count toward unsupported threshold when walks succeeded cleanly (not timeouts/errors)
                    had_snmp_error = q_fdb_raw is None or fdb_raw is None
                    is_ap_node = bool(nodes[switch_id]["attrs"].get("is_ap"))
                    if had_snmp_error:
                        _LOGGER.info("FDB SNMP query errored or timed out for %s; will retry on next poll.", name)
                    elif not is_ap_node:
                        empty_count = self._fdb_empty_counts.get(name, 0) + 1
                        self._fdb_empty_counts[name] = empty_count
                        if empty_count >= FDB_EMPTY_THRESHOLD:
                            _LOGGER.info(
                                "Device %s returned no FDB entries for %d consecutive polls. Throttling FDB retries.",
                                name, empty_count,
                            )
                            self.unsupported_fdb_devices.add(name)
                        else:
                            _LOGGER.info(
                                "Device %s returned no FDB entries (%d/%d); will retry on next poll.",
                                name, empty_count, FDB_EMPTY_THRESHOLD,
                            )
                    
                for oid_str, val in fdb_entries:
                    base_oid = OID_Q_FDB_PORT if using_q_mib else OID_FDB_PORT
                    suffix = _oid_suffix(oid_str, base_oid)
                    if suffix is None:
                        continue
                    suffix_parts = suffix.split(".")
                    if using_q_mib:
                        # dot1qTpFdbPort index is <fdbId>.<m1>.<m2>.<m3>.<m4>.<m5>.<m6>
                        if len(suffix_parts) != 7:
                            continue
                        mac_parts = suffix_parts[1:7]
                    else:
                        # dot1dTpFdbPort index is <m1>.<m2>.<m3>.<m4>.<m5>.<m6>
                        if len(suffix_parts) != 6:
                            continue
                        mac_parts = suffix_parts

                    try:
                        octets = [int(p) for p in mac_parts]
                        if not all(0 <= o <= 255 for o in octets):
                            continue
                        mac = ":".join([f"{o:02X}" for o in octets])
                        mac_upper = mac.upper()
                        active_macs.add(mac_upper)

                        port = int(val)
                        if_idx = baseport_map.get(port)
                        
                        if if_idx is not None:
                            port_name = ifname_map.get(if_idx, str(port))
                        else:
                            port_name = ifname_map.get(port, str(port))

                        if mac_upper in known_macs:
                            target_switch_id = known_mac_to_switch_id.get(mac_upper)
                            if target_switch_id and target_switch_id != switch_id:
                                speed_mbps = ifspeed_map.get(if_idx) if if_idx is not None else ifspeed_map.get(port)
                                pending_gateway_fdb_links.append((switch_id, target_switch_id, port_name, speed_mbps))
                            continue
                        
                        endpoint_id = f"endpoint:{mac_upper}"
                        ip = mac_to_ip.get(mac_upper, "Unknown")
                        
                        # Perform Reverse DNS lookup
                        dns_name = await self._async_resolve_dns(ip, mac_to_name, mac_upper)
                            
                        # Try to find existing device in HA registry to get its name
                        ha_device = get_device_by_mac(dev_reg, mac)

                        # format_friendly_name defined at module level

                        short_name = ""
                        if ha_device and ha_device.name_by_user:
                            short_name = format_friendly_name(ha_device.name_by_user)
                            
                        if not short_name:
                            # Prefer a newly resolved, valid DNS name if available
                            if dns_name and dns_name != ip and dns_name != "Unknown" and not re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', dns_name) and not is_ip_address(dns_name):
                                short_name = format_friendly_name(dns_name.split(".")[0])
                            elif ha_device and ha_device.name:
                                short_name = format_friendly_name(ha_device.name)
                            else:
                                short_name = mac
                        
                        # Cross-board Deduplication (by endpoint_id/MAC to preserve Multi-NIC endpoints)
                        if endpoint_id not in nodes:
                            if short_name:
                                seen_names.add(normalize_name(short_name))
                            if ip != "Unknown":
                                seen_ips.add(ip)
                                
                            nodes[endpoint_id] = {
                                "kind": "endpoint", 
                                "attrs": {
                                    "mac": mac,
                                    "ip": ip,
                                    "name": short_name
                                }
                            }
                        
                        # HA Correlation: Find device by MAC or manual mapping/IP attribute fallbacks
                        try:
                            device = None
                            mac_key = normalize_mac(mac)
                            is_explicitly_unlinked = False
                            if hasattr(self, "manual_device_mappings") and mac_key in self.manual_device_mappings:
                                manual_device_id = self.manual_device_mappings[mac_key]
                                if manual_device_id == "unlinked" or not manual_device_id:
                                    is_explicitly_unlinked = True
                                else:
                                    device = dev_reg.async_get(manual_device_id)
                                    
                            if not device and not is_explicitly_unlinked:
                                device = find_correlated_device(self.hass, mac, ip, short_name)
                                
                            if device and endpoint_id in nodes:
                                nodes[endpoint_id]["attrs"]["device_id"] = device.id
                                if device.name and not re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', str(device.name)):
                                    nodes[endpoint_id]["attrs"]["name"] = format_friendly_name(device.name_by_user or device.name)
                                    
                                # Only fill missing IP from HA entity states (never clobber a known per-MAC ARP/UniFi IP)
                                existing_ip = nodes[endpoint_id]["attrs"].get("ip")
                                if not existing_ip or str(existing_ip) == "Unknown":
                                    dev_entities = er.async_entries_for_device(ent_reg, device.id)
                                    primary_ip = extract_ip_from_entities(self.hass, dev_entities, target_mac=mac)
                                    if primary_ip:
                                        nodes[endpoint_id]["attrs"]["ip"] = primary_ip
                                        ip = primary_ip
                                    
                                # Check if it is an AP
                                if is_access_point_device(device):
                                    nodes[endpoint_id]["attrs"]["is_ap"] = True
                                    _LOGGER.debug("Identified %s as an AP", device.name)
                                
                                entities = er.async_entries_for_device(ent_reg, device.id)
                                if entities:
                                    active_entities = [e for e in entities if not e.disabled_by and not e.hidden_by]
                                    
                                    preferred = None
                                    # Look for preferred control domains
                                    preferred_domains = ["media_player", "switch", "light", "camera", "climate", "vacuum", "cover", "lock", "remote", "fan"]
                                    for e in active_entities:
                                        if e.domain in preferred_domains:
                                            preferred = e
                                            break
                                            
                                    if not preferred and active_entities:
                                        preferred = active_entities[0]
                                        
                                    if not preferred and entities:
                                        preferred = entities[0]
                                        
                                    if preferred:
                                        nodes[endpoint_id]["attrs"]["entity_id"] = preferred.entity_id
                                        nodes[endpoint_id]["attrs"]["domain"] = preferred.domain
                        except Exception as e:
                            _LOGGER.error("Error during device correlation for %s: %s", mac, e)
                        
                        target_id = switch_id
                            
                        neighbor_id = port_to_neighbor.get((switch_id, port_name))
                        if neighbor_id:
                            # Check if the neighbor is an AP
                            neighbor_node = nodes.get(neighbor_id)
                            is_ap_neighbor = False
                            if neighbor_node:
                                is_ap_neighbor = neighbor_node.get("attrs", {}).get("is_ap", False)
                            
                            if is_ap_neighbor:
                                # Map the client directly to the AP instead of the switch
                                target_id = neighbor_id
                            else:
                                # Switch-to-switch trunk: skip
                                continue
                            
                        edge_attrs = {"bridge_port": port_name}
                        lookup_idx = baseport_map[port] if port in baseport_map else port
                        speed = ifspeed_map.get(lookup_idx)
                        if speed is not None:
                            edge_attrs["speed"] = speed
                        _attach_port_errors(edge_attrs, lookup_idx)
                            
                        _LOGGER.debug("Created FDB edge: %s -> %s on port %s (%s)", endpoint_id, target_id, port_name, name)
                        edges.append({
                            "kind": "fdb",
                            "src": endpoint_id,
                            "dst": target_id,
                            "attrs": edge_attrs
                        })
                    except (ValueError, IndexError):
                        continue
            except Exception as e:
                _LOGGER.error("Failed to fetch FDB from %s: %s", name, e)
                
        _LOGGER.info("PORT TO NEIGHBOR MAP: %s", {f"{k[0]}:{k[1]}": v for k, v in port_to_neighbor.items()})

        # Link infrastructure devices (gateways, APs, switches) discovered in switch FDBs when no LLDP edge connects them
        def _has_edge_between(a: str, b: str) -> bool:
            return any(
                (e.get("src") == a and e.get("dst") == b)
                or (e.get("src") == b and e.get("dst") == a)
                for e in edges
            )

        # Pass 1: Gateways
        for src_sw, dst_gw, p_name, speed_mbps in pending_gateway_fdb_links:
            if not nodes.get(dst_gw, {}).get("attrs", {}).get("is_gateway"):
                continue
            if (src_sw, p_name) in port_to_neighbor:
                continue
            if not _has_edge_between(src_sw, dst_gw):
                edge_attrs = {"bridge_port": p_name}
                if speed_mbps is not None:
                    edge_attrs["speed"] = speed_mbps
                edges.append({
                    "kind": "fdb",
                    "src": src_sw,
                    "dst": dst_gw,
                    "attrs": edge_attrs,
                })
                _LOGGER.debug("Linked gateway %s to %s on port %s via FDB", dst_gw, src_sw, p_name)

        # Pass 2: Access Points learned via switch FDB when LLDP did not connect them
        for src_sw, dst_ap, p_name, speed_mbps in pending_gateway_fdb_links:
            src_attrs = nodes.get(src_sw, {}).get("attrs", {})
            dst_attrs = nodes.get(dst_ap, {}).get("attrs", {})
            if src_attrs.get("is_ap") or not dst_attrs.get("is_ap"):
                continue
            if (src_sw, p_name) in port_to_neighbor:
                continue
            if not _has_edge_between(src_sw, dst_ap):
                edge_attrs = {"bridge_port": p_name, "port_name": p_name}
                if speed_mbps is not None:
                    edge_attrs["speed"] = speed_mbps
                edges.append({
                    "kind": "lldp",
                    "src": src_sw,
                    "dst": dst_ap,
                    "attrs": edge_attrs,
                })
                port_to_neighbor[(src_sw, p_name)] = dst_ap
                # Move endpoints learned on this AP uplink port under the AP node
                for edge in edges:
                    if (
                        edge.get("kind") == "fdb"
                        and edge.get("dst") == src_sw
                        and edge.get("attrs", {}).get("bridge_port") == p_name
                        and nodes.get(edge.get("src"), {}).get("kind") == "endpoint"
                    ):
                        edge["dst"] = dst_ap
                _LOGGER.debug("Linked AP %s to %s on port %s via FDB", dst_ap, src_sw, p_name)

        # Pass 3: Unlinked Switch-to-Switch pairs (cycle-safe connected-components check)
        uf_parent: dict[str, str] = {}

        def _uf_find(x: str) -> str:
            while uf_parent.get(x, x) != x:
                uf_parent[x] = uf_parent.get(uf_parent[x], uf_parent[x])
                x = uf_parent[x]
            return x

        def _uf_union(a: str, b: str) -> bool:
            ra, rb = _uf_find(a), _uf_find(b)
            if ra == rb:
                return False
            uf_parent[rb] = ra
            return True

        for edge in edges:
            e_src, e_dst = edge.get("src"), edge.get("dst")
            if e_src and e_dst and str(e_src).startswith("device:") and str(e_dst).startswith("device:"):
                _uf_union(e_src, e_dst)

        for src_sw, dst_sw, p_name, speed_mbps in pending_gateway_fdb_links:
            src_attrs = nodes.get(src_sw, {}).get("attrs", {})
            dst_attrs = nodes.get(dst_sw, {}).get("attrs", {})
            if src_attrs.get("is_ap") or dst_attrs.get("is_ap") or dst_attrs.get("is_gateway"):
                continue
            if (src_sw, p_name) in port_to_neighbor:
                continue
            if not _has_edge_between(src_sw, dst_sw) and _uf_union(src_sw, dst_sw):
                edge_attrs = {"bridge_port": p_name, "port_name": p_name}
                if speed_mbps is not None:
                    edge_attrs["speed"] = speed_mbps
                edges.append({
                    "kind": "lldp",
                    "src": src_sw,
                    "dst": dst_sw,
                    "attrs": edge_attrs,
                })
                port_to_neighbor[(src_sw, p_name)] = dst_sw
                _LOGGER.debug("Linked switch %s to %s on port %s via FDB", dst_sw, src_sw, p_name)

        # Persistence: Use stored nodes and edges
        stored_nodes = stored_data.get("nodes", {})
        stored_edges = stored_data.get("last_snapshot", {}).get("graph", {}).get("edges", [])
        
        # Deduplicate current edges by signature (src, dst, kind)
        seen_edges_signatures = set()
        deduplicated_edges = []
        for edge in edges:
            if "src" in edge and "dst" in edge:
                sig = (edge["src"], edge["dst"], edge.get("kind", ""))
                if sig not in seen_edges_signatures:
                    seen_edges_signatures.add(sig)
                    deduplicated_edges.append(edge)
        edges = deduplicated_edges
        
        # Track which endpoints have newly discovered edges in this active poll
        endpoints_with_new_edges = set()
        live_lldp_ports: set[tuple[str, str]] = set()
        for edge in edges:
            if edge.get("kind") == "fdb" and edge.get("src"):
                endpoints_with_new_edges.add(edge["src"])
            elif edge.get("kind") == "lldp" and edge.get("src"):
                bp = str(edge.get("attrs", {}).get("bridge_port") or "").strip().lower()
                if bp:
                    live_lldp_ports.add((edge["src"], bp))

        # Keep connecting lines for nodes that weren't seen in this poll, avoiding duplicates
        for s_edge in stored_edges:
            if s_edge.get("src") and s_edge.get("dst"):
                if s_edge.get("kind") == "lldp":
                    bp = str(s_edge.get("attrs", {}).get("bridge_port") or "").strip().lower()
                    if bp and (s_edge["src"], bp) in live_lldp_ports:
                        continue
                # If this is an FDB edge, and we already found a new edge for this endpoint in this poll,
                # skip restoring the stale historical edge (unless it is a historical WiFi edge)!
                if s_edge.get("kind") == "fdb":
                    is_wifi = s_edge.get("attrs", {}).get("type") == "wifi"
                    if s_edge["src"] in endpoints_with_new_edges and not is_wifi:
                        continue
                    
                    dst_id = s_edge.get("dst", "")
                    if dst_id.startswith("device:"):
                        dst_name = dst_id.split(":", 1)[1]
                        if dst_name in switch_data:
                            # Verify if the bridge_port is valid for this switch
                            s_data = switch_data[dst_name]
                            valid_ports = set()
                            for port_list in (s_data.get("if_names") or [], s_data.get("if_descrs") or []):
                                if isinstance(port_list, (list, tuple)):
                                    for item in port_list:
                                        if isinstance(item, (list, tuple)) and len(item) == 2:
                                            val_p = str(item[1]).strip().lower()
                                            if val_p:
                                                valid_ports.add(val_p)
                            
                            bridge_port = s_edge.get("attrs", {}).get("bridge_port")
                            if valid_ports and bridge_port and str(bridge_port).strip().lower() not in valid_ports:
                                _LOGGER.info(
                                    "Discarding invalid historical edge: %s -> %s on port %s (port not valid on switch)",
                                    s_edge.get("src"), dst_id, bridge_port
                                )
                                continue
                    
                sig = (s_edge["src"], s_edge["dst"], s_edge.get("kind", ""))
                if sig not in seen_edges_signatures:
                    seen_edges_signatures.add(sig)
                    s_edge_copy = dict(s_edge)
                    s_edge_copy["attrs"] = dict(s_edge.get("attrs") or {})
                    s_edge_copy["attrs"]["is_historical"] = True
                    edges.append(s_edge_copy)
        
        # Startup Deduplication by MAC Address
        stored_nodes_by_mac = {}
        cleaned_stored_nodes = {}
        for nid, node in stored_nodes.items():
            mac = str(node.get("attrs", {}).get("mac") or "").upper()
            if not mac:
                cleaned_stored_nodes[nid] = node
                continue
                
            if mac not in stored_nodes_by_mac:
                stored_nodes_by_mac[mac] = (nid, node)
                cleaned_stored_nodes[nid] = node
            else:
                # Found duplicate MAC in startup database
                existing_nid, existing_node = stored_nodes_by_mac[mac]
                new_ip = node.get("attrs", {}).get("ip", "Unknown")
                new_name = node.get("attrs", {}).get("name", "")
                
                # Apply standardized deduplication rules
                self._apply_node_deduplication(existing_node, new_ip, new_name, mac, context="Startup")
                
                if node.get("kind") == "device" and existing_node.get("kind") != "device":
                    existing_node["kind"] = "device"
                    
                # Remap edges pointing to the duplicate node
                for edge in edges:
                    if edge.get("src") == nid:
                        edge["src"] = existing_nid
                    if edge.get("dst") == nid:
                        edge["dst"] = existing_nid
                        
        stored_nodes = cleaned_stored_nodes

        # Merge with stored nodes
        merged_nodes = {}
        
        # Add all stored nodes as "down" initially
        nodes_to_ping = []
        for node_id, node in stored_nodes.items():
            mac = str(node.get("attrs", {}).get("mac") or "")
            mac_upper = mac.upper()
            
            # If the stored node has no IP or Unknown IP, try to resolve it from mac_to_ip
            current_ip = str(node.get("attrs", {}).get("ip") or "Unknown")
            if (not current_ip or current_ip == "Unknown") and mac_upper in mac_to_ip:
                node["attrs"]["ip"] = mac_to_ip[mac_upper]
                _LOGGER.debug("Resolved stored node %s IP to %s from ARP table", node_id, mac_to_ip[mac_upper])
                current_ip = mac_to_ip[mac_upper]
                
            # Resolve/Update friendly name from DNS if the IP is known
            current_name = str(node.get("attrs", {}).get("name") or "")
            if current_ip != "Unknown":
                dns_name = await self._async_resolve_dns(current_ip, mac_to_name, mac_upper)
                
                ha_device = get_device_by_mac(dev_reg, mac)
                if ha_device and ha_device.name_by_user:
                    node["attrs"]["name"] = format_friendly_name(ha_device.name_by_user)
                elif dns_name != current_ip and current_ip != "Unknown" and not is_ip_address(dns_name):
                    friendly_name = format_friendly_name(dns_name.split(".")[0])
                    is_mac_or_empty = not current_name or bool(re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', current_name)) or is_ip_address(current_name) or current_name in ["10", "192"]
                    if is_mac_or_empty or friendly_name != current_name:
                        node["attrs"]["name"] = friendly_name
                        _LOGGER.debug("Resolved stored node %s name to %s from reverse DNS", node_id, friendly_name)
                elif ha_device and ha_device.name:
                    is_mac_or_empty = not current_name or bool(re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', current_name)) or is_ip_address(current_name) or current_name in ["10", "192"]
                    if is_mac_or_empty:
                        node["attrs"]["name"] = format_friendly_name(ha_device.name)

            if node["kind"] == "endpoint" or node.get("attrs", {}).get("is_ap"):
                ip = node["attrs"].get("ip")
                if ip and ip != "Unknown" and mac_upper not in active_macs:
                    nodes_to_ping.append((node_id, ip))
            merged_nodes[node_id] = {
                **node,
                "attrs": {**node.get("attrs", {}), "state": "down"}
            }
            
        if nodes_to_ping:
            _LOGGER.info("Pinging %d stored endpoints to verify state...", len(nodes_to_ping))
            # Run pings in parallel
            results = await asyncio.gather(*(self._async_ping_device(ip) for node_id, ip in nodes_to_ping))
            for (node_id, ip), success in zip(nodes_to_ping, results):
                if success:
                    merged_nodes[node_id]["attrs"]["state"] = "up"
                    _LOGGER.debug("Pinger verified %s is UP", ip)
            
        # Apply active presence from ARP and FDB walks to update state
        for node_id, node in merged_nodes.items():
            if node.get("kind") == "endpoint":
                mac = str(node.get("attrs", {}).get("mac") or "").upper()
                if mac in active_macs:
                    node["attrs"]["state"] = "up"
            
        # Overwrite with newly discovered nodes (mark as "up") with discovery deduplication
        for node_id, node in nodes.items():
            mac = str(node.get("attrs", {}).get("mac") or "").upper()
            
            existing_nid = None
            if mac:
                if node_id in merged_nodes:
                    existing_nid = node_id
                else:
                    for nid, m_node in merged_nodes.items():
                        if str(m_node.get("attrs", {}).get("mac") or "").upper() == mac:
                            existing_nid = nid
                            break
            
            if existing_nid:
                existing_node = merged_nodes[existing_nid]
                new_ip = node.get("attrs", {}).get("ip", "Unknown")
                new_name = node.get("attrs", {}).get("name", "")
                
                # Apply standardized deduplication rules
                self._apply_node_deduplication(existing_node, new_ip, new_name, mac, context="Discovery")
                existing_name = existing_node["attrs"].get("name", "")

                ha_device = get_device_by_mac(dev_reg, mac)
                if ha_device and ha_device.name_by_user:
                    user_name = format_friendly_name(ha_device.name_by_user)
                    if existing_name != user_name:
                        _LOGGER.debug("Deduplication Discovery [User Override]: updating name of MAC %s from '%s' to '%s'", mac, existing_name, user_name)
                        existing_node["attrs"]["name"] = user_name
                        existing_name = user_name
                elif new_name and new_name != existing_name:
                    is_current_generic = not existing_name or bool(re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', existing_name)) or is_ip_address(existing_name) or existing_name in ["10", "192"]
                    if is_current_generic or (not (ha_device and ha_device.name_by_user)):
                        _LOGGER.debug("Deduplication Discovery [Name update]: updating name of MAC %s from '%s' to '%s'", mac, existing_name, new_name)
                        existing_node["attrs"]["name"] = format_friendly_name(new_name)
                        existing_name = existing_node["attrs"]["name"]
                
                existing_node["attrs"]["state"] = "up"
                # Merge other attributes
                for k, v in node.get("attrs", {}).items():
                    if k not in ["name", "ip", "state"]:
                        existing_node["attrs"][k] = v
                if node.get("kind") == "device" and existing_node.get("kind") != "device":
                    existing_node["kind"] = "device"
                if existing_nid != node_id:
                    for edge in edges:
                        if edge.get("src") == node_id:
                            edge["src"] = existing_nid
                        if edge.get("dst") == node_id:
                            edge["dst"] = existing_nid
            else:
                merged_nodes[node_id] = {
                    **node,
                    "attrs": {**node.get("attrs", {}), "state": "up"}
                }

        # Deduplicate edges after discovery node remapping, preferring live edges over historical
        remapped_edges_by_sig: dict[tuple[str, str, str], dict] = {}
        for edge in edges:
            if "src" in edge and "dst" in edge:
                sig = (edge["src"], edge["dst"], edge.get("kind", ""))
                prev = remapped_edges_by_sig.get(sig)
                if prev is None or (
                    prev.get("attrs", {}).get("is_historical")
                    and not edge.get("attrs", {}).get("is_historical")
                ):
                    remapped_edges_by_sig[sig] = edge
        edges = list(remapped_edges_by_sig.values())
            
        # Delete switch interface MACs from merged_nodes and edges (endpoints only — never infrastructure devices)
        for nid in list(merged_nodes.keys()):
            node = merged_nodes[nid]
            if node.get("kind") != "endpoint":
                continue
            mac = str(node.get("attrs", {}).get("mac") or "")
            if mac and mac.upper() in known_macs:
                _LOGGER.debug("Cleaning up switch interface node %s", nid)
                del merged_nodes[nid]
        edges = [edge for edge in edges if edge["src"] in merged_nodes and edge["dst"] in merged_nodes]

        # Forcefully tag switches (and snmp_switch_manager-backed gateways) to ensure pop-up works even for stored nodes
        for node_id, node in merged_nodes.items():
            if node.get("kind") == "device":
                attrs = node.setdefault("attrs", {})
                name = str(attrs.get("name") or "")
                is_ap_by_name = is_access_point_name(name) or attrs.get("is_ap")
                is_ssm_node = attrs.get("integration") == "snmp_switch_manager"
                if name and not is_ap_by_name and (not attrs.get("is_gateway") or is_ssm_node):
                    attrs["integration"] = "snmp_switch_manager"
                    attrs["device_slug"] = derive_switch_device_slug(
                        ent_reg, attrs.get("device_id"), name
                    )
            
        # 4. Ping unconnected devices that have IPs to wake them up
        unconnected_ips = []
        for node_id, node in merged_nodes.items():
            if node["kind"] == "endpoint":
                # Check if this node has edges
                has_edge = False
                for edge in edges:
                    if edge["src"] == node_id or edge["dst"] == node_id:
                        has_edge = True
                        break
                if not has_edge:
                    ip = node["attrs"].get("ip")
                    if ip and ip != "Unknown":
                        unconnected_ips.append(ip)
                        
        if unconnected_ips:
            _LOGGER.info("Pinging %d unconnected devices to wake them up...", len(unconnected_ips))
            for ip in unconnected_ips:
                self.hass.async_create_background_task(
                    self._async_ping_device(ip),
                    f"ping_{ip}"
                )
                

            
        # 5. Generic Wireless Client Association: Map WiFi clients using live HA states across any router/AP integration
        wireless_overrides = 0
        try:
            # Build set of all known infrastructure MACs (switches, APs, gateways) to never duplicate as endpoints
            infra_macs = set()
            for nid, node in merged_nodes.items():
                if node.get("kind") == "device" or node.get("attrs", {}).get("is_ap") or node.get("attrs", {}).get("is_gateway"):
                    m = node.get("attrs", {}).get("mac")
                    if m:
                        infra_macs.add(normalize_mac(m))
            for m in known_macs:
                infra_macs.add(normalize_mac(m))

            def _associate_wireless_client(
                client_mac_val: str,
                ap_mac_val: str | None,
                ap_name_val: str | None,
                client_ip_val: str | None = None,
                client_name_val: str | None = None,
            ) -> bool:
                nonlocal edges
                clean_c_mac = normalize_mac(client_mac_val)
                if not clean_c_mac or clean_c_mac in infra_macs:
                    return False

                # Find the AP device in HA
                ap_device = None
                if ap_mac_val:
                    ap_device = get_device_by_mac(dev_reg, str(ap_mac_val))
                    if not ap_device:
                        clean_ap_mac = normalize_mac(ap_mac_val).lower()
                        if len(clean_ap_mac) >= 10:
                            ap_prefix = clean_ap_mac[:10]
                            for dev in dev_reg.devices:
                                for conn in dev.connections:
                                    if len(conn) > 1 and conn[0] == dr.CONNECTION_NETWORK_MAC and conn[1]:
                                        c_mac = normalize_mac(conn[1]).lower()
                                        if c_mac.startswith(ap_prefix):
                                            ap_device = dev
                                            break
                                if ap_device:
                                    break
                if not ap_device and ap_name_val:
                    norm_ap_name = normalize_name(ap_name_val)
                    for dev in dev_reg.devices:
                        if dev.name and normalize_name(dev.name) == norm_ap_name:
                            ap_device = dev
                            break

                ap_node_id = None
                if ap_device:
                    for nid, node in merged_nodes.items():
                        if node.get("attrs", {}).get("device_id") == ap_device.id:
                            ap_node_id = nid
                            node["kind"] = "device"
                            node.setdefault("attrs", {})["state"] = "up"
                            node["attrs"]["is_ap"] = True
                            break

                if not ap_node_id and ap_mac_val:
                    clean_ap_mac = normalize_mac(ap_mac_val)
                    for nid, node in merged_nodes.items():
                        n_mac = normalize_mac(node.get("attrs", {}).get("mac"))
                        if n_mac and n_mac == clean_ap_mac:
                            ap_node_id = nid
                            node["kind"] = "device"
                            node.setdefault("attrs", {})["state"] = "up"
                            node["attrs"]["is_ap"] = True
                            break

                if not ap_node_id and ap_name_val:
                    norm_ap_name = normalize_name(ap_name_val)
                    for nid, node in merged_nodes.items():
                        n_name = normalize_name(node.get("attrs", {}).get("name", ""))
                        if n_name == norm_ap_name or (n_name and norm_ap_name and n_name.replace("ap", "") == norm_ap_name.replace("ap", "")):
                            ap_node_id = nid
                            node["kind"] = "device"
                            node.setdefault("attrs", {})["state"] = "up"
                            node["attrs"]["is_ap"] = True
                            break

                if not ap_node_id:
                    clean_ap_mac = normalize_mac(ap_mac_val) if ap_mac_val else ""
                    ap_node_id = f"device:ap:{clean_ap_mac}" if clean_ap_mac else f"device:{normalize_name(ap_device.name if ap_device else (ap_name_val or 'AP'))}"
                    merged_nodes[ap_node_id] = {
                        "kind": "device",
                        "attrs": {
                            "name": str((ap_device.name if ap_device else ap_name_val) or "Wireless Access Point"),
                            "is_ap": True,
                            "device_id": ap_device.id if ap_device else None,
                            "mac": str(ap_mac_val).upper() if ap_mac_val else "",
                            "ip": "Unknown",
                            "state": "up"
                        }
                    }

                client_node_id = None
                for nid, node in merged_nodes.items():
                    n_mac = normalize_mac(node.get("attrs", {}).get("mac"))
                    if n_mac and n_mac == clean_c_mac:
                        client_node_id = nid
                        break

                formatted_mac = parse_mac(client_mac_val) or str(client_mac_val).upper()
                if not client_node_id:
                    client_node_id = f"endpoint:{formatted_mac}"
                    merged_nodes[client_node_id] = {
                        "kind": "endpoint",
                        "attrs": {
                            "name": format_friendly_name(client_name_val or formatted_mac),
                            "mac": formatted_mac,
                            "ip": client_ip_val or "Unknown",
                            "state": "up"
                        }
                    }
                else:
                    c_attrs = merged_nodes[client_node_id].setdefault("attrs", {})
                    c_attrs["state"] = "up"
                    if client_ip_val and (not c_attrs.get("ip") or c_attrs.get("ip") == "Unknown"):
                        c_attrs["ip"] = client_ip_val
                    if (
                        client_name_val
                        and not is_generic_placeholder_name(client_name_val)
                        and is_generic_placeholder_name(c_attrs.get("name"))
                    ):
                        c_attrs["name"] = format_friendly_name(client_name_val)

                active_macs.add(clean_c_mac)
                active_macs.add(formatted_mac)

                if ap_node_id and client_node_id in merged_nodes:
                    # Authoritative live wireless connection: remove existing edges for this client
                    edges = [edge for edge in edges if edge.get("src") != client_node_id]
                    edges.append({
                        "kind": "fdb",
                        "src": client_node_id,
                        "dst": ap_node_id,
                        "attrs": {"type": "wifi"}
                    })
                    return True
                return False

            for state in self.hass.states.async_all():
                if state.entity_id.startswith("device_tracker."):
                    if state.state not in ["home", "up"]:
                        continue

                    is_wired = (
                        state.attributes.get("is_wired") is True
                        or state.attributes.get("connection_type") == "wired"
                        or state.attributes.get("network_type") == "wired"
                    )
                    if is_wired:
                        continue

                    # Look for AP MAC, BSSID, or AP name across any integration
                    ap_mac = (
                        state.attributes.get("ap_mac")
                        or state.attributes.get("bssid")
                        or state.attributes.get("ap_bssid")
                        or state.attributes.get("ap_mac_address")
                        or state.attributes.get("node_mac")
                    )
                    ap_name = (
                        state.attributes.get("access_point")
                        or state.attributes.get("ap_name")
                        or state.attributes.get("connected_to")
                        or state.attributes.get("mesh_node")
                    )

                    # Only process entities that explicitly report an AP association
                    if not ap_mac and not ap_name:
                        continue

                    client_mac = state.attributes.get("mac")
                    if not client_mac:
                        continue

                    if _associate_wireless_client(
                        client_mac,
                        ap_mac,
                        ap_name,
                        client_ip_val=state.attributes.get("ip"),
                        client_name_val=state.attributes.get("host_name") or state.attributes.get("friendly_name"),
                    ):
                        wireless_overrides += 1
                        _LOGGER.debug("Mapped wireless client %s to AP via integration attribute", client_mac)

            # 5.1 Live UniFi Controller Client Association (covers active Wi-Fi clients whose device_tracker is disabled_by integration)
            unifi_entries = self.hass.config_entries.async_entries("unifi") if hasattr(self.hass, "config_entries") else []
            now_ts = time.time()
            unifi_mapped = 0
            for u_entry in unifi_entries:
                hub = getattr(u_entry, "runtime_data", None)
                api = getattr(hub, "api", None)
                u_clients = getattr(api, "clients", None)
                if not u_clients or not hasattr(u_clients, "values"):
                    continue
                det_time = 300
                try:
                    det_time = int((getattr(u_entry, "options", None) or {}).get("detection_time", 300))
                except (TypeError, ValueError):
                    det_time = 300
                fresh_window = max(600, det_time * 2)
                for u_client in list(u_clients.values()):
                    if getattr(u_client, "blocked", False) or getattr(u_client, "is_wired", False):
                        continue
                    c_mac = getattr(u_client, "mac", None)
                    raw_c = getattr(u_client, "raw", None) or {}
                    ap_mac = getattr(u_client, "access_point_mac", None) or (raw_c.get("ap_mac") if isinstance(raw_c, dict) else None)
                    if not c_mac or not ap_mac:
                        continue
                    last_seen = getattr(u_client, "last_seen", None)
                    if isinstance(last_seen, (int, float)) and last_seen > 0 and (now_ts - float(last_seen)) > fresh_window:
                        continue
                    if _associate_wireless_client(
                        str(c_mac),
                        str(ap_mac),
                        None,
                        client_ip_val=getattr(u_client, "ip", None),
                        client_name_val=getattr(u_client, "name", None) or getattr(u_client, "hostname", None),
                    ):
                        unifi_mapped += 1
            if unifi_mapped > 0:
                _LOGGER.info("Mapped %d active wireless clients from UniFi controller runtime", unifi_mapped)

            # 5.1b Live UniFi AP Mesh Uplink Association (links wireless mesh APs like AP Garage -> AP Gym)
            for u_entry in unifi_entries:
                hub = getattr(u_entry, "runtime_data", None)
                api = getattr(hub, "api", None)
                u_devices = getattr(api, "devices", None)
                if not u_devices or not hasattr(u_devices, "values"):
                    continue
                for u_dev in list(u_devices.values()):
                    raw_d = getattr(u_dev, "raw", None) or {}
                    if not isinstance(raw_d, dict):
                        continue
                    ap_mac_raw = getattr(u_dev, "mac", None) or raw_d.get("mac")
                    if not ap_mac_raw:
                        continue
                    clean_ap = normalize_mac(ap_mac_raw)
                    if not clean_ap:
                        continue
                    uplink = raw_d.get("uplink") or {}
                    if not isinstance(uplink, dict) or uplink.get("type") != "wireless":
                        continue
                    parent_mac_raw = uplink.get("uplink_mac") or uplink.get("ap_mac")
                    clean_parent = normalize_mac(parent_mac_raw) if parent_mac_raw else ""
                    if not clean_parent or clean_parent == clean_ap:
                        continue

                    child_nid = None
                    parent_nid = None
                    for nid, node in merged_nodes.items():
                        nm = normalize_mac(node.get("attrs", {}).get("mac"))
                        if nm == clean_ap:
                            child_nid = nid
                        elif nm == clean_parent:
                            parent_nid = nid
                    if child_nid and parent_nid and child_nid != parent_nid:
                        merged_nodes[child_nid]["kind"] = "device"
                        merged_nodes[child_nid].setdefault("attrs", {})["is_ap"] = True
                        merged_nodes[parent_nid]["kind"] = "device"
                        merged_nodes[parent_nid].setdefault("attrs", {})["is_ap"] = True
                        edges = [edge for edge in edges if edge.get("src") != child_nid]
                        edges.append(
                            {
                                "kind": "fdb",
                                "src": child_nid,
                                "dst": parent_nid,
                                "attrs": {
                                    "type": "mesh",
                                    "bridge_port": "Mesh Uplink",
                                },
                            }
                        )

            if wireless_overrides > 0:
                _LOGGER.info("Successfully mapped %d wireless clients to APs using live state data", wireless_overrides)
        except Exception as e:
            _LOGGER.error("Error during generic wireless mapping: %s", e)

        # 5.2 Aruba Instant (AI-AP-MIB) Wireless Client Mapping
        try:
            aruba_aps: dict[str, dict] = {}
            aruba_clients: dict[str, dict] = {}
            for s_data in switch_data.values():
                if not s_data.get("aruba_ai_client_ap_ips") and not s_data.get("aruba_ai_client_macs"):
                    continue
                aps_chunk, clients_chunk = parse_aruba_instant_tables(
                    s_data.get("aruba_ai_ap_macs"),
                    s_data.get("aruba_ai_ap_names"),
                    s_data.get("aruba_ai_ap_ips"),
                    s_data.get("aruba_ai_client_macs"),
                    s_data.get("aruba_ai_client_ips"),
                    s_data.get("aruba_ai_client_ap_ips"),
                    s_data.get("aruba_ai_client_names"),
                )
                aruba_aps.update(aps_chunk)
                aruba_clients.update(clients_chunk)

            if aruba_clients:
                aruba_mapped = 0
                for clean_c_mac, c_info in aruba_clients.items():
                    if clean_c_mac in known_macs:
                        continue
                    ap_ip = c_info.get("ap_ip")
                    ap_meta = aruba_aps.get(ap_ip, {})
                    ap_meta_mac = normalize_mac(ap_meta.get("mac"))
                    ap_meta_name = normalize_name(ap_meta.get("name"))

                    # Find matching AP node in merged_nodes (prefer IP match, then MAC, then name)
                    ap_node_id = None
                    for nid, node in merged_nodes.items():
                        if node.get("kind") != "device":
                            continue
                        n_attrs = node.get("attrs", {})
                        if ap_ip and n_attrs.get("ip") == ap_ip:
                            ap_node_id = nid
                            break
                    if not ap_node_id and ap_meta_mac:
                        for nid, node in merged_nodes.items():
                            if node.get("kind") != "device":
                                continue
                            if normalize_mac(node.get("attrs", {}).get("mac")) == ap_meta_mac:
                                ap_node_id = nid
                                break
                    if not ap_node_id and ap_meta_name:
                        for nid, node in merged_nodes.items():
                            if node.get("kind") != "device":
                                continue
                            if normalize_name(node.get("attrs", {}).get("name")) == ap_meta_name:
                                ap_node_id = nid
                                break

                    if not ap_node_id:
                        continue

                    merged_nodes[ap_node_id].setdefault("attrs", {})["is_ap"] = True

                    # Find or create endpoint node for this wireless client
                    client_node_id = None
                    for nid, node in merged_nodes.items():
                        if normalize_mac(node.get("attrs", {}).get("mac")) == clean_c_mac:
                            client_node_id = nid
                            break

                    formatted_mac = c_info["mac"]
                    if not client_node_id:
                        client_node_id = f"endpoint:{formatted_mac}"
                        merged_nodes[client_node_id] = {
                            "kind": "endpoint",
                            "attrs": {
                                "name": format_friendly_name(c_info.get("name") or formatted_mac),
                                "mac": formatted_mac,
                                "ip": c_info.get("ip") or "Unknown",
                                "state": "up",
                            },
                        }
                    else:
                        c_attrs = merged_nodes[client_node_id].setdefault("attrs", {})
                        c_attrs["state"] = "up"
                        if c_info.get("ip") and (not c_attrs.get("ip") or c_attrs.get("ip") == "Unknown"):
                            c_attrs["ip"] = c_info["ip"]
                        cur_name = str(c_attrs.get("name") or "")
                        if c_info.get("name") and (
                            not cur_name
                            or cur_name == "Unknown"
                            or normalize_mac(cur_name) == clean_c_mac
                        ):
                            c_attrs["name"] = format_friendly_name(c_info["name"])

                    active_macs.add(clean_c_mac)
                    active_macs.add(formatted_mac)
                    edges = [edge for edge in edges if edge.get("src") != client_node_id]
                    edges.append({
                        "kind": "fdb",
                        "src": client_node_id,
                        "dst": ap_node_id,
                        "attrs": {"type": "wifi"},
                    })
                    aruba_mapped += 1

                if aruba_mapped > 0:
                    _LOGGER.info("Mapped %d Aruba Instant wireless clients to their associated APs", aruba_mapped)
        except Exception as e:
            _LOGGER.error("Error during Aruba Instant wireless mapping: %s", e)
            
        # 5.5 AP Uplink/Mesh Overrides: Use _uplink_mac sensors from HA to map AP parent uplinks
        try:
            for nid, node in list(merged_nodes.items()):
                if node.get("attrs", {}).get("is_ap"):
                    dev_id = node.get("attrs", {}).get("device_id")
                    if not dev_id:
                        # Fallback search by name
                        name = str(node.get("attrs", {}).get("name") or "")
                        if name:
                            norm_name = normalize_name(name)
                            for dev in dev_reg.devices:
                                if dev.name and normalize_name(dev.name) == norm_name:
                                    dev_id = dev.id
                                    break
                                    
                    if dev_id:
                        dev_entities = er.async_entries_for_device(ent_reg, dev_id)
                        for ent_entry in dev_entities:
                            if ent_entry.entity_id.endswith("_uplink_mac"):
                                state_val = self.hass.states.get(ent_entry.entity_id)
                                if state_val and state_val.state and state_val.state not in ["unknown", "unavailable"]:
                                    parent_mac = normalize_mac(state_val.state)
                                    if len(parent_mac) == 12:
                                        # Find the parent AP or switch node by MAC
                                        parent_nid = None
                                        for possible_nid, possible_node in merged_nodes.items():
                                            pmac = normalize_mac(possible_node.get("attrs", {}).get("mac"))
                                            if pmac == parent_mac:
                                                parent_nid = possible_nid
                                                break
                                                
                                        if parent_nid and parent_nid != nid:
                                            # Remove existing uplink edges where this AP is the source
                                            edges = [edge for edge in edges if edge["src"] != nid]
                                            
                                            # Add the new parent edge
                                            is_parent_ap = merged_nodes[parent_nid].get("attrs", {}).get("is_ap", False)
                                            edges.append({
                                                "kind": "fdb" if is_parent_ap else "lldp",
                                                "src": nid if is_parent_ap else parent_nid,
                                                "dst": parent_nid if is_parent_ap else nid,
                                                "attrs": {
                                                    "type": "mesh" if is_parent_ap else "ethernet",
                                                    "bridge_port": "Mesh Uplink" if is_parent_ap else "Uplink"
                                                }
                                            })
                                            _LOGGER.info("Overrode AP %s uplink parent to %s via uplink_mac sensor", nid, parent_nid)
                                            break
        except Exception as mesh_err:
            _LOGGER.error("Error during AP mesh override: %s", mesh_err)

        # 5.6 Promote ALL AP nodes to kind="device" and rename to "device:ap:..." BEFORE purging duplicate endpoints
        for nid, node in list(merged_nodes.items()):
            if node.get("attrs", {}).get("is_ap"):
                node["kind"] = "device"
                ap_mac_val = node["attrs"].get("mac")
                if ap_mac_val:
                    clean_ap_mac = normalize_mac(ap_mac_val)
                    new_nid = f"device:ap:{clean_ap_mac}"
                    if nid != new_nid:
                        _LOGGER.debug("Renaming AP node %s to %s to satisfy card layout", nid, new_nid)
                        if new_nid in merged_nodes:
                            # Merge any missing attributes into existing canonical AP node
                            for k, v in node.get("attrs", {}).items():
                                if v and not merged_nodes[new_nid].get("attrs", {}).get(k):
                                    merged_nodes[new_nid].setdefault("attrs", {})[k] = v
                            merged_nodes[new_nid]["kind"] = "device"
                            merged_nodes[new_nid].setdefault("attrs", {})["is_ap"] = True
                        else:
                            merged_nodes[new_nid] = node
                        del merged_nodes[nid]

                        # Remap edges for the renamed node
                        for edge in edges:
                            if edge["src"] == nid:
                                edge["src"] = new_nid
                            if edge["dst"] == nid:
                                edge["dst"] = new_nid

        # 5.7 Infrastructure Endpoint Purge: Ensure no AP or Switch MAC ever exists as a duplicate endpoint
        infra_macs_all = set()
        ap_mac_to_nid = {}
        for nid, node in merged_nodes.items():
            if node.get("kind") == "device" or node.get("attrs", {}).get("is_gateway"):
                m = node.get("attrs", {}).get("mac")
                if m:
                    nm = normalize_mac(m)
                    infra_macs_all.add(nm)
                    if node.get("attrs", {}).get("is_ap"):
                        ap_mac_to_nid[nm] = nid
        for nid in list(merged_nodes.keys()):
            node = merged_nodes[nid]
            if node.get("kind") == "endpoint" and not node.get("attrs", {}).get("is_ap"):
                m = normalize_mac(node.get("attrs", {}).get("mac"))
                name = normalize_name(node.get("attrs", {}).get("name", ""))
                is_infra = (m and m in infra_macs_all) or (name and (name.startswith("ap") or name.startswith("switch") or "gateway" in name))
                if is_infra:
                    if m and m in ap_mac_to_nid:
                        canonical_ap_nid = ap_mac_to_nid[m]
                        has_uplink = any(
                            (e.get("kind") == "lldp" and e.get("dst") == canonical_ap_nid)
                            or (e.get("kind") == "fdb" and e.get("src") == canonical_ap_nid)
                            for e in edges
                        )
                        if not has_uplink:
                            for e in edges:
                                if (
                                    e.get("kind") == "fdb"
                                    and e.get("src") == nid
                                    and e.get("dst") != canonical_ap_nid
                                    and not e.get("attrs", {}).get("is_historical")
                                    and e.get("attrs", {}).get("type") != "wifi"
                                ):
                                    e["src"] = canonical_ap_nid
                    _LOGGER.info("Purging duplicate endpoint node %s (%s) representing infrastructure device", nid, node.get("attrs", {}).get("name"))
                    del merged_nodes[nid]
                    edges = [e for e in edges if e.get("src") != nid and e.get("dst") != nid]

        # 6. Strict Deduplication for Parent Devices (Switches, APs, Gateways)
        # Multi-NIC Endpoints retain separate nodes, but parent infrastructure nodes are consolidated into 1 single node.
        parent_groups = {}
        for nid, node in list(merged_nodes.items()):
            attrs = node.get("attrs", {})
            is_parent = (
                node.get("kind") == "device" or
                attrs.get("is_ap") or
                attrs.get("is_gateway") or
                attrs.get("integration") == "snmp_switch_manager"
            )
            if is_parent:
                dev_id = attrs.get("device_id")
                mac_clean = normalize_mac(attrs.get("mac")) if attrs.get("mac") else ""
                name_clean = normalize_name(attrs.get("name", "")) if attrs.get("name") else ""
                
                # Deduplication key for parent infrastructure
                group_key = dev_id or (f"mac:{mac_clean}" if mac_clean else (f"name:{name_clean}" if name_clean else None))
                if group_key:
                    parent_groups.setdefault(group_key, []).append(nid)

        for group_key, nids in parent_groups.items():
            if len(nids) > 1:
                # Prefer device:ap:... for APs, device:... for switches/gateways
                best_nid = None
                for nid in nids:
                    if nid.startswith("device:ap:"):
                        best_nid = nid
                        break
                if not best_nid:
                    for nid in nids:
                        if nid.startswith("device:"):
                            best_nid = nid
                            break
                if not best_nid:
                    best_nid = nids[0]

                best_node = merged_nodes[best_nid]
                for nid in nids:
                    if nid != best_nid and nid in merged_nodes:
                        _LOGGER.info("Consolidating duplicate parent device node %s into canonical node %s", nid, best_nid)
                        duplicate_node = merged_nodes.pop(nid)
                        # Merge attributes into canonical best_node
                        for k, v in duplicate_node.get("attrs", {}).items():
                            if v and not best_node.get("attrs", {}).get(k):
                                best_node["attrs"][k] = v
                        # Remap all connected edges
                        for edge in edges:
                            if edge["src"] == nid:
                                edge["src"] = best_nid
                            if edge["dst"] == nid:
                                edge["dst"] = best_nid

        # Ensure all configured switches have their correct IP address set
        for name, client, entry in clients:
            switch_id = f"device:{name}"
            if switch_id in merged_nodes:
                attrs = merged_nodes[switch_id].setdefault("attrs", {})
                current_ip = attrs.get("ip")
                configured_ip = getattr(client, "host", None) or (entry.data or {}).get("host")
                if configured_ip and (not current_ip or current_ip == "Unknown"):
                    attrs["ip"] = configured_ip
                                
        # 7.5 HA Device Correlation and State Resolution (Option A & Asleep State)
        entry = self.hass.config_entries.async_get_entry(self.entry_id)
        options = entry.options if entry else {}

        for node_id, node in merged_nodes.items():
            attrs = node.setdefault("attrs", {})
            mac = str(attrs.get("mac") or "").upper()
            name = attrs.get("name")
            ip = str(attrs.get("ip") or "Unknown")
            
            matching_device = None
            mac_key = normalize_mac(mac) if mac else ""
            
            try:
                # Check manual device mappings override first
                is_explicitly_unlinked = False
                if mac_key and mac_key in self.manual_device_mappings:
                    manual_device_id = self.manual_device_mappings[mac_key]
                    if manual_device_id == "unlinked" or not manual_device_id:
                        is_explicitly_unlinked = True
                    else:
                        manual_dev = dev_reg.async_get(manual_device_id)
                        matching_device = get_primary_device(dev_reg, ent_reg, manual_dev)
                
                if not matching_device and not is_explicitly_unlinked:
                    matching_device = find_correlated_device(self.hass, mac, ip, name)
                                    
                # Disassociate stale connection on incompatible devices to prevent automatic HA registry merge
                if mac and name:
                    old_device = get_device_by_mac(dev_reg, mac)
                    
                    if old_device and old_device.name and (not matching_device or matching_device.id != old_device.id):
                        n1 = normalize_name(name)
                        n2 = normalize_name(old_device.name)
                        # Only enforce name check for personal roaming devices (laptops, phones, tablets, etc.)
                        roaming_keywords = ["laptop", "phone", "ipad", "iphone", "macbook", "workstation", "pc", "desktop", "tablet", "computer"]
                        is_roaming = any(k in n1 or k in n2 for k in roaming_keywords)
                        if is_roaming and self.entry_id in get_device_config_entry_ids(old_device):
                            if len(n1) > 2 and len(n2) > 2 and n1 not in n2 and n2 not in n1:
                                _LOGGER.info(
                                    "Disassociating stale connection for MAC %s from incompatible device %s (%s)",
                                    mac, old_device.name, old_device.id
                                )
                                dev_entries = get_device_config_entry_ids(old_device)
                                remaining_entities = [
                                    e for e in er.async_entries_for_device(ent_reg, old_device.id, include_disabled_entities=True)
                                    if e.platform != DOMAIN
                                ]
                                is_solely_owned = (
                                    dev_entries == [self.entry_id]
                                    and all(ident[0] == DOMAIN for ident in old_device.identifiers)
                                    and not remaining_entities
                                )
                                if is_solely_owned:
                                    _LOGGER.info(
                                        "Removing solely-owned stale device %s (%s) for MAC %s",
                                        old_device.name, old_device.id, mac
                                    )
                                    dev_reg.async_remove_device(old_device.id)
                                else:
                                    _LOGGER.debug(
                                        "Leaving device %s (%s) for MAC %s untouched (owned by another integration or has other entities)",
                                        old_device.name, old_device.id, mac
                                    )
                            
                if not matching_device and not is_explicitly_unlinked and name:
                    # Match by normalized name (never cross-bind to an HA device with a different MAC)
                    target_name = normalize_name(name)
                    for dev in dev_reg.devices:
                        if dev.name and normalize_name(dev.name) == target_name:
                            if not has_conflicting_mac(dev, mac_key):
                                matching_device = get_primary_device(dev_reg, ent_reg, dev)
                                break

                if matching_device:
                    if matching_device.name_by_user:
                        attrs["name"] = format_friendly_name(matching_device.name_by_user)
                    elif matching_device.name and (
                        not is_generic_placeholder_name(matching_device.name)
                        or is_generic_placeholder_name(attrs.get("name"))
                    ):
                        attrs["name"] = format_friendly_name(matching_device.name)
                    attrs["device_id"] = matching_device.id

                    # Record primary non-network hardware integration domain & model/manufacturer for accurate multi-NIC grouping
                    tracker_only_domains = {"snmp_network_manager", "snmp_switch_manager", "unifi", "hacs"}
                    comp_devs = get_composite_devices(dev_reg, matching_device)
                    hw_domain = None
                    hw_mfg = matching_device.manufacturer or None
                    hw_model = matching_device.model or None
                    for c_dev in comp_devs:
                        if not hw_mfg and getattr(c_dev, "manufacturer", None):
                            hw_mfg = c_dev.manufacturer
                        if not hw_model and getattr(c_dev, "model", None):
                            hw_model = c_dev.model
                        if not hw_domain:
                            for ident in getattr(c_dev, "identifiers", ()) or ():
                                if len(ident) >= 1 and str(ident[0]) not in tracker_only_domains:
                                    hw_domain = str(ident[0])
                                    break
                    # Sync the primary IP of the device from its HA entity states
                    dev_entities = get_all_device_entities(ent_reg, dev_reg, matching_device, include_disabled=True)
                    if not hw_domain:
                        for ent in dev_entities:
                            plat = getattr(ent, "platform", None)
                            if plat and str(plat) not in tracker_only_domains:
                                hw_domain = str(plat)
                                break
                    attrs["device_domain"] = hw_domain
                    if hw_mfg:
                        attrs["manufacturer"] = str(hw_mfg)
                    if hw_model:
                        attrs["model"] = str(hw_model)
                    # Only fill missing IP from entities belonging directly to matching_device
                    # (never pull from composite sibling NICs or clobber a known per-MAC ARP/UniFi IP)
                    existing_ip = attrs.get("ip")
                    if not existing_ip or str(existing_ip) == "Unknown":
                        own_entities = [
                            ent for ent in dev_entities
                            if getattr(ent, "device_id", None) == matching_device.id
                        ]
                        primary_ip = extract_ip_from_entities(self.hass, own_entities, target_mac=mac_key)
                        if primary_ip:
                            attrs["ip"] = primary_ip
                    dev_entities = get_all_device_entities(ent_reg, dev_reg, matching_device, include_disabled=False)
                    # On multi-NIC devices, do not let HA entity state (e.g. a TV online over Wi-Fi)
                    # promote an unplugged/historical NIC to "up" when another NIC on the same device is live.
                    has_live_edge = any(
                        e.get("src") == node_id and not e.get("attrs", {}).get("is_historical")
                        for e in edges
                    )
                    other_live_nic = False
                    if node.get("kind") == "endpoint" and not has_live_edge:
                        matching_macs = {
                            normalize_mac(c_val)
                            for c_type, c_val in (getattr(matching_device, "connections", None) or ())
                            if c_type == "mac"
                        }
                        for other_id, other_node in merged_nodes.items():
                            if other_id == node_id or other_node.get("kind") != "endpoint":
                                continue
                            other_attrs = other_node.get("attrs") or {}
                            other_mac = normalize_mac(other_attrs.get("mac") or "")
                            same_dev = (
                                other_attrs.get("device_id") == matching_device.id
                                or (other_mac and other_mac in matching_macs)
                            )
                            if same_dev and any(
                                e.get("src") == other_id and not e.get("attrs", {}).get("is_historical")
                                for e in edges
                            ):
                                other_live_nic = True
                                break
                    if other_live_nic:
                        attrs["state"] = "down"
                    else:
                        attrs["state"] = resolve_device_state(self.hass, matching_device, dev_entities, attrs.get("state", "down"))
                elif node.get("kind") == "endpoint" and mac_key and attrs.get("device_id"):
                    # Self-heal previously cross-bound multi-NIC endpoints whose persisted device_id belongs to another MAC
                    prev_dev = dev_reg.async_get(attrs["device_id"])
                    if prev_dev and has_conflicting_mac(prev_dev, mac_key):
                        attrs.pop("device_id", None)
                        attrs.pop("entity_id", None)
                        attrs.pop("domain", None)
            except Exception as corr_err:
                _LOGGER.error("Error correlating node %s (%s): %s", node_id, mac, corr_err)
            
            # Update last_seen tracking
            state_val = attrs.get("state", "down")
            if state_val in ["up", "asleep", "away"]:
                attrs["last_seen"] = time.time()
            else:
                if "last_seen" not in attrs:
                    attrs["last_seen"] = time.time()

        # 7.6 Apply Config Flow Exclusions
        exclude_macs = {normalize_mac(m) for m in str(options.get("exclude_macs", "")).split(",") if m.strip()}
        
        exclude_ips = []
        exclude_subnets = []
        for val in str(options.get("exclude_ips", "")).split(","):
            val = val.strip()
            if not val:
                continue
            if "/" in val:
                try:
                    exclude_subnets.append(ipaddress.ip_network(val, strict=False))
                except ValueError:
                    _LOGGER.warning("Invalid excluded IP subnet: %s", val)
            else:
                try:
                    exclude_ips.append(ipaddress.ip_address(val))
                except ValueError:
                    _LOGGER.warning("Invalid excluded IP address: %s", val)
                    
        exclude_names = [n.strip().lower() for n in str(options.get("exclude_names", "")).split(",") if n.strip()]
        
        def is_excluded(mac_val, ip_val, name_val) -> bool:
            if mac_val:
                norm_mac = normalize_mac(mac_val)
                if norm_mac in exclude_macs:
                    return True
            if ip_val and str(ip_val) != "Unknown":
                try:
                    addr = ipaddress.ip_address(str(ip_val))
                    if addr in exclude_ips:
                        return True
                    for net in exclude_subnets:
                        if addr in net:
                            return True
                except ValueError:
                    pass
            if name_val:
                n_lower = str(name_val).lower()
                for pattern in exclude_names:
                    if pattern in n_lower:
                        return True
            return False

        excluded_nids = set()
        for nid, node in list(merged_nodes.items()):
            attrs = node.get("attrs", {})
            mac_val = attrs.get("mac")
            ip_val = attrs.get("ip")
            name_val = attrs.get("name")
            
            if is_excluded(mac_val, ip_val, name_val):
                _LOGGER.info("Excluding node %s (MAC: %s, IP: %s, Name: %s) based on configuration rules", nid, mac_val, ip_val, name_val)
                excluded_nids.add(nid)
                if nid in merged_nodes:
                    del merged_nodes[nid]
                    
        if excluded_nids:
            edges = [edge for edge in edges if edge["src"] not in excluded_nids and edge["dst"] not in excluded_nids]

        # 7.7 Clean up stale down devices
        stale_days = options.get("stale_days", 30)
        if stale_days > 0:
            stale_threshold_seconds = stale_days * 86400
            current_time = time.time()
            stale_nids = set()
            for nid, node in list(merged_nodes.items()):
                attrs = node.get("attrs", {})
                if attrs.get("state") == "down":
                    last_seen = attrs.get("last_seen", current_time)
                    if (current_time - last_seen) > stale_threshold_seconds:
                        _LOGGER.info("Removing stale node %s (offline for > %d days)", nid, stale_days)
                        stale_nids.add(nid)
                        if nid in merged_nodes:
                            del merged_nodes[nid]
            if stale_nids:
                edges = [edge for edge in edges if edge["src"] not in stale_nids and edge["dst"] not in stale_nids]

        # 8. Modular Device Registry Sync
        self.async_sync_device_registry(merged_nodes)
                    
        # Remove self-loops and duplicate edges
        edges = [e for e in edges if e.get("src") != e.get("dst")]
        
        def get_child_id(edge) -> str:
            kind = edge.get("kind")
            if kind == "lldp":
                return edge.get("dst")
            elif kind == "fdb":
                return edge.get("src")
            return None

        _LOGGER.debug("EDGES BEFORE PRUNING (count: %d):", len(edges))
        for edge in edges:
            _LOGGER.debug("  Edge before prune: %s (%s) -> %s | attrs: %s", edge.get("src"), edge.get("kind"), edge.get("dst"), edge.get("attrs"))

        # Prune duplicate uplink edges to ensure a single parent tree structure for each child node
        child_to_edges = {}
        for edge in edges:
            child_id = get_child_id(edge)
            if not child_id:
                continue
            if child_id not in child_to_edges:
                child_to_edges[child_id] = []
            child_to_edges[child_id].append(edge)
            
        pruned_edges = []
        for child_id, c_edges in child_to_edges.items():
            if len(c_edges) == 1:
                pruned_edges.append(c_edges[0])
            else:
                # Prioritize newly discovered edges over historical stored edges
                live_edges = [e for e in c_edges if not e.get("attrs", {}).get("is_historical")]
                active_pool = live_edges if live_edges else c_edges

                # Priority 1: LLDP edges
                lldp_edges = [e for e in active_pool if e.get("kind") == "lldp"]
                if lldp_edges:
                    # Prioritize parent nodes that are gateways
                    def sort_key(edge):
                        src = edge.get("src")
                        node = merged_nodes.get(src) or {}
                        is_gw = node.get("attrs", {}).get("is_gateway", False)
                        return 0 if is_gw else 1
                    lldp_edges.sort(key=sort_key)
                    pruned_edges.append(lldp_edges[0])
                    continue
                # Priority 2: Live WiFi edges from live AP mapping
                live_wifi_edges = [e for e in active_pool if e.get("kind") == "fdb" and e.get("attrs", {}).get("type") == "wifi"]
                if live_wifi_edges:
                    pruned_edges.append(live_wifi_edges[0])
                    continue
                # Priority 3: FDB edges with bridge_port info (wired)
                info_edges = [e for e in active_pool if e.get("attrs", {}).get("bridge_port") and e.get("attrs", {}).get("bridge_port") != "Unknown" and e.get("attrs", {}).get("type") != "wifi"]
                if info_edges:
                    pruned_edges.append(info_edges[0])
                    continue
                # Fallback: Just keep the first one
                pruned_edges.append(active_pool[0])
                
        other_edges = [e for e in edges if not get_child_id(e)]
        edges = pruned_edges + other_edges

        seen_edges_signatures = set()
        deduplicated_edges = []
        for edge in edges:
            if "src" in edge and "dst" in edge:
                sig = (edge["src"], edge["dst"], edge.get("kind", ""))
                if sig not in seen_edges_signatures:
                    seen_edges_signatures.add(sig)
                    deduplicated_edges.append(edge)
        edges = deduplicated_edges

        _LOGGER.debug("EDGES AFTER PRUNING (count: %d):", len(edges))
        for edge in edges:
            _LOGGER.debug("  Edge after prune: %s (%s) -> %s | attrs: %s", edge.get("src"), edge.get("kind"), edge.get("dst"), edge.get("attrs"))

        # Clean up bridge_port for wireless clients to consistently show "Link" in UI
        for edge in edges:
            dst_node = merged_nodes.get(edge.get("dst"))
            src_node = merged_nodes.get(edge.get("src"))
            if dst_node and src_node:
                if dst_node.get("attrs", {}).get("is_ap") and src_node.get("kind") == "endpoint":
                    edge.setdefault("attrs", {})["type"] = "wifi"
                    if "bridge_port" in edge["attrs"]:
                        del edge["attrs"]["bridge_port"]

        # Build snapshot
        # Ensure all endpoint nodes have friendly formatted names before snapshot creation
        for nid, node in merged_nodes.items():
            if node.get("kind") == "endpoint":
                n_attrs = node.setdefault("attrs", {})
                if n_attrs.get("name"):
                    n_attrs["name"] = format_friendly_name(n_attrs["name"])

        compute_multi_nic_overall_states(merged_nodes, edges)

        snapshot = {
            "snapshot_id": f"snap_{int(time.time())}",
            "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(time.time() + 300)),
            "ttl_seconds": 300,
            "seed_device_ids": [],
            "stats": {
                "switches_polled": len(clients),
                "endpoints_found": len([n for n in merged_nodes.values() if n["kind"] == "endpoint"])
            },
            "sources": ["snmp"],
            "graph": {
                "nodes": merged_nodes,
                "edges": edges
            }
        }
        
        # Track state changes history
        try:
            old_nodes = stored_data.get("nodes", {})
            state_history = stored_data.setdefault("state_history", {})
            
            history_days = options.get("history_days", 30)
            history_retention_sec = history_days * 86400
            now = time.time()
            
            for nid, node in merged_nodes.items():
                attrs = node.setdefault("attrs", {})
                new_state = attrs.get("state", "down")
                
                old_node = old_nodes.get(nid, {})
                old_attrs = old_node.get("attrs", {})
                old_state = old_attrs.get("state")
                
                node_history = state_history.setdefault(nid, [])
                
                # Check if state has changed
                if not node_history:
                    # Seed with last_seen if available, fallback to now
                    seed_time = attrs.get("last_seen", now)
                    node_history.append({
                        "state": new_state,
                        "timestamp": seed_time
                    })
                    _LOGGER.info("Seeding initial state history for node %s to state %s at timestamp %s", nid, new_state, seed_time)
                elif old_state and old_state != new_state:
                    node_history.append({
                        "state": new_state,
                        "timestamp": now
                    })
                    _LOGGER.info("Device state change: %s -> %s for node %s", old_state, new_state, nid)
                
                # Clean up history entries older than configured retention period
                node_history = [
                    h for h in node_history
                    if now - h.get("timestamp", 0) <= history_retention_sec
                ]
                
                # Cap entries to prevent excessive storage size
                if len(node_history) > 50:
                    node_history = node_history[-50:]
                    
                state_history[nid] = node_history
                
                # Attach recent history (last 10 events) to node attributes to send to frontend
                attrs["state_history"] = node_history
        except Exception as history_err:
            _LOGGER.error("Error updating device state history: %s", history_err)

        # Save back to store (including snapshot for API and skip lists)
        stored_data["nodes"] = merged_nodes
        stored_data["last_snapshot"] = snapshot
        stored_data["unsupported_fdb_devices"] = list(self.unsupported_fdb_devices)
        await self.store.async_save(stored_data)
        
        # Dispatch discovered device trackers to the device_tracker platform
        discovered_devices = []
        update_devices = {}
        for node_id, node in merged_nodes.items():
            if node.get("kind") == "endpoint" and node.get("attrs", {}).get("mac"):
                attrs = node["attrs"]
                mac = str(attrs["mac"]).upper()
                name = attrs.get("name")
                ip = str(attrs.get("ip") or "Unknown")
                
                # Find connected switch and port by tracing edges (src is endpoint, dst is switch)
                switch_name = "Unknown"
                port_name = "Unknown"
                for edge in edges:
                    if edge.get("src") == node_id:
                        dst_node = merged_nodes.get(edge.get("dst"))
                        if dst_node:
                            switch_name = dst_node.get("attrs", {}).get("name", "Unknown")
                        port_name = edge.get("attrs", {}).get("bridge_port", "Unknown")
                        break
                
                # format_friendly_name defined at module level

                friendly_name = format_friendly_name(name)
                
                dev_data = {
                    "mac": mac,
                    "name": friendly_name,
                    "ip": ip,
                    "switch_name": switch_name,
                    "port_name": port_name,
                    "state": attrs.get("state", "down")
                }
                discovered_devices.append(dev_data)
                update_devices[mac] = dev_data

        if self.entry_id:
            from homeassistant.helpers.dispatcher import async_dispatcher_send
            new_device_signal = f"snmp_network_manager_new_device_{self.entry_id}"
            update_signal = f"snmp_network_manager_update_device_{self.entry_id}"
            
            # Send new devices first so they get created, then send updates to update their states
            async_dispatcher_send(self.hass, new_device_signal, discovered_devices)
            async_dispatcher_send(self.hass, update_signal, update_devices)
        
        _LOGGER.info("Successfully completed fetch_topology. Saved snapshot with %d edges.", len(edges))
        return snapshot

    async def get_last_snapshot(self):
        """Get the last constructed snapshot from store."""
        stored_data = await self.store.async_load() or {}
        snapshot = stored_data.get("last_snapshot", {
            "graph": {"nodes": {}, "edges": []}
        })
        return snapshot

    async def _async_ping_device(self, ip):
        """Ping a device to wake it up."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "ping", "-c", "1", "-W", "1", ip,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL
            )
            await proc.wait()
            return proc.returncode == 0
        except Exception:
            return False

    def async_sync_device_registry(self, merged_nodes: dict) -> None:
        """Sync HA Device and Entity Registry entries with merged_nodes topology."""
        try:
            device_registry = dr.async_get(self.hass)
            entity_registry = er.async_get(self.hass)
            
            entry = self.hass.config_entries.async_get_entry(self.entry_id)
            options = entry.options if entry else {}
            
            exclude_macs = {normalize_mac(m) for m in str(options.get("exclude_macs", "")).split(",") if m.strip()}
            
            # Build set of ALL active/known topology MACs, device IDs, and node names in merged_nodes
            topology_macs = set()
            topology_device_ids = set()
            topology_names = set()

            for node in merged_nodes.values():
                attrs = node.get("attrs", {})
                mac_attr = attrs.get("mac")
                if mac_attr:
                    topology_macs.add(normalize_mac(mac_attr))
                dev_id_attr = attrs.get("device_id")
                if dev_id_attr:
                    topology_device_ids.add(dev_id_attr)
                name_attr = attrs.get("name")
                if name_attr:
                    topology_names.add(normalize_name(name_attr))
                        
            for dev in list(device_registry.devices):
                if self.entry_id in get_device_config_entry_ids(dev):
                    dev_macs = []
                    for conn_type, conn_val in dev.connections:
                        if conn_type == dr.CONNECTION_NETWORK_MAC and conn_val is not None:
                            dev_macs.append(normalize_mac(conn_val))
                            
                    is_active = False
                    if dev.id in topology_device_ids:
                        is_active = True
                    elif dev_macs:
                        for mac in dev_macs:
                            if mac in topology_macs:
                                is_active = True
                                break
                    elif dev.name and normalize_name(dev.name) in topology_names:
                        is_active = True
                                
                    should_remove = False
                    
                    # 1. If it has any excluded MAC, remove it
                    if dev_macs and any(mac in exclude_macs for mac in dev_macs):
                        should_remove = True
                        _LOGGER.info("Registry cleanup: Device %s has excluded MAC. Removing...", dev.name)
                    # 2. If it is NOT in our topology map (e.g., purged by stale_days), remove it
                    elif not is_active:
                        should_remove = True
                        _LOGGER.info("Registry cleanup: Device %s is no longer in topology map. Removing...", dev.name)
                    # 3. If it has been renamed from a MAC-named entry
                    elif dev.name and re.match(r'^([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})$', str(dev.name)):
                        name_upper = normalize_mac(dev.name)
                        for node in merged_nodes.values():
                            n_mac = normalize_mac(node.get("attrs", {}).get("mac"))
                            if n_mac == name_upper:
                                active_name = node.get("attrs", {}).get("name", "")
                                if active_name and active_name != dev.name:
                                    should_remove = True
                                    _LOGGER.info("Registry cleanup: Device %s has been renamed to %s. Removing old MAC-named entry...", dev.name, active_name)
                                    break
                                    
                    if should_remove:
                        dev_entities = er.async_entries_for_device(entity_registry, dev.id, include_disabled_entities=True)
                        for entity in dev_entities:
                            if entity.platform == DOMAIN:
                                _LOGGER.info("Registry cleanup: Removing entity %s for device %s", entity.entity_id, dev.name)
                                entity_registry.async_remove(entity.entity_id)
                                
                        dev_entries = get_device_config_entry_ids(dev)
                        remaining_entities = [
                            e for e in er.async_entries_for_device(entity_registry, dev.id, include_disabled_entities=True)
                            if e.platform != DOMAIN
                        ]
                        is_solely_owned = (
                            dev_entries == [self.entry_id]
                            and all(ident[0] == DOMAIN for ident in dev.identifiers)
                            and not remaining_entities
                        )
                        if is_solely_owned:
                            _LOGGER.info("Registry cleanup: Device %s is solely owned by %s. Removing device...", dev.name, DOMAIN)
                            device_registry.async_remove_device(dev.id)
                        else:
                            _LOGGER.debug(
                                "Registry cleanup: Removed %s entities for device %s; preserving foreign-owned device entry",
                                DOMAIN, dev.name,
                            )
                            
            # Dispatch new device signal to ensure any newly added endpoints in merged_nodes are added as device trackers
            from homeassistant.helpers.dispatcher import async_dispatcher_send
            new_devices_to_add = []
            for nid, node in merged_nodes.items():
                if node.get("kind") == "endpoint":
                    attrs = node.get("attrs", {})
                    mac = attrs.get("mac")
                    if mac:
                        new_devices_to_add.append({
                            "mac": mac,
                            "name": attrs.get("name"),
                            "ip": attrs.get("ip", "Unknown"),
                            "switch_name": "Unknown",
                            "port_name": "Unknown"
                        })
            if new_devices_to_add:
                async_dispatcher_send(self.hass, f"snmp_network_manager_new_device_{self.entry_id}", new_devices_to_add)

        except Exception as e:
            _LOGGER.error("Failed to run device registry sync: %s", e)

    async def _async_fetch_switch_raw_data(self, name, client):
        """Fetch raw SNMP MIB tables/OIDs for a single switch with bounded concurrency."""
        sem = asyncio.Semaphore(MAX_SNMP_CONCURRENCY_PER_DEVICE)

        async def _walk(oid: str, label: str):
            async with sem:
                try:
                    res = await client._async_walk(oid)
                    return res if isinstance(res, (list, tuple)) else []
                except Exception as err:
                    _LOGGER.debug("SNMP walk %s (%s) failed on %s: %s", label, oid, name, err)
                    return None

        async def _get(oid: str, label: str):
            async with sem:
                try:
                    return await client._async_get_one(oid)
                except Exception as err:
                    _LOGGER.debug("SNMP get %s (%s) failed on %s: %s", label, oid, name, err)
                    return None

        try:
            # Phase 1: Core ARP, interface, LLDP neighbor, and Q-BRIDGE FDB tables
            (
                arp_mac,
                arp_phys,
                base_mac,
                sys_descr,
                sys_object_id,
                ip_addrs,
                if_names,
                if_highspeeds,
                if_speeds,
                lldp_names,
                lldp_rem_chassis,
                lldp_caps,
                q_fdb,
                baseports,
                if_macs,
                if_operstatus,
                if_in_errors,
                if_out_errors,
                if_in_discards,
                if_out_discards,
                ip_forwarding,
            ) = await asyncio.gather(
                _walk(OID_ARP_MAC, "arp_mac"),
                _walk("1.3.6.1.2.1.4.35.1.4", "arp_phys"),
                _get(OID_BASE_MAC, "base_mac"),
                _get("1.3.6.1.2.1.1.1.0", "sys_descr"),
                _get(OID_SYS_OBJECT_ID, "sys_object_id"),
                _walk("1.3.6.1.2.1.4.20.1.1", "ip_addrs"),
                _walk(OID_IF_NAME, "if_names"),
                _walk("1.3.6.1.2.1.31.1.1.1.15", "if_highspeeds"),
                _walk("1.3.6.1.2.1.2.2.1.5", "if_speeds"),
                _walk(OID_LLDP_REM_SYS_NAME, "lldp_names"),
                _walk(OID_LLDP_REM_CHASSIS_ID, "lldp_rem_chassis"),
                _walk(OID_LLDP_REM_SYS_CAP_ENABLED, "lldp_caps"),
                _walk(OID_Q_FDB_PORT, "q_fdb"),
                _walk("1.3.6.1.2.1.17.1.4.1.2", "baseports"),
                _walk("1.3.6.1.2.1.2.2.1.6", "if_macs"),
                _walk("1.3.6.1.2.1.2.2.1.8", "if_operstatus"),
                _walk(OID_IF_IN_ERRORS, "if_in_errors"),
                _walk(OID_IF_OUT_ERRORS, "if_out_errors"),
                _walk(OID_IF_IN_DISCARDS, "if_in_discards"),
                _walk(OID_IF_OUT_DISCARDS, "if_out_discards"),
                _get("1.3.6.1.2.1.4.1.0", "ip_forwarding"),
            )

            # Phase 2: Conditional fallbacks & LLDP local-port resolution (only fetched when needed)
            conditional_tasks: dict[str, asyncio.Future] = {}
            if not q_fdb:
                conditional_tasks["fdb"] = _walk(OID_FDB_PORT, "fdb")
            if not if_names:
                conditional_tasks["if_descrs"] = _walk(OID_IF_DESCR, "if_descrs")
            if lldp_names or lldp_rem_chassis:
                conditional_tasks["lldp_loc_port_id"] = _walk(OID_LLDP_LOC_PORT_ID, "lldp_loc_port_id")
                conditional_tasks["lldp_loc_port_desc"] = _walk(OID_LLDP_LOC_PORT_DESC, "lldp_loc_port_desc")
                if "if_descrs" not in conditional_tasks:
                    conditional_tasks["if_descrs"] = _walk(OID_IF_DESCR, "if_descrs")
            if is_aruba_instant_device(sys_descr, sys_object_id):
                conditional_tasks["aruba_ai_ap_macs"] = _walk(OID_ARUBA_AI_AP_MAC, "aruba_ai_ap_macs")
                conditional_tasks["aruba_ai_ap_names"] = _walk(OID_ARUBA_AI_AP_NAME, "aruba_ai_ap_names")
                conditional_tasks["aruba_ai_ap_ips"] = _walk(OID_ARUBA_AI_AP_IP, "aruba_ai_ap_ips")
                conditional_tasks["aruba_ai_client_macs"] = _walk(OID_ARUBA_AI_CLIENT_MAC, "aruba_ai_client_macs")
                conditional_tasks["aruba_ai_client_ips"] = _walk(OID_ARUBA_AI_CLIENT_IP, "aruba_ai_client_ips")
                conditional_tasks["aruba_ai_client_ap_ips"] = _walk(OID_ARUBA_AI_CLIENT_AP_IP, "aruba_ai_client_ap_ips")
                conditional_tasks["aruba_ai_client_names"] = _walk(OID_ARUBA_AI_CLIENT_NAME, "aruba_ai_client_names")

            conditional_results: dict[str, object] = {}
            if conditional_tasks:
                keys = list(conditional_tasks.keys())
                vals = await asyncio.gather(*(conditional_tasks[k] for k in keys))
                conditional_results = dict(zip(keys, vals))

            return {
                "arp_mac": arp_mac,
                "arp_phys": arp_phys,
                "base_mac": base_mac,
                "sys_descr": sys_descr,
                "sys_object_id": sys_object_id,
                "ip_addrs": ip_addrs,
                "if_names": if_names,
                "if_descrs": conditional_results.get("if_descrs"),
                "if_highspeeds": if_highspeeds,
                "if_speeds": if_speeds,
                "lldp_names": lldp_names,
                "lldp_rem_chassis": lldp_rem_chassis,
                "lldp_loc_port_id": conditional_results.get("lldp_loc_port_id"),
                "lldp_loc_port_desc": conditional_results.get("lldp_loc_port_desc"),
                "q_fdb": q_fdb,
                "fdb": conditional_results.get("fdb", [] if q_fdb else None),
                "baseports": baseports,
                "if_macs": if_macs,
                "if_operstatus": if_operstatus,
                "if_in_errors": if_in_errors,
                "if_out_errors": if_out_errors,
                "if_in_discards": if_in_discards,
                "if_out_discards": if_out_discards,
                "ip_forwarding": ip_forwarding,
                "aruba_ai_ap_macs": conditional_results.get("aruba_ai_ap_macs"),
                "aruba_ai_ap_names": conditional_results.get("aruba_ai_ap_names"),
                "aruba_ai_ap_ips": conditional_results.get("aruba_ai_ap_ips"),
                "aruba_ai_client_macs": conditional_results.get("aruba_ai_client_macs"),
                "aruba_ai_client_ips": conditional_results.get("aruba_ai_client_ips"),
                "aruba_ai_client_ap_ips": conditional_results.get("aruba_ai_client_ap_ips"),
                "aruba_ai_client_names": conditional_results.get("aruba_ai_client_names"),
                "lldp_caps": lldp_caps,
            }
        except Exception as e:
            _LOGGER.error("Fatal error during parallel SNMP query for %s: %s", name, e)
            return None
