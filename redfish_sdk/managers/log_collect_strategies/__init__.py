"""Compatibility exports for implementations consolidated in oem_extractors."""
from ..oem_extractors import (
    BaseLogCollectStrategy,
    EnginetechLogCollectStrategy,
    GenericLogCollectStrategy,
    H3cLogCollectStrategy,
    IeitLogCollectStrategy,
    InspurLogCollectStrategy,
    LenovoLogCollectStrategy,
    LogCollectStrategyRegistry,
    SmoothcomputeLogCollectStrategy,
    VendorDetector,
    XFusionLogCollectStrategy,
    ZteLogCollectStrategy,
)

__all__ = [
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
]
