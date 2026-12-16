"""Shared registries for OEM extraction, diagnostic collection, and firmware updates."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Dict, List

from .base import BaseOemExtractor, GenericOemExtractor
from .log_collect import BaseLogCollectStrategy, GenericLogCollectStrategy
from .update import BaseUpdateStrategy, GenericUpdateStrategy

if TYPE_CHECKING:
    from ...models.managers import Manager

logger = logging.getLogger(__name__)


# Singleton fallback for unknown vendors.
_GENERIC_EXTRACTOR = GenericOemExtractor()


class OemExtractorRegistry:
    """
    Registry mapping vendor keys to OEM extractor instances.

    Usage:
        # Registration (done at package import time)
        OemExtractorRegistry.register("xfusion", XFusionOemExtractor())

        # Lookup
        extractor = OemExtractorRegistry.get("xfusion")
        ratio = extractor.get_fan_speed_ratio(fan)
    """

    _extractors: Dict[str, BaseOemExtractor] = {}

    @classmethod
    def register(cls, vendor: str, extractor: BaseOemExtractor) -> None:
        """Register an extractor for a vendor key (case-insensitive)."""
        cls._extractors[vendor.lower()] = extractor
        logger.debug("Registered OEM extractor for vendor: %s", vendor)

    @classmethod
    def get(cls, vendor: str) -> BaseOemExtractor:
        """
        Return the extractor for a vendor, or the generic fallback.

        Args:
            vendor: Vendor key (case-insensitive). Expected values match
                :class:`VendorDetector` output — ``"xfusion"`` /
                ``"inspur"`` / ``"lenovo"`` / ``"nettrix"`` / ``"h3c"`` /
                ``"zte"`` / ``"smoothcompute"`` / ``"generic"``.
        """
        extractor = cls._extractors.get(vendor.lower())
        if extractor is None:
            logger.warning(
                "No OEM extractor registered for vendor '%s', "
                "using generic Redfish extractor",
                vendor,
            )
            return _GENERIC_EXTRACTOR
        return extractor

    @classmethod
    def registered_vendors(cls) -> list:
        """Return the list of registered vendor keys."""
        return list(cls._extractors.keys())

    @classmethod
    def get_firewall_fallback_uris(cls, manager: Manager) -> List[str]:
        """Collect matching vendor paths in registration order without performing I/O."""
        uris = []
        for extractor in cls._extractors.values():
            # Existing extension objects need not implement this new optional hook.
            resolver = getattr(extractor, "get_firewall_fallback_uri", None)
            if resolver is None:
                continue
            uri = resolver(manager)
            if uri and uri not in uris:
                uris.append(uri)
        return uris

    @classmethod
    def get_vnc_fallback_uris(cls, manager: Manager) -> List[str]:
        """Collect vendor VNC paths in registration order without performing I/O."""
        uris = []
        for extractor in cls._extractors.values():
            resolver = getattr(extractor, "get_vnc_fallback_uris", None)
            if resolver is None:
                continue
            for uri in resolver(manager):
                if uri and uri not in uris:
                    uris.append(uri)
        return uris


# Singleton fallback strategy
_GENERIC_LOG_STRATEGY = GenericLogCollectStrategy()


class LogCollectStrategyRegistry:
    """
    Registry mapping vendor keys to log-collect strategy instances.

    Usage:
        # Registration (done at module import time)
        LogCollectStrategyRegistry.register("xfusion", XFusionLogCollectStrategy())

        # Lookup
        strategy = LogCollectStrategyRegistry.get("xfusion")
        body = strategy.build_body(diagnostic_data_type=None)
    """

    _strategies: Dict[str, BaseLogCollectStrategy] = {}

    @classmethod
    def register(cls, vendor: str, strategy: BaseLogCollectStrategy) -> None:
        """
        Register a strategy for a vendor.

        Args:
            vendor: Canonical vendor key (lowercase, e.g., "xfusion")
            strategy: Strategy instance
        """
        cls._strategies[vendor.lower()] = strategy
        logger.debug("Registered log-collect strategy for vendor: %s", vendor)

    @classmethod
    def get(cls, vendor: str) -> BaseLogCollectStrategy:
        """
        Get the log-collect strategy for a vendor.

        Args:
            vendor: Vendor key (case-insensitive)

        Returns:
            Registered strategy, or GenericLogCollectStrategy as fallback
        """
        strategy = cls._strategies.get(vendor.lower())
        if strategy is None:
            logger.warning(
                "No log-collect strategy registered for vendor '%s', "
                "using generic Redfish strategy",
                vendor,
            )
            return _GENERIC_LOG_STRATEGY
        return strategy

    @classmethod
    def registered_vendors(cls) -> list:
        """Return the list of registered vendor keys."""
        return list(cls._strategies.keys())


# Singleton fallback strategy
_GENERIC_UPDATE_STRATEGY = GenericUpdateStrategy()


class UpdateStrategyRegistry:
    """
    Registry mapping vendor keys to update strategy instances.

    Usage:
        # Registration (done at module import time)
        UpdateStrategyRegistry.register("inspur", InspurUpdateStrategy())

        # Lookup
        strategy = UpdateStrategyRegistry.get("inspur")
        response = strategy.execute(client, image_uri, ...)
    """

    _strategies: Dict[str, BaseUpdateStrategy] = {}

    @classmethod
    def register(cls, vendor: str, strategy: BaseUpdateStrategy) -> None:
        """
        Register a strategy for a vendor.

        Args:
            vendor: Canonical vendor key (lowercase, e.g., "inspur")
            strategy: Strategy instance
        """
        cls._strategies[vendor.lower()] = strategy
        logger.debug("Registered update strategy for vendor: %s", vendor)

    @classmethod
    def get(cls, vendor: str) -> BaseUpdateStrategy:
        """
        Get the update strategy for a vendor.

        Args:
            vendor: Vendor key (case-insensitive)

        Returns:
            Registered strategy, or GenericUpdateStrategy as fallback
        """
        strategy = cls._strategies.get(vendor.lower())
        if strategy is None:
            logger.warning(
                "No update strategy registered for vendor '%s', "
                "using generic Redfish strategy",
                vendor,
            )
            return _GENERIC_UPDATE_STRATEGY
        return strategy

    @classmethod
    def registered_vendors(cls) -> list:
        """Return the list of registered vendor keys."""
        return list(cls._strategies.keys())
