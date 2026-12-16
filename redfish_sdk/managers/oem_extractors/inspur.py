"""Inspur (IEIT_SYSTEMS) OEM extractor.

Inspur BMCs publish fan speed under two possible OEM sub-keys and drive
temperature under a lowercase field name inside ``Public``:

    Fan.Oem.gOemCustomeString.SpeedRatio   (preferred; note: the typo
                                            "Customestring" is from the
                                            BMC firmware itself)
    Fan.Oem.Public.SpeedRatio              (fallback when the former is
                                            absent or reported as 0)
    Drive.Oem.Public.temperature           (lowercase key, Celsius)

Inspur out-of-band log collection strategy.

Inspur-compatible BMCs (including IEIT SYSTEMS) do NOT expose the standard
per-LogService ``#LogService.CollectDiagnosticData``. Instead the Manager
``LogServices`` collection or one of its members advertises OEM actions:

    #LogService.CollectAllLog   -> POST .../LogServices/Actions/Oem/Public/CollectAllLog
    #LogService.DownloadAllLog  -> POST .../LogServices/Actions/Oem/Public/DownloadAllLog

Observed flow (verified against a real cs5280h3 BMC):
    1. POST CollectAllLog with an empty body  -> HTTP 202 + a Task
    2. Poll the Task until Completed
    3. POST DownloadAllLog with an empty body -> HTTP 200 + the .tar.gz bundle
       directly in the body (Content-Disposition carries the filename, e.g.
       ``dump_8ME800499_20260902-1146.tar.gz``).

Reference: vendor-specific one-click Redfish collection for Inspur

Inspur firmware update strategy.

Inspur BMCs use heavy OEM extensions under Oem.Public, including
FlashItem selection, BIOS update type, PFR options, and file server
credentials in the request body.

Reference: Inspur UpdateService firmware update API
"""
from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any, Dict, Optional

from ...models.common import RedfishResponse
from ...models.task import Task
from .base import (
    SECURE_UPDATE_PROTOCOL,
    BaseLogCollectStrategy,
    BaseOemExtractor,
    BaseUpdateStrategy,
    read_public_field,
    read_vendor_field,
    to_float,
)

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.drive import Drive
    from ...models.thermal import Fan

logger = logging.getLogger(__name__)


class InspurOemExtractor(BaseOemExtractor):
    """OEM field extractor for Inspur servers."""

    def get_fan_speed_ratio(self, fan: Fan) -> Optional[float]:
        # gOemCustomeString wins; fall back to Public when it's missing
        # or explicitly reported as 0 (some Inspur BMCs zero-fill the
        # OEM slot while the actual reading lives under Public).
        primary = to_float(
            read_vendor_field(fan.oem, "gOemCustomeString", "SpeedRatio")
        )
        if primary is not None and primary != 0:
            return primary
        fallback = to_float(read_public_field(fan.oem, "SpeedRatio"))
        return fallback if fallback is not None else primary

    def get_drive_temperature_celsius(self, drive: Drive) -> Optional[float]:
        # Note: lowercase 'temperature'. The PascalCase
        # ``TemperatureCelsius`` alias must NOT match this reading —
        # :func:`read_public_field` matches by exact alias so the two
        # keys stay isolated.
        return to_float(read_public_field(drive.oem, "temperature"))


# OEM action names published on the collection or a LogService member.
_COLLECT_ACTION = "#LogService.CollectAllLog"
_DOWNLOAD_ACTION = "#LogService.DownloadAllLog"


class InspurLogCollectStrategy(BaseLogCollectStrategy):
    """
    Log-collect strategy for Inspur and compatible IEIT SYSTEMS servers.

    Uses the Manager LogServices ``CollectAllLog`` / ``DownloadAllLog`` OEM
    action pair instead of the standard per-LogService action. Descriptors may
    live on either the collection root or an advertised member.
    """

    def find_existing_task(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """
        Inspur never reuses a prior task — the collection artifact is written
        to a fixed BMC path (``/tmp/onekeylog.tar.gz``) and overwritten /
        purged between runs, so a "Completed" Task on the BMC does NOT imply
        the artifact still exists (verified on cs5280h3: reusing a prior
        task and calling DownloadAllLog returns 404
        ``Base.1.13.0.ResourceNotFound`` for the tar.gz).

        Returning ``None`` forces
        :meth:`ManagersManager.collect_and_download_diagnostic_data` to
        trigger a fresh collection, which regenerates the file first.
        """
        return None

    def discover_collect_target(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        log_id: Optional[str],
    ) -> Optional[str]:
        """Return the advertised ``CollectAllLog`` action target."""
        return self._collection_action_target(
            client, log_services_odata_id, _COLLECT_ACTION
        )

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Inspur CollectAllLog takes an empty body (plus any oem_params)."""
        body: Dict[str, Any] = {}
        if oem_params:
            body.update(oem_params)
        return body

    def download_artifact(
        self,
        client: RedfishClient,
        task: Task,
        output_path: Optional[str] = None,
    ) -> bytes | str:
        """POST ``DownloadAllLog`` and stream the returned .tar.gz bundle."""
        # The download action lives on the same collection as the task was
        # triggered from; re-discover it from the Manager LogServices.
        log_services_odata_id = self._task_log_services_hint(client, task)
        target = self._collection_action_target(
            client, log_services_odata_id, _DOWNLOAD_ACTION
        )
        if not target:
            from ...exceptions import RedfishValidationError

            raise RedfishValidationError(
                f"Inspur BMC does not expose {_DOWNLOAD_ACTION} on "
                f"{log_services_odata_id}"
            )
        logger.info("Inspur DownloadAllLog -> %s", target)
        return client._http_client.download_via_post(target, output_path)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _collection_action_target(
        client: RedfishClient,
        log_services_odata_id: str,
        action_name: str,
    ) -> Optional[str]:
        """
        Read an OEM ``ActionTarget`` from a LogServices collection or member.

        Inspur publishes the collection-level action either directly under
        ``Actions.Oem`` (``{"Oem": {"#LogService.CollectAllLog": {...}}}``)
        or nested under a vendor sub-key such as ``Public``
        (``{"Oem": {"Public": {"#LogService.CollectAllLog": {...}}}}``).
        :meth:`LogServicesCollection.oem_action` handles both shapes. Some
        IEIT SYSTEMS firmwares advertise the same action pair only on the
        ``Public`` LogService member, so the advertised members are checked
        when the collection root has no matching action.
        """
        from ...exceptions import RedfishException
        from ...models.log_collect import LogServicesCollection
        from ...models.logs import Log

        collection = client._http_client.get(
            log_services_odata_id, LogServicesCollection
        )
        action = collection.oem_action(action_name)
        if action and action.target:
            return action.target

        for member in collection.members:
            if not member.odata_id:
                continue
            try:
                log_service = client._http_client.get(member.odata_id, Log)
            except RedfishException as exc:
                logger.debug(
                    "Skipping LogService %s during Inspur action discovery: %s",
                    member.odata_id,
                    exc,
                )
                continue
            actions = (
                log_service.actions.model_dump(
                    by_alias=True, exclude_none=True
                )
                if log_service.actions
                else None
            )
            member_view = LogServicesCollection.model_construct(actions=actions)
            action = member_view.oem_action(action_name)
            if action and action.target:
                logger.info(
                    "Discovered %s on LogService member %s",
                    action_name,
                    member.odata_id,
                )
                return action.target
        return None

    @staticmethod
    def _task_log_services_hint(client: RedfishClient, task: Task) -> str:
        """
        Return the advertised Manager LogServices collection path for the
        download action.
        """
        from .._log_helpers import require_log_services_link

        manager = client.get_manager()
        return require_log_services_link(manager, f"Manager {manager.id!r}")


class IeitLogCollectStrategy(InspurLogCollectStrategy):
    """Inspur-compatible flow with IEIT's reusable, eventually visible tasks."""

    def find_existing_task(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """Reuse an in-flight IEIT task instead of starting a duplicate."""
        task = BaseLogCollectStrategy.find_existing_task(
            self, client, log_services_odata_id, manager_id
        )
        if task is None:
            return None
        state = (task.task_state or "").lower()
        if state in {"completed", "exception", "killed", "cancelled"}:
            return None
        return task

    def wait_until_ready(
        self,
        client: RedfishClient,
        task: Task,
        poll_interval: int = 5,
        timeout: int = 1800,
    ) -> Task:
        """Wait for an IEIT task while tolerating its visibility delay."""
        from ...exceptions import RedfishException

        task_id = None
        if task.odata_id:
            task_id = task.odata_id.rstrip("/").rsplit("/", 1)[-1]
        task_id = task_id or task.id
        if not task_id:
            raise RedfishException(
                500,
                "Collection did not return a Task id; cannot poll for completion",
            )

        step = max(float(poll_interval), 0.001)
        elapsed = 0.0
        while elapsed < timeout:
            try:
                visible = (
                    client._http_client.get(task.odata_id, Task)
                    if task.odata_id
                    else client.get_task(str(task_id))
                )
            except RedfishException as exc:
                if not self._is_task_visibility_delay(exc):
                    raise
                logger.info(
                    "IEIT Task %s is not visible yet; retrying in %ss",
                    task_id,
                    step,
                )
                time.sleep(step)
                elapsed += step
                continue

            logger.info(
                "IEIT Task %s is visible: state=%s, percent=%s%%",
                task_id,
                visible.task_state,
                visible.percent_complete,
            )
            remaining = max(timeout - elapsed, step)
            return super().wait_until_ready(
                client,
                visible,
                poll_interval=poll_interval,
                timeout=remaining,
            )

        raise TimeoutError(
            f"Task {task_id} did not complete within {timeout} seconds"
        )

    @staticmethod
    def _is_task_visibility_delay(exc: Exception) -> bool:
        """Return whether IEIT reported its transient no-running-task code."""
        from ...exceptions import RedfishException

        if not isinstance(exc, RedfishException) or exc.status_code != 500:
            return False
        try:
            body = json.loads(exc.body or "{}")
        except (TypeError, ValueError):
            return False
        return body.get("code") == 17017


class InspurUpdateStrategy(BaseUpdateStrategy):
    """
    Firmware update strategy for Inspur servers.

    Supported kwargs:
        username (str): File server username -> body.Username
        password (str): File server password -> body.Password
        preserve_config (bool): Preserve config -> Oem.Public.PreserveConf
        flash_item (str): BMC/BIOS/CPLD -> Oem.Public.FlashItem
        bios_update_type (str): FullBIOS/SeamlessBIOS -> Oem.Public.BIOSUpdateType
        bios_flash (str): Flash1/Flash2/Both -> Oem.Public.BiosFlash
        pfr_type (bool): PFR update toggle -> Oem.Public.PFRType
        pfr_region (str): PFR region -> Oem.Public.PFRRegion
        pfr_update_dynamic (bool): PFR dynamic update -> Oem.Public.PFRUpdateDynamic
        seamless_module (str): BIOS_ONLY/ME/MICROCODE -> Oem.Public.SeamlessModule
    """

    def execute(
        self,
        client: RedfishClient,
        image_uri: str,
        transfer_protocol: str = SECURE_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> RedfishResponse:
        return super().execute(client, image_uri, transfer_protocol, targets, **kwargs)

    def build_body(
        self,
        image_uri: str,
        transfer_protocol: str = SECURE_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:

        body: Dict[str, Any] = {
            "ImageURI": image_uri,
            "TransferProtocol": transfer_protocol,
        }

        # File server credentials
        if kwargs.get("username"):
            body["Username"] = kwargs["username"]
        if kwargs.get("password"):
            body["Password"] = kwargs["password"]

        # Build OEM extension
        oem_public: Dict[str, Any] = {}

        if kwargs.get("flash_item"):
            oem_public["FlashItem"] = kwargs["flash_item"]
        if "preserve_config" in kwargs:
            oem_public["PreserveConf"] = bool(kwargs["preserve_config"])
        if kwargs.get("bios_update_type"):
            oem_public["BIOSUpdateType"] = kwargs["bios_update_type"]
        if kwargs.get("bios_flash"):
            oem_public["BiosFlash"] = kwargs["bios_flash"]
        if "pfr_type" in kwargs:
            oem_public["PFRType"] = bool(kwargs["pfr_type"])
        if kwargs.get("pfr_region"):
            oem_public["PFRRegion"] = kwargs["pfr_region"]
        if "pfr_update_dynamic" in kwargs:
            oem_public["PFRUpdateDynamic"] = bool(kwargs["pfr_update_dynamic"])
        if kwargs.get("seamless_module"):
            oem_public["SeamlessModule"] = kwargs["seamless_module"]

        if oem_public:
            body["Oem"] = {"Public": oem_public}

        return body
