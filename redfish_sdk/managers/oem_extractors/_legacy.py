"""Preserve legacy strategy imports without retaining their package directories."""
from __future__ import annotations

import sys
from importlib import import_module
from importlib.machinery import ModuleSpec
from types import ModuleType

_LEGACY_PACKAGES = {
    "log_collect_strategies": (
        "log_collect",
        (
            "base",
            "enginetech",
            "h3c",
            "inspur",
            "lenovo",
            "registry",
            "smoothcompute",
            "xfusion",
            "zte",
        ),
        (
            "BaseLogCollectStrategy",
            "GenericLogCollectStrategy",
            "EnginetechLogCollectStrategy",
            "XFusionLogCollectStrategy",
            "H3cLogCollectStrategy",
            "IeitLogCollectStrategy",
            "InspurLogCollectStrategy",
            "LenovoLogCollectStrategy",
            "ZteLogCollectStrategy",
            "SmoothcomputeLogCollectStrategy",
            "LogCollectStrategyRegistry",
            "VendorDetector",
        ),
    ),
    "update_strategies": (
        "update",
        (
            "base",
            "enginetech",
            "h3c",
            "inspur",
            "lenovo",
            "nettrix",
            "registry",
            "vendor_detect",
            "xfusion",
            "zte",
        ),
        (
            "BaseUpdateStrategy",
            "GenericUpdateStrategy",
            "EnginetechUpdateStrategy",
            "InspurUpdateStrategy",
            "ZteUpdateStrategy",
            "H3cUpdateStrategy",
            "NettrixUpdateStrategy",
            "XFusionUpdateStrategy",
            "LenovoUpdateStrategy",
            "UpdateStrategyRegistry",
            "VendorDetector",
        ),
    ),
}


def install_legacy_strategy_aliases(manager_package: str) -> None:
    """Register category namespaces and canonical submodules for existing consumers."""
    canonical = import_module(f"{manager_package}.oem_extractors")
    parent = sys.modules[manager_package]
    for legacy_name, (base_module, modules, exports) in _LEGACY_PACKAGES.items():
        package_name = f"{manager_package}.{legacy_name}"
        namespace = ModuleType(package_name)
        namespace.__package__ = package_name
        namespace.__spec__ = ModuleSpec(package_name, loader=None, is_package=True)
        namespace.__path__ = namespace.__spec__.submodule_search_locations
        namespace.__all__ = list(exports)
        for name in exports:
            setattr(namespace, name, getattr(canonical, name))
        for module_name in modules:
            target = base_module if module_name == "base" else module_name
            implementation = import_module(f"{canonical.__name__}.{target}")
            setattr(namespace, module_name, implementation)
            sys.modules[f"{package_name}.{module_name}"] = implementation
        sys.modules[package_name] = namespace
        setattr(parent, legacy_name, namespace)
