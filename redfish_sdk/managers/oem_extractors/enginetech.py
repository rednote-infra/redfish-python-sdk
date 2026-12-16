"""Enginetech OEM firewall resource placement.

Enginetech System BlackBox diagnostic-log strategy.

Enginetech exposes the standard ``CollectDiagnosticData`` action below a
ComputerSystem rather than below a Manager::

    Systems/{id}/LogServices/BlackBox/Actions/LogService.CollectDiagnosticData

The completed artifact is advertised by the fixed ``Latest`` LogEntry.  This
strategy keeps the SDK's public one-click API unchanged while adapting those
two resource-placement differences.

Enginetech firmware update strategy.

Enginetech BMCs use the Oem.Public extension to distinguish the firmware type
being flashed (BMC / BIOS / CPLD, etc.) and to carry file-server
credentials plus config-preservation flags in the SimpleUpdate body.

Reference: Enginetech UpdateService firmware update API
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, Optional

from ...models.common import RedfishResponse
from ...models.logs import LogEntry
from ...models.task import Task
from .base import (
    DEFAULT_UPDATE_PROTOCOL,
    FIREWALL_RESOURCE,
    BaseLogCollectStrategy,
    BaseOemExtractor,
    BaseUpdateStrategy,
    manager_oem_resource_uri,
)

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.managers import Manager

logger = logging.getLogger(__name__)


ENGINETECH_OEM_KEY = "Enginetech"
ENGINETECH_OEM_VENDOR = ENGINETECH_OEM_KEY.lower()


class EnginetechOemExtractor(BaseOemExtractor):
    """Retain default telemetry while supporting Enginetech's firewall child."""

    def get_firewall_fallback_uri(self, manager: Manager) -> Optional[str]:
        """Return a firewall path only when the Manager identifies this OEM layout."""
        return manager_oem_resource_uri(manager, ENGINETECH_OEM_KEY, FIREWALL_RESOURCE)


class EnginetechLogCollectStrategy(BaseLogCollectStrategy):
    """Collect and download Enginetech BlackBox diagnostic data."""

    default_diagnostic_data_type = "OEM"
    _LOG_SERVICE_ID = "BlackBox"
    _ENTRY_ID = "Latest"

    def resolve_log_services_odata_id(
        self,
        client: RedfishClient,
        manager_id: Optional[str] = None,
    ) -> str:
        """Discover the sole ComputerSystem's LogServices collection."""
        from .._log_helpers import require_log_services_link

        system = client.get_system()
        return require_log_services_link(system, f"System {system.id!r}")

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build the request accepted by Enginetech BlackBox."""
        body: Dict[str, Any] = {
            "DiagnosticDataType": self.resolve_diagnostic_data_type(
                diagnostic_data_type
            ),
            "OEMDiagnosticDataType": "BlackBox",
        }
        if oem_params:
            body.update(oem_params)
        return body

    def extract_download_uri(
        self,
        client: RedfishClient,
        task: Task,
    ) -> Optional[str]:
        """Read AdditionalDataURI from BlackBox/Entries/Latest."""
        from ...exceptions import RedfishValidationError
        from .._log_helpers import resolve_log_service

        log_services_odata_id = self.resolve_log_services_odata_id(client)
        log = resolve_log_service(
            client, log_services_odata_id, self._LOG_SERVICE_ID
        )
        entries_odata_id = (
            log.entries.odata_id if log.entries is not None else None
        )
        if not entries_odata_id:
            raise RedfishValidationError(
                "Enginetech BlackBox LogService has no Entries link"
            )

        entry_uri = f"{entries_odata_id.rstrip('/')}/{self._ENTRY_ID}"
        entry = client._http_client.get(entry_uri, LogEntry)
        if not entry.additional_data_uri:
            raise RedfishValidationError(
                f"Enginetech BlackBox entry {entry_uri} has no "
                "AdditionalDataURI"
            )
        return entry.additional_data_uri

    def find_existing_task(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """Always generate a fresh bundle because ``Latest`` is overwritten."""
        return None


class EnginetechUpdateStrategy(BaseUpdateStrategy):
    """
    Firmware update strategy for Enginetech servers.

    Supported kwargs:
        image_type (str): Firmware type -> Oem.Public.ImageType
                          (e.g. "BMC", "BIOS", "HPM")
        username (str): File server username -> body.Username
        password (str): File server password -> body.Password
        preserve_config (bool): Preserve config -> Oem.Public.PreserveConf
    """

    def execute(
        self,
        client: RedfishClient,
        image_uri: str,
        transfer_protocol: str = DEFAULT_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> RedfishResponse:
        return super().execute(client, image_uri, transfer_protocol, targets, **kwargs)

    def build_body(
        self,
        image_uri: str,
        transfer_protocol: str = DEFAULT_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:

        body: Dict[str, Any] = {
            "ImageURI": image_uri,
            "TransferProtocol": transfer_protocol,
        }

        # Callers must configure targets explicitly. Do not infer them in the
        # strategy because that could update the wrong firmware component.
        if not targets:
            raise ValueError(
                "EnginetechUpdateStrategy requires explicit 'targets' "
                "configuration (for example, --targets "
                "/redfish/v1/UpdateService/FirmwareInventory/BMCImage1); "
                "the strategy does not infer a default target."
            )
        body["Targets"] = targets

        # File server credentials
        if kwargs.get("username"):
            body["Username"] = kwargs["username"]
        if kwargs.get("password"):
            body["Password"] = kwargs["password"]

        # Build OEM extension
        oem_public: Dict[str, Any] = {}

        if kwargs.get("image_type"):
            oem_public["ImageType"] = kwargs["image_type"]
        if "preserve_config" in kwargs:
            oem_public["PreserveConf"] = bool(kwargs["preserve_config"])

        if oem_public:
            body["Oem"] = {"Public": oem_public}

        return body
