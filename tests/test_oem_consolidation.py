"""Consolidated OEM modules preserve extension registration and legacy imports."""

import importlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("vendor, names", [
    ("enginetech", ["EnginetechLogCollectStrategy", "EnginetechUpdateStrategy"]),
    ("h3c", ["H3cLogCollectStrategy", "H3cUpdateStrategy"]),
    ("inspur", ["InspurLogCollectStrategy", "IeitLogCollectStrategy", "InspurUpdateStrategy"]),
    ("lenovo", ["LenovoLogCollectStrategy", "LenovoUpdateStrategy"]),
    ("nettrix", ["NettrixUpdateStrategy"]),
    ("xfusion", ["XFusionLogCollectStrategy", "XFusionUpdateStrategy"]),
    ("zte", ["ZteLogCollectStrategy", "ZteUpdateStrategy"]),
    ("smoothcompute", ["SmoothcomputeLogCollectStrategy"]),
])
def test_legacy_vendor_imports_resolve_to_canonical_implementations(vendor, names):
    canonical = importlib.import_module(f"redfish_sdk.managers.oem_extractors.{vendor}")
    for name in names:
        legacy_package = "log_collect_strategies" if "LogCollect" in name else "update_strategies"
        legacy = importlib.import_module(f"redfish_sdk.managers.{legacy_package}.{vendor}")
        assert getattr(legacy, name) is getattr(canonical, name)


@pytest.mark.parametrize("category, base, generic, registry", [
    ("LOG_COLLECT", "BaseLogCollectStrategy", "GenericLogCollectStrategy", "LogCollectStrategyRegistry"),
    ("UPDATE", "BaseUpdateStrategy", "GenericUpdateStrategy", "UpdateStrategyRegistry"),
])
def test_legacy_extensions_share_registry_state_and_base_identity(monkeypatch, category, base, generic, registry):
    canonical = importlib.import_module("redfish_sdk.managers.oem_extractors")
    legacy_name = "log_collect_strategies" if category == "LOG_COLLECT" else "update_strategies"
    legacy = importlib.import_module(f"redfish_sdk.managers.{legacy_name}")
    from redfish_sdk.managers.oem_providers import OemCategory, OemProviderRegistry

    assert getattr(legacy, base) is getattr(canonical, base)
    shared_registry = getattr(canonical, registry)
    monkeypatch.setattr(shared_registry, "_strategies", dict(shared_registry._strategies))
    provider = getattr(legacy, generic)()
    getattr(legacy, registry).register("example", provider)
    assert shared_registry.get("EXAMPLE") is provider
    scoped = OemProviderRegistry(discover=False)
    scoped.register(OemCategory[category], "explicit-example", provider)
    assert scoped.get(OemCategory[category], "explicit-example") is provider


def test_legacy_monkeypatch_targets_affect_consolidated_vendor(monkeypatch):
    legacy = importlib.import_module("redfish_sdk.managers.log_collect_strategies.zte")
    canonical = importlib.import_module("redfish_sdk.managers.oem_extractors.zte")
    monkeypatch.setattr(legacy, "_DEFAULT_TYPE", "ExampleBundle")
    assert canonical.ZteLogCollectStrategy().build_collect_body()["Type"] == "ExampleBundle"


def test_vendor_detection_cache_is_shared_across_import_paths(monkeypatch):
    legacy = importlib.import_module("redfish_sdk.managers.update_strategies.vendor_detect")
    canonical = importlib.import_module("redfish_sdk.managers.oem_extractors.vendor_detect")
    monkeypatch.setattr(legacy.VendorDetector, "_cache", {})
    client = Mock()
    client.get_system.return_value = SimpleNamespace(manufacturer="ZTE")
    assert legacy.VendorDetector.detect(client) == "zte"
    assert canonical.VendorDetector.detect(client) == "zte"
    client.get_system.assert_called_once_with()


@pytest.mark.parametrize("modules", [
    ["update_strategies", "log_collect_strategies", "oem_extractors"],
    ["oem_extractors", "log_collect_strategies", "update_strategies"],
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


@pytest.mark.parametrize("package, base_name, other_base", [
    ("log_collect_strategies", "BaseLogCollectStrategy", "BaseUpdateStrategy"),
    ("update_strategies", "BaseUpdateStrategy", "BaseLogCollectStrategy"),
])
def test_legacy_package_base_and_wildcard_exports_keep_category_contract(package, base_name, other_base):
    canonical = importlib.import_module("redfish_sdk.managers.oem_extractors")
    namespace = {}
    exec(f"from redfish_sdk.managers.{package} import base", namespace)
    assert getattr(namespace["base"], base_name) is getattr(canonical, base_name)
    exec(f"from redfish_sdk.managers.{package} import *", namespace)
    assert namespace[base_name] is getattr(canonical, base_name)
    assert other_base not in namespace
    assert importlib.util.find_spec(f"redfish_sdk.managers.{package}").name == f"redfish_sdk.managers.{package}"
