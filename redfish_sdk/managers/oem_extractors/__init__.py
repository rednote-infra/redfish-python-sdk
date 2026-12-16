"""Vendor implementations for resource extraction, log collection, and firmware updates.

Each vendor module owns its supported capabilities. Category interfaces remain
separate so existing registered providers retain their contracts and defaults.
"""
from .ami import AMI_OEM_VENDOR, AmiOemExtractor
from .base import GENERIC_OEM_VENDOR, BaseOemExtractor, GenericOemExtractor
from .enginetech import (
    ENGINETECH_OEM_VENDOR,
    EnginetechLogCollectStrategy,
    EnginetechOemExtractor,
    EnginetechUpdateStrategy,
)
from .h3c import H3cLogCollectStrategy, H3cOemExtractor, H3cUpdateStrategy
from .inspur import IeitLogCollectStrategy, InspurLogCollectStrategy, InspurOemExtractor, InspurUpdateStrategy
from .lenovo import LenovoLogCollectStrategy, LenovoOemExtractor, LenovoUpdateStrategy
from .log_collect import BaseLogCollectStrategy, GenericLogCollectStrategy
from .nettrix import NettrixOemExtractor, NettrixUpdateStrategy
from .registry import LogCollectStrategyRegistry, OemExtractorRegistry, UpdateStrategyRegistry
from .smoothcompute import SmoothcomputeLogCollectStrategy
from .update import BaseUpdateStrategy, GenericUpdateStrategy
from .vendor_detect import VendorDetector
from .xfusion import XFusionLogCollectStrategy, XFusionOemExtractor, XFusionUpdateStrategy
from .zte import ZteLogCollectStrategy, ZteOemExtractor, ZteUpdateStrategy

_XFUSION_VENDOR = "xfusion"
_INSPUR_VENDOR = "inspur"
_LENOVO_VENDOR = "lenovo"
_NETTRIX_VENDOR = "nettrix"
_H3C_VENDOR = "h3c"
_ZTE_VENDOR = "zte"
_IEIT_VENDOR = "ieit"
_SMOOTHCOMPUTE_VENDOR = "smoothcompute"

OemExtractorRegistry.register(GENERIC_OEM_VENDOR, GenericOemExtractor())
OemExtractorRegistry.register(AMI_OEM_VENDOR, AmiOemExtractor())
OemExtractorRegistry.register(ENGINETECH_OEM_VENDOR, EnginetechOemExtractor())
OemExtractorRegistry.register(_XFUSION_VENDOR, XFusionOemExtractor())
OemExtractorRegistry.register(_INSPUR_VENDOR, InspurOemExtractor())
OemExtractorRegistry.register(_LENOVO_VENDOR, LenovoOemExtractor())
OemExtractorRegistry.register(_NETTRIX_VENDOR, NettrixOemExtractor())
OemExtractorRegistry.register(_H3C_VENDOR, H3cOemExtractor())
OemExtractorRegistry.register(_ZTE_VENDOR, ZteOemExtractor())
LogCollectStrategyRegistry.register(GENERIC_OEM_VENDOR, GenericLogCollectStrategy())
LogCollectStrategyRegistry.register(ENGINETECH_OEM_VENDOR, EnginetechLogCollectStrategy())
LogCollectStrategyRegistry.register(_XFUSION_VENDOR, XFusionLogCollectStrategy())
LogCollectStrategyRegistry.register(_H3C_VENDOR, H3cLogCollectStrategy())
LogCollectStrategyRegistry.register(_INSPUR_VENDOR, InspurLogCollectStrategy())
LogCollectStrategyRegistry.register(_IEIT_VENDOR, IeitLogCollectStrategy())
LogCollectStrategyRegistry.register(_LENOVO_VENDOR, LenovoLogCollectStrategy())
LogCollectStrategyRegistry.register(_ZTE_VENDOR, ZteLogCollectStrategy())
LogCollectStrategyRegistry.register(
    _SMOOTHCOMPUTE_VENDOR, SmoothcomputeLogCollectStrategy()
)
UpdateStrategyRegistry.register(GENERIC_OEM_VENDOR, GenericUpdateStrategy())
UpdateStrategyRegistry.register(ENGINETECH_OEM_VENDOR, EnginetechUpdateStrategy())
UpdateStrategyRegistry.register(_INSPUR_VENDOR, InspurUpdateStrategy())
UpdateStrategyRegistry.register(_ZTE_VENDOR, ZteUpdateStrategy())
UpdateStrategyRegistry.register(_H3C_VENDOR, H3cUpdateStrategy())
UpdateStrategyRegistry.register(_NETTRIX_VENDOR, NettrixUpdateStrategy())
UpdateStrategyRegistry.register(_XFUSION_VENDOR, XFusionUpdateStrategy())
UpdateStrategyRegistry.register(_LENOVO_VENDOR, LenovoUpdateStrategy())

__all__ = [
    "BaseOemExtractor",
    "GenericOemExtractor",
    "AmiOemExtractor",
    "EnginetechOemExtractor",
    "XFusionOemExtractor",
    "InspurOemExtractor",
    "LenovoOemExtractor",
    "NettrixOemExtractor",
    "H3cOemExtractor",
    "ZteOemExtractor",
    "OemExtractorRegistry",
    "VendorDetector",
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
]
