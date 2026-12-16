"""Nettrix (Suma) OEM extractor.

Nettrix BMCs publish drive temperature as a *top-level* field on the
Drive resource (not under ``Oem``); fan speed prefers the standard
``Public.SpeedRatio`` and otherwise falls back to the
``Reading / MaxReadingRange`` derivation:

    Fan.Oem.Public.SpeedRatio           (preferred)
    Fan.Reading / Fan.MaxReadingRange   (fallback, via base class)
    Drive.DiskTemperatureCelsius        (top-level, numeric string)

Nettrix firmware update strategy.

Nettrix BMCs are closest to standard Redfish. The only extension is
SaveConfig at the body top level (not under Oem).

Reference: Nettrix UpdateService firmware update API
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, Optional

from ...models.common import RedfishResponse
from .base import BaseOemExtractor, read_public_field, to_float
from .update import BaseUpdateStrategy

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.drive import Drive
    from ...models.thermal import Fan

logger = logging.getLogger(__name__)


class NettrixOemExtractor(BaseOemExtractor):
    """OEM field extractor for Nettrix servers."""

    def get_fan_speed_ratio(self, fan: Fan) -> Optional[float]:
        public_ratio = to_float(read_public_field(fan.oem, "SpeedRatio"))
        if public_ratio is not None and public_ratio != 0:
            return public_ratio
        # No usable OEM reading — derive from Reading / MaxReadingRange.
        return super().get_fan_speed_ratio(fan)

    def get_drive_temperature_celsius(self, drive: Drive) -> Optional[float]:
        # Nettrix exposes this at the top level, not under Oem.
        return to_float(drive.disk_temperature_celsius)


class NettrixUpdateStrategy(BaseUpdateStrategy):
    """
    Firmware update strategy for Nettrix servers.

    Supported kwargs:
        preserve_config (bool): Preserve config -> body.SaveConfig
    """

    def execute(
        self,
        client: RedfishClient,
        image_uri: str,
        transfer_protocol: str = "HTTPS",
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> RedfishResponse:
        target = self._discover_action_target(client)

        body: Dict[str, Any] = {
            "ImageURI": image_uri,
            "TransferProtocol": transfer_protocol,
        }
        if targets:
            body["Targets"] = targets

        # Nettrix puts SaveConfig at the body top level
        if "preserve_config" in kwargs:
            body["SaveConfig"] = bool(kwargs["preserve_config"])

        logger.info(
            "NettrixUpdateStrategy: triggering SimpleUpdate with ImageURI=%s",
            image_uri,
        )
        return client._http_client.post(target, RedfishResponse, raw_body=body)
