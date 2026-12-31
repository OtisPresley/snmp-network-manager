"""Tests for Lovelace card registration via add_extra_js_url."""

from __future__ import annotations

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import types
from unittest.mock import AsyncMock, MagicMock

COMPONENT_DIR = (
    Path(__file__).resolve().parents[1] / "custom_components" / "snmp_network_manager"
)
PKG_NAME = "custom_components.snmp_network_manager"


def _load_frontend_module(
    loader_mock: AsyncMock, add_extra_js_url: MagicMock
) -> tuple[types.ModuleType, dict[str, types.ModuleType | None]]:
    """Load frontend.py with isolated Home Assistant stubs."""
    saved: dict[str, types.ModuleType | None] = {}

    cc = types.ModuleType("custom_components")
    cc.__path__ = [str(COMPONENT_DIR.parent)]
    pkg = types.ModuleType(PKG_NAME)
    pkg.__path__ = [str(COMPONENT_DIR)]
    const_mod = types.ModuleType(f"{PKG_NAME}.const")
    const_mod.DOMAIN = "snmp_network_manager"

    class _StaticPathConfig:
        def __init__(self, url_path: str, path: str, cache_headers: bool = True) -> None:
            self.url_path = url_path
            self.path = path
            self.cache_headers = cache_headers

    ha = types.ModuleType("homeassistant")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.HomeAssistant = object
    ha_components = types.ModuleType("homeassistant.components")
    ha_http = types.ModuleType("homeassistant.components.http")
    ha_http.StaticPathConfig = _StaticPathConfig
    ha_frontend = types.ModuleType("homeassistant.components.frontend")
    ha_frontend.add_extra_js_url = add_extra_js_url
    ha_loader = types.ModuleType("homeassistant.loader")
    ha_loader.async_get_integration = loader_mock

    overrides = {
        "custom_components": cc,
        PKG_NAME: pkg,
        f"{PKG_NAME}.const": const_mod,
        "homeassistant": ha,
        "homeassistant.core": ha_core,
        "homeassistant.components": ha_components,
        "homeassistant.components.http": ha_http,
        "homeassistant.components.frontend": ha_frontend,
        "homeassistant.loader": ha_loader,
    }
    for name, mod in overrides.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = mod

    spec = importlib.util.spec_from_file_location(
        f"{PKG_NAME}.frontend_test", COMPONENT_DIR / "frontend.py"
    )
    assert spec and spec.loader
    frontend_mod = importlib.util.module_from_spec(spec)
    frontend_mod.__package__ = PKG_NAME
    sys.modules[spec.name] = frontend_mod
    spec.loader.exec_module(frontend_mod)
    return frontend_mod, saved


def _restore_modules(saved: dict[str, types.ModuleType | None]) -> None:
    """Restore sys.modules after isolated frontend import."""
    sys.modules.pop(f"{PKG_NAME}.frontend_test", None)
    for name, mod in saved.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


def test_async_register_frontend_uses_add_extra_js_url() -> None:
    """Verify async_register_frontend registers static path and calls add_extra_js_url."""
    add_extra_js_url = MagicMock()
    loader_mock = AsyncMock(return_value=types.SimpleNamespace(version="0.1.11"))
    frontend_mod, saved = _load_frontend_module(loader_mock, add_extra_js_url)

    try:
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))
        hass.http = MagicMock()
        hass.http.async_register_static_paths = AsyncMock()
        hass.data = {}

        asyncio.run(frontend_mod.async_register_frontend(hass))

        hass.http.async_register_static_paths.assert_awaited_once()
        static_configs = hass.http.async_register_static_paths.await_args.args[0]
        assert len(static_configs) == 1
        assert (
            static_configs[0].url_path
            == "/snmp-network-manager-frontend/snmp-network-manager-card.js"
        )
        assert static_configs[0].cache_headers is False

        add_extra_js_url.assert_called_once_with(
            hass,
            "/snmp-network-manager-frontend/snmp-network-manager-card.js?v=0.1.11",
        )
    finally:
        _restore_modules(saved)


def test_async_register_frontend_falls_back_to_manifest_version() -> None:
    """Verify manifest.json fallback is used via executor when loader fails."""
    add_extra_js_url = MagicMock()
    loader_mock = AsyncMock(side_effect=RuntimeError("loader unavailable"))
    frontend_mod, saved = _load_frontend_module(loader_mock, add_extra_js_url)

    try:
        hass = MagicMock()
        hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))
        hass.http = MagicMock()
        hass.http.async_register_static_paths = AsyncMock()
        hass.data = {}

        asyncio.run(frontend_mod.async_register_frontend(hass))

        expected_version = json.loads(
            (COMPONENT_DIR / "manifest.json").read_text(encoding="utf-8")
        )["version"]
        hass.http.async_register_static_paths.assert_awaited_once()
        add_extra_js_url.assert_called_once_with(
            hass,
            f"/snmp-network-manager-frontend/snmp-network-manager-card.js?v={expected_version}",
        )
        assert any(
            call.args and call.args[0] is frontend_mod._read_manifest_version
            for call in hass.async_add_executor_job.await_args_list
        )
    finally:
        _restore_modules(saved)


def test_card_js_guards_duplicate_registration() -> None:
    """Verify card JS guards customElements.define and window.customCards.push."""
    card_path = COMPONENT_DIR / "frontend" / "snmp-network-manager-card.js"
    text = card_path.read_text(encoding="utf-8")

    assert 'customElements.get("snmp-network-manager-card")' in text
    assert 'customElements.get("snmp-network-manager-card-editor")' in text
    assert 'window.customCards.find(c => c.type === "snmp-network-manager-card")' in text
    assert "if (!existingCard)" in text
