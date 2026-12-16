"""Compatibility exports for implementations consolidated in oem_extractors."""
from ..oem_extractors import (
    BaseUpdateStrategy,
    EnginetechUpdateStrategy,
    GenericUpdateStrategy,
    H3cUpdateStrategy,
    InspurUpdateStrategy,
    LenovoUpdateStrategy,
    NettrixUpdateStrategy,
    UpdateStrategyRegistry,
    VendorDetector,
    XFusionUpdateStrategy,
    ZteUpdateStrategy,
)

__all__ = [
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
]
