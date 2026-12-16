"""H3C OEM extractor.

H3C BMCs publish both fan speed and drive temperature under ``Public``
with the standard PascalCase field names:

    Fan.Oem.Public.SpeedRatio             (percent)
    Drive.Oem.Public.TemperatureCelsius   (Celsius)

H3C SDS diagnostic-log collection strategy.

H3C HDM does not expose the standard per-LogService
``#LogService.CollectDiagnosticData`` action.  The Manager instead publishes
OEM ``Manager.Dump`` and ``Manager.GeneralDownload`` actions.  Collection
creates an asynchronous Redfish Task; after it completes, the SDS archive is
downloaded with a second POST.

Observed on H3C HDM firmware 2.09, ``#Manager.GeneralDownload`` is advertised
as an empty object without a ``target``.  For that specific malformed action
descriptor, this strategy derives the conventional action URI from the
advertised Manager resource rather than treating an unadvertised action as
available.

H3C firmware update strategy.

H3C BMCs do NOT send a separate TransferProtocol field; the protocol is
embedded in the ImageURI. For SFTP/CIFS, credentials are also embedded
in the URI (e.g., sftp://user:pwd@host/path).

Reference: H3C UpdateService firmware update API
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, Optional
from urllib.parse import urlparse, urlunparse

from ...models.common import Collection, Link, RedfishResponse
from ...models.managers import Manager
from ...models.task import Task
from .base import (
    DEFAULT_UPDATE_PROTOCOL,
    BaseLogCollectStrategy,
    BaseOemExtractor,
    BaseUpdateStrategy,
    read_public_field,
    to_float,
)

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.drive import Drive
    from ...models.thermal import Fan

logger = logging.getLogger(__name__)


class H3cOemExtractor(BaseOemExtractor):
    """OEM field extractor for H3C servers."""

    def get_fan_speed_ratio(self, fan: Fan) -> Optional[float]:
        return to_float(read_public_field(fan.oem, "SpeedRatio"))

    def get_drive_temperature_celsius(self, drive: Drive) -> Optional[float]:
        return to_float(read_public_field(drive.oem, "TemperatureCelsius"))


_DUMP_ACTION = "#Manager.Dump"
_DOWNLOAD_ACTION = "#Manager.GeneralDownload"
_SDS_PATH = "/mnt/sdmmc0p1/sds/bmc/dump.tar.gz"


class H3cLogCollectStrategy(BaseLogCollectStrategy):
    """Collect and download H3C SDS bundles through Manager OEM actions."""

    def find_existing_task(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """Always create a fresh SDS bundle at H3C's fixed artifact path."""
        return None

    def discover_collect_target(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        log_id: Optional[str],
    ) -> Optional[str]:
        """Return the Manager-level ``Manager.Dump`` action target."""
        manager = self._manager_for_log_services(client, log_services_odata_id)
        advertised, target = self._manager_oem_action(manager, _DUMP_ACTION)
        return target if advertised else None

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build H3C's request for generating an SDS archive on the BMC."""
        body: Dict[str, Any] = {
            "Type": "URI",
            "Content": _SDS_PATH,
        }
        if diagnostic_data_type:
            body["LogType"] = diagnostic_data_type
        if oem_params:
            body.update(oem_params)
        return body

    def trigger(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        *,
        log_id: Optional[str] = None,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
        manager_id: Optional[str] = None,
    ) -> Task:
        """POST ``Manager.Dump`` and convert its task collection response."""
        from ...exceptions import RedfishValidationError

        manager = self._manager_for_log_services(client, log_services_odata_id)
        advertised, target = self._manager_oem_action(manager, _DUMP_ACTION)
        if not advertised or not target:
            raise RedfishValidationError(
                f"H3C Manager {manager.odata_id!r} does not expose "
                f"{_DUMP_ACTION} with an action target"
            )

        body = self.build_collect_body(diagnostic_data_type, oem_params)
        logger.info("H3C Manager.Dump POST %s body=%s", target, body)
        response = client._http_client.post(
            target, Collection[Link], raw_body=body
        )

        task_url = next(
            (
                member.odata_id
                for member in response.members or []
                if member.odata_id
            ),
            None,
        )
        if not task_url and response.odata_id and "/Tasks/" in response.odata_id:
            task_url = response.odata_id
        if not task_url:
            raise RedfishValidationError(
                "H3C Manager.Dump did not return a Redfish Task reference"
            )

        return Task.model_construct(
            id=task_url.rstrip("/").rsplit("/", 1)[-1],
            odata_id=task_url,
            _h3c_manager_id=self._manager_id(manager),
        )

    def wait_until_ready(
        self,
        client: RedfishClient,
        task: Task,
        poll_interval: int = 5,
        timeout: int = 1800,
    ) -> Task:
        """Wait through TaskService while retaining the owning Manager id."""
        finished = super().wait_until_ready(
            client, task, poll_interval=poll_interval, timeout=timeout
        )
        manager_id = getattr(task, "_h3c_manager_id", None)
        if manager_id:
            finished = finished.model_copy(
                update={"_h3c_manager_id": manager_id}
            )
        return finished

    def download_artifact(
        self,
        client: RedfishClient,
        task: Task,
        output_path: Optional[str] = None,
    ) -> bytes | str:
        """POST ``Manager.GeneralDownload`` and save the returned archive."""
        from ...exceptions import RedfishValidationError

        manager_id = getattr(task, "_h3c_manager_id", None)
        manager = client.get_manager(manager_id)
        advertised, target = self._manager_oem_action(
            manager, _DOWNLOAD_ACTION
        )
        if not advertised:
            raise RedfishValidationError(
                f"H3C Manager {manager.odata_id!r} does not advertise "
                f"{_DOWNLOAD_ACTION}"
            )
        if not target and manager.odata_id:
            target = (
                f"{manager.odata_id.rstrip('/')}"
                "/Actions/Oem/Public/Manager.GeneralDownload"
            )
        if not target:
            raise RedfishValidationError(
                f"Could not resolve {_DOWNLOAD_ACTION} for H3C Manager"
            )

        body = {
            "TransferProtocol": "HTTPS",
            "Content": _SDS_PATH,
        }
        logger.info("H3C Manager.GeneralDownload POST %s", target)
        return client._http_client.download_via_post(
            target, output_path, raw_body=body
        )

    @staticmethod
    def _manager_for_log_services(
        client: RedfishClient, log_services_odata_id: str
    ) -> Manager:
        """Resolve the Manager owning an advertised LogServices collection."""
        suffix = "/LogServices"
        manager_url = log_services_odata_id.rstrip("/")
        if manager_url.endswith(suffix):
            manager_url = manager_url[: -len(suffix)]
        manager_id = manager_url.rstrip("/").rsplit("/", 1)[-1]
        return client.get_manager(manager_id)

    @staticmethod
    def _manager_id(manager: Manager) -> Optional[str]:
        if manager.odata_id:
            return manager.odata_id.rstrip("/").rsplit("/", 1)[-1]
        return str(manager.id) if manager.id is not None else None

    @staticmethod
    def _manager_oem_action(
        manager: Manager, action_name: str
    ) -> tuple[bool, Optional[str]]:
        """Return whether an H3C OEM action is advertised and its target."""
        if manager.actions is None:
            return False, None
        actions = manager.actions.model_dump(by_alias=True, exclude_none=True)
        oem = actions.get("Oem")
        public = oem.get("Public") if isinstance(oem, dict) else None
        if not isinstance(public, dict) or action_name not in public:
            return False, None
        descriptor = public[action_name]
        if not isinstance(descriptor, dict):
            return True, None
        target = descriptor.get("target")
        return True, target if isinstance(target, str) and target else None


class H3cUpdateStrategy(BaseUpdateStrategy):
    """
    Firmware update strategy for H3C servers.

    Supported kwargs:
        username (str): File server username -> embedded in ImageURI
        password (str): File server password -> embedded in ImageURI
        preserve_config (bool): True -> "Retain", False -> "Restore"
                                Maps to Oem.Public.Preserve
        restore_mode (str): Retain/Restore/ForceRestore -> Oem.Public.Preserve
                            (overrides preserve_config if both are set)
        reboot_mode (str): Auto/Manual -> Oem.Public.RebootMode
        backup (str): Backup option -> Oem.Public.Backup
        bios_flash (str): Flash1/Flash2/Both -> Oem.Public.BiosFlash
        image_md5_uri (str): MD5 checksum URI -> Oem.Public.ImageMd5URI
        delay (str): Delay duration -> Oem.Public.Date
        upgrade_type (str): all/bios/me/microcode -> Oem.Public.UpgradeType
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

        # H3C embeds credentials in the URI for SFTP/CIFS
        final_uri = self._build_uri_with_credentials(
            image_uri,
            transfer_protocol,
            kwargs.get("username"),
            kwargs.get("password"),
        )

        # H3C does NOT send TransferProtocol as a separate field
        body: Dict[str, Any] = {
            "ImageURI": final_uri,
        }

        # Build OEM extension
        oem_public: Dict[str, Any] = {}

        # Preserve config: restore_mode takes precedence
        if kwargs.get("restore_mode"):
            oem_public["Preserve"] = kwargs["restore_mode"]
        elif "preserve_config" in kwargs:
            oem_public["Preserve"] = "Retain" if kwargs["preserve_config"] else "Restore"

        if kwargs.get("reboot_mode"):
            oem_public["RebootMode"] = kwargs["reboot_mode"]
        if kwargs.get("backup"):
            oem_public["Backup"] = kwargs["backup"]
        if kwargs.get("bios_flash"):
            oem_public["BiosFlash"] = kwargs["bios_flash"]
        if kwargs.get("image_md5_uri"):
            oem_public["ImageMd5URI"] = kwargs["image_md5_uri"]
        if kwargs.get("delay"):
            oem_public["Date"] = kwargs["delay"]
        if kwargs.get("upgrade_type"):
            oem_public["UpgradeType"] = kwargs["upgrade_type"]

        if oem_public:
            body["Oem"] = {"Public": oem_public}

        return body

    @staticmethod
    def _build_uri_with_credentials(
        image_uri: str,
        transfer_protocol: str,
        username: Optional[str],
        password: Optional[str],
    ) -> str:
        """
        Embed credentials into the URI for protocols that require it.

        For SFTP/CIFS, H3C expects: sftp://user:pwd@host/path
        For HTTP/TFTP/NFS, credentials are not embedded.
        """
        if not username:
            return image_uri

        proto_lower = transfer_protocol.lower()
        if proto_lower not in ("sftp", "cifs"):
            return image_uri

        parsed = urlparse(image_uri)

        # If credentials are already in the URI, don't override
        if parsed.username:
            return image_uri

        # Build netloc with credentials
        credentials = username
        if password:
            credentials = f"{username}:{password}"

        new_netloc = f"{credentials}@{parsed.hostname}"
        if parsed.port:
            new_netloc = f"{new_netloc}:{parsed.port}"

        return urlunparse((
            parsed.scheme or proto_lower,
            new_netloc,
            parsed.path,
            parsed.params,
            parsed.query,
            parsed.fragment,
        ))
