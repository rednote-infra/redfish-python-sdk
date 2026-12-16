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
def test_legacy_cold_import_order_keeps_builtin_registrations(modules):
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


@pytest.mark.parametrize("category, package, name", [
    ("UPDATE", "update_strategies", "GenericUpdateStrategy"),
    ("LOG_COLLECT", "log_collect_strategies", "GenericLogCollectStrategy"),
])
def test_entry_points_load_legacy_module_paths(category, package, name):
    from importlib.metadata import EntryPoint

    from redfish_sdk.oem import OEM_ENTRY_POINT_PREFIX, OemCategory, OemProviderRegistry

    selected = OemCategory[category]
    point = EntryPoint(
        name="legacy-example",
        value=f"redfish_sdk.managers.{package}:{name}",
        group=f"{OEM_ENTRY_POINT_PREFIX}.{selected.value}",
    )
    registry = OemProviderRegistry(entry_points=lambda: [point])
    canonical = importlib.import_module("redfish_sdk.managers.oem_extractors")
    assert isinstance(registry.get(selected, point.name), getattr(canonical, name))


def test_legacy_log_base_retains_public_protocol_constants():
    legacy = importlib.import_module("redfish_sdk.managers.log_collect_strategies.base")
    from redfish_sdk.managers import _log_helpers

    assert legacy.DEFAULT_DIAGNOSTIC_DATA_TYPE == _log_helpers.DEFAULT_DIAGNOSTIC_DATA_TYPE
    assert legacy.COLLECT_ACTION == _log_helpers.COLLECT_ACTION


@pytest.mark.parametrize("category, package, base_name, method, result", [
    ("UPDATE", "update_strategies", "BaseUpdateStrategy", "execute", "external update"),
    ("LOG_COLLECT", "log_collect_strategies", "BaseLogCollectStrategy", "download_artifact", "external logs"),
])
def test_external_plugins_import_legacy_bases(tmp_path, monkeypatch, category, package, base_name, method, result):
    from importlib.metadata import EntryPoint

    from redfish_sdk.oem import OEM_ENTRY_POINT_PREFIX, OemCategory, OemProviderRegistry

    module_name = f"example_legacy_{category.lower()}"
    source = (
        f"from redfish_sdk.managers.{package}.base import {base_name}\n"
        f"class Provider({base_name}):\n"
        f"    def {method}(self, *args, **kwargs):\n"
        f"        return {result!r}\n"
    )
    (tmp_path / f"{module_name}.py").write_text(source)
    monkeypatch.syspath_prepend(str(tmp_path))
    selected = OemCategory[category]
    point = EntryPoint(name="legacy-plugin", value=f"{module_name}:Provider", group=f"{OEM_ENTRY_POINT_PREFIX}.{selected.value}")
    try:
        registry = OemProviderRegistry(entry_points=lambda: [point])
        provider = registry.get(selected, point.name)
        assert getattr(provider, method)() == result
    finally:
        sys.modules.pop(module_name, None)
