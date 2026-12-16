"""Canonical OEM modules retain provider contracts, registrations, and shared state."""

import importlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("category, base, generic, registry", [
    ("LOG_COLLECT", "BaseLogCollectStrategy", "GenericLogCollectStrategy", "LogCollectStrategyRegistry"),
    ("UPDATE", "BaseUpdateStrategy", "GenericUpdateStrategy", "UpdateStrategyRegistry"),
])
def test_public_extensions_share_registry_state_and_base_identity(monkeypatch, category, base, generic, registry):
    from redfish_sdk import oem as public
    from redfish_sdk.managers import oem_extractors as canonical

    assert getattr(public, base) is getattr(canonical, base)
    shared_registry = getattr(canonical, registry)
    monkeypatch.setattr(shared_registry, "_strategies", dict(shared_registry._strategies))
    provider = getattr(canonical, generic)()
    shared_registry.register("example", provider)
    scoped = public.OemProviderRegistry(discover=False)
    assert scoped.get(public.OemCategory[category], "example") is provider
    scoped.register(public.OemCategory[category], "explicit-example", provider)
    assert scoped.get(public.OemCategory[category], "explicit-example") is provider


def test_vendor_monkeypatch_targets_affect_public_strategy_exports(monkeypatch):
    from redfish_sdk.managers import oem_extractors

    module = importlib.import_module("redfish_sdk.managers.oem_extractors.zte")
    monkeypatch.setattr(module, "_DEFAULT_TYPE", "ExampleBundle")
    assert oem_extractors.ZteLogCollectStrategy().build_collect_body()["Type"] == "ExampleBundle"


def test_vendor_detection_cache_is_shared_by_public_exports(monkeypatch):
    from redfish_sdk.managers import oem_extractors

    module = importlib.import_module("redfish_sdk.managers.oem_extractors.vendor_detect")
    monkeypatch.setattr(module.VendorDetector, "_cache", {})
    client = Mock()
    client.get_system.return_value = SimpleNamespace(manufacturer="ZTE")
    assert oem_extractors.VendorDetector.detect(client) == "zte"
    assert module.VendorDetector.detect(client) == "zte"
    client.get_system.assert_called_once_with()


@pytest.mark.parametrize("modules", [
    ["update", "managers", "oem_providers", "oem_extractors"],
    ["oem_extractors", "oem_providers", "managers", "update"],
])
def test_cold_import_order_keeps_builtin_registrations(modules):
    script = """
import importlib, sys
for name in sys.argv[1:]:
    importlib.import_module('redfish_sdk.managers.' + name)
from redfish_sdk.managers.oem_extractors import LogCollectStrategyRegistry, UpdateStrategyRegistry
assert type(LogCollectStrategyRegistry.get('ieit')).__name__ == 'IeitLogCollectStrategy'
assert type(UpdateStrategyRegistry.get('enginetech')).__name__ == 'EnginetechUpdateStrategy'
"""
    subprocess.run([sys.executable, "-c", script, *modules], check=True, capture_output=True, text=True)
