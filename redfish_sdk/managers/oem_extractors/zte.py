"""ZTE OEM extractor.

ZTE BMCs publish both fan speed and drive temperature under ``Public``
with the standard PascalCase field names (identical shape to H3C in the
observed dumps):

    Fan.Oem.Public.SpeedRatio             (percent)
    Drive.Oem.Public.TemperatureCelsius   (Celsius)

ZTE out-of-band log collection strategy.

ZTE BMCs do NOT use the standard per-LogService ``CollectDiagnosticData`` nor
a Redfish TaskService flow. Instead the ``LogServices`` *collection* exposes
OEM actions under ``Actions.Oem`` and progress is tracked on a bespoke
endpoint:

    #LogServices.Dump          -> POST .../LogServices/Actions/LogServices.Dump
    #LogServices.Dump/Progress -> GET  .../LogServices/Actions/LogServices.Dump/Progress
    #LogServices.ExportLogs    -> POST .../LogServices/Actions/LogServices.ExportLogs

Observed flow (verified against a real BMC):
    1. POST Dump  body={"Type": "AllLogs"}  -> HTTP 200 (Base.1.8.1.Success);
       NOT a Redfish Task.
    2. GET Dump/Progress -> {"State", "Percentage", "TarPath", "Type"}.
       Poll until State == "STATE_SUCCESSED"; TarPath is the produced file.
    3. POST ExportLogs body={"Type": <Type>, "Content": <TarPath>} -> the
       bundle bytes with ``Content-Disposition`` carrying the filename.

Because the trigger response is not a Redfish Task, this strategy returns a
*synthetic* Task carrying the progress URL / LogServices context needed later,
and overrides ``wait_until_ready`` to poll the OEM progress endpoint.

Reference: vendor-specific one-click Redfish collection for ZTE

ZTE firmware update strategy.

ZTE BMCs extend SimpleUpdate with OEM fields under Oem.Public for
BMC/BIOS flash selection, config preservation, and apply time.

Reference: ZTE UpdateService firmware update API
"""
from __future__ import annotations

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
    to_float,
)

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.drive import Drive
    from ...models.thermal import Fan

logger = logging.getLogger(__name__)


class ZteOemExtractor(BaseOemExtractor):
    """OEM field extractor for ZTE servers."""

    def get_fan_speed_ratio(self, fan: Fan) -> Optional[float]:
        return to_float(read_public_field(fan.oem, "SpeedRatio"))

    def get_drive_temperature_celsius(self, drive: Drive) -> Optional[float]:
        return to_float(read_public_field(drive.oem, "TemperatureCelsius"))


_DUMP_ACTION = "#LogServices.Dump"
_EXPORT_ACTION = "#LogServices.ExportLogs"
_DEFAULT_TYPE = "AllLogs"
# Terminal progress states.
_DONE_STATES = {
    "STATE_COMPLETED",
    "STATE_SUCCESS",
    "STATE_SUCCESSED",
    "STATE_FINISH",
}
_FAIL_STATES = {"STATE_FAILED", "STATE_ERROR"}


class ZteLogCollectStrategy(BaseLogCollectStrategy):
    """Log-collect strategy for ZTE servers."""

    default_diagnostic_data_type = _DEFAULT_TYPE

    # ------------------------------------------------------------------
    # Trigger
    # ------------------------------------------------------------------

    def discover_collect_target(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        log_id: Optional[str],
    ) -> Optional[str]:
        """Return the collection-level OEM ``LogServices.Dump`` target."""
        from ...models.log_collect import LogServicesCollection

        collection = client._http_client.get(
            log_services_odata_id, LogServicesCollection
        )
        action = collection.oem_action(_DUMP_ACTION)
        return action.target if action else None

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"Type": diagnostic_data_type or _DEFAULT_TYPE}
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
        """POST Dump and return a synthetic Task carrying progress context."""
        from ...exceptions import RedfishException, RedfishValidationError
        from ...models.common import RedfishResponse
        from ...models.log_collect import ZteDumpProgress

        target = self.discover_collect_target(
            client, log_services_odata_id, log_id
        )
        if not target:
            raise RedfishValidationError(
                f"ZTE BMC does not expose {_DUMP_ACTION} under "
                f"{log_services_odata_id}"
            )
        body = self.build_collect_body(diagnostic_data_type, oem_params)
        progress_url = f"{target}/Progress"
        previous_tar_path = None
        try:
            previous = client._http_client.get(
                progress_url, ZteDumpProgress
            )
            if previous.is_valid_tar_path():
                previous_tar_path = previous.tar_path
        except RedfishException as exc:
            logger.debug(
                "Could not capture ZTE progress before collection: %s", exc
            )
        logger.info("ZTE Dump trigger POST %s body=%s", target, body)
        # Dump returns a success message, not a Task; ignore the parsed body.
        client._http_client.post(target, RedfishResponse, raw_body=body)

        # Stash context on the synthetic Task (Entity allows extra fields).
        return Task.model_construct(
            id="zte-dump",
            task_state="Running",
            _zte_progress_url=progress_url,
            _zte_log_services_odata_id=log_services_odata_id,
            _zte_manager_id=manager_id,
            _zte_fresh_trigger=True,
            _zte_previous_tar_path=previous_tar_path,
        )

    # ------------------------------------------------------------------
    # Existing-task discovery (via Dump/Progress, not TaskService)
    # ------------------------------------------------------------------

    def find_existing_task(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """
        Probe ``Dump/Progress`` for a reusable collection.

        - Terminal success or 100 percent → return ``None`` because ZTE
          may retain stale progress after deleting the generated archive.
        - Non-terminal (Running / preparing) → synthetic Task marked
          ``Running`` carrying the progress URL, so the caller can just wait.
        - ``State`` in FAIL or missing → return ``None`` (no reuse; a fresh
          collection should be triggered).
        """
        from ...exceptions import RedfishException
        from ...models.log_collect import ZteDumpProgress

        target = self.discover_collect_target(
            client, log_services_odata_id, log_id=None
        )
        if not target:
            return None
        progress_url = f"{target}/Progress"
        try:
            prog = client._http_client.get(progress_url, ZteDumpProgress)
        except RedfishException:
            return None

        state = prog.state or ""
        if state in _DONE_STATES or str(prog.percentage) == "100":
            logger.info(
                "ZTE find_existing_task: ignoring completed collection tar=%s",
                prog.tar_path,
            )
            return None
        if state and state not in _FAIL_STATES:
            logger.info(
                "ZTE find_existing_task: reusing in-flight collection (state=%s)",
                state,
            )
            return Task.model_construct(
                id="zte-dump",
                task_state="Running",
                _zte_progress_url=progress_url,
                _zte_log_services_odata_id=log_services_odata_id,
                _zte_manager_id=manager_id,
            )
        return None

    # ------------------------------------------------------------------
    # Wait (bespoke progress endpoint, not TaskService)
    # ------------------------------------------------------------------

    def wait_until_ready(
        self,
        client: RedfishClient,
        task: Task,
        poll_interval: int = 5,
        timeout: int = 1800,
    ) -> Task:
        """Poll the OEM ``Dump/Progress`` endpoint until completion."""
        from ...exceptions import LogCollectFailedError, RedfishException
        from ...models.log_collect import ZteDumpProgress

        progress_url = getattr(task, "_zte_progress_url", None)
        if not progress_url:
            raise RedfishException(
                500, "ZTE progress URL missing on the collection task"
            )

        # Guard against 0 poll_interval causing a busy loop.
        step = max(int(poll_interval), 1)
        elapsed = 0
        tar_path: Optional[str] = None
        iteration = 0
        history: list = []
        fresh_trigger = bool(getattr(task, "_zte_fresh_trigger", False))
        previous_tar_path = getattr(task, "_zte_previous_tar_path", None)
        observed_new_run = False
        while elapsed < timeout:
            prog = client._http_client.get(progress_url, ZteDumpProgress)
            state = prog.state or ""
            pct = prog.percentage
            tar_path = prog.tar_path or tar_path
            history.append(prog.snapshot())
            logger.info(
                "ZTE Dump progress: state=%s percent=%s tar=%s",
                state, pct, tar_path,
            )
            terminal_success = state in _DONE_STATES or str(pct) == "100"
            if not terminal_success and state not in _FAIL_STATES:
                observed_new_run = True
            if terminal_success:
                stale_terminal = (
                    fresh_trigger
                    and not observed_new_run
                    and previous_tar_path
                    and tar_path == previous_tar_path
                )
                if stale_terminal or (
                    fresh_trigger
                    and previous_tar_path is None
                    and iteration == 0
                ):
                    logger.info(
                        "Ignoring stale ZTE terminal progress for tar=%s",
                        tar_path,
                    )
                else:
                    task._zte_tar_path = tar_path  # type: ignore[attr-defined]
                    task._zte_type = prog.type_ or _DEFAULT_TYPE  # type: ignore[attr-defined]
                    task.task_state = "Completed"
                    return task
            # Ignore a stale STATE_FAILED reading on the very first poll (the
            # BMC often keeps the previous run's terminal state until the new
            # task takes over); treat it as terminal on the second read.
            if state in _FAIL_STATES and iteration > 0:
                raise LogCollectFailedError(
                    f"ZTE diagnostic collection failed: state={state!r}, "
                    f"message={prog.message!r} (tar_path={tar_path!r})",
                    task_id=str(task.id or "zte-dump"),
                    task_state=state,
                    task_status=prog.message or "",
                    progress_history=history,
                )
            time.sleep(step)
            elapsed += step
            iteration += 1

        raise LogCollectFailedError(
            f"ZTE diagnostic collection did not complete within {timeout}s "
            f"(last state={history[-1]['state'] if history else 'unknown'!r})",
            task_id=str(task.id or "zte-dump"),
            task_state=history[-1]["state"] if history else "",
            progress_history=history,
        )

    # ------------------------------------------------------------------
    # Download (ExportLogs streams the produced TarPath)
    # ------------------------------------------------------------------

    def download_artifact(
        self,
        client: RedfishClient,
        task: Task,
        output_path: Optional[str] = None,
    ) -> bytes | str:
        """POST ``LogServices.ExportLogs`` and stream the returned archive."""
        from ...exceptions import RedfishValidationError
        from ...models.log_collect import LogServicesCollection, ZteDumpProgress

        tar_path = getattr(task, "_zte_tar_path", None)
        log_type = getattr(task, "_zte_type", None)
        if not tar_path or not log_type:
            # Fall back to reading progress once more.
            progress_url = getattr(task, "_zte_progress_url", None)
            if progress_url:
                prog = client._http_client.get(progress_url, ZteDumpProgress)
                tar_path = tar_path or prog.tar_path
                log_type = log_type or prog.type_
        if not tar_path:
            raise RedfishValidationError(
                "ZTE download failed: no TarPath resolved from Dump/Progress"
            )

        manager_id = getattr(task, "_zte_manager_id", None)
        log_services_odata_id = getattr(
            task, "_zte_log_services_odata_id", None
        ) or self.resolve_log_services_odata_id(client, manager_id)
        collection = client._http_client.get(
            log_services_odata_id, LogServicesCollection
        )
        action = collection.oem_action(_EXPORT_ACTION)
        if not action or not action.target:
            raise RedfishValidationError(
                f"ZTE BMC does not expose {_EXPORT_ACTION} under "
                f"{log_services_odata_id}"
            )
        body = {
            "Type": log_type or _DEFAULT_TYPE,
            "Content": tar_path,
        }
        logger.info(
            "ZTE ExportLogs POST %s Type=%s Content=%s",
            action.target,
            body["Type"],
            tar_path,
        )
        return client._http_client.download_via_post(
            action.target, output_path, raw_body=body
        )


class ZteUpdateStrategy(BaseUpdateStrategy):
    """
    Firmware update strategy for ZTE servers.

    Supported kwargs:
        preserve_config (bool): Preserve config -> Oem.Public.PreserveConf
        bmc_flash (str): Flash1/Flash2/Both -> Oem.Public.BMCFlash
        bios_flash (str): Flash1/Flash2/Both -> Oem.Public.BiosFlash
        apply_time (str): Immediate/OnReset -> Oem.Public.ApplyTime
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

        # Build OEM extension
        oem_public: Dict[str, Any] = {}

        if "preserve_config" in kwargs:
            oem_public["PreserveConf"] = bool(kwargs["preserve_config"])
        if kwargs.get("bmc_flash"):
            oem_public["BMCFlash"] = kwargs["bmc_flash"]
        if kwargs.get("bios_flash"):
            oem_public["BiosFlash"] = kwargs["bios_flash"]
        if kwargs.get("apply_time"):
            oem_public["ApplyTime"] = kwargs["apply_time"]

        if oem_public:
            body["Oem"] = {"Public": oem_public}

        return body
