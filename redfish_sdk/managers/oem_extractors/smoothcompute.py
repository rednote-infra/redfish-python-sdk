"""smoothcompute out-of-band log collection strategy.

smoothcompute BMCs (observed on the 6415 X2 family) do NOT publish the
standard ``#LogService.CollectDiagnosticData`` action on any LogService.
Instead an OEM ``DiagnosticService`` on the Manager exposes a two-action
"black-box" collection pair, and the trigger returns a *standard* Redfish
Task so we can reuse ``wait_for_task`` / ``wait_until_ready`` unchanged.

Observed flow (verified end-to-end against a real 6415 X2 BMC):
    1. POST /redfish/v1/Managers/{id}/DiagnosticService/Actions/
            DiagnosticService.CollectBlackBox
       (empty body) -> HTTP 200 + Task ({Id, TaskState=Running,
       Oem.BMC.ProgressMessage})
    2. Poll /redfish/v1/TaskService/Tasks/{Id} until TaskState=Completed
       (~15s on the tested BMC; PercentComplete progresses monotonically)
    3. POST /redfish/v1/Managers/{id}/DiagnosticService/Actions/
            DiagnosticService.ExportBlackBox
       (empty body) -> HTTP 200 + binary zip.gz with a descriptive
       Content-Disposition filename (e.g.
       ``6415_X2_9800216104486830_20260902-0943.zip.gz`` — product, SN,
       timestamp).

Reference: vendor-specific one-click Redfish collection for smoothcompute (Vendor="smoothcompute",
Product="6415 X2")
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, Iterator, Optional

from ...models.task import Task
from .base import BaseLogCollectStrategy

if TYPE_CHECKING:
    from ...client import RedfishClient

logger = logging.getLogger(__name__)


# OEM Manager sub-resource + its two collection actions.
_DIAG_SUBPATH = "DiagnosticService"
_COLLECT_ACTION = "#DiagnosticService.CollectBlackInfo"
_DOWNLOAD_ACTION = "#DiagnosticService.DownloadBlackInfo"


def _absolute_action_target(target: Optional[str], base_url: str) -> Optional[str]:
    """Return an invokable action target.

    Absolute paths and URLs are returned unchanged (the layout verified on
    real hardware). A relative target is resolved against the resource that
    advertised it.
    """
    if not target:
        return None
    if target.startswith(("/", "http://", "https://")):
        return target
    return f"{base_url.rstrip('/')}/{target.lstrip('/')}"


def _iter_oem_blocks(manager: Any) -> Iterator[Dict[str, Any]]:
    """Yield every raw ``Oem.<vendor>`` block published by a Manager."""
    oem = getattr(manager, "oem", None)
    if oem is not None:
        for value in (oem.model_extra or {}).values():
            if isinstance(value, dict):
                yield value
        bmc = getattr(oem, "bmc", None)
        bmc_extra = getattr(bmc, "model_extra", None) or {}
        if bmc_extra:
            yield bmc_extra
    raw_oem = (getattr(manager, "model_extra", None) or {}).get("Oem")
    if isinstance(raw_oem, dict):
        for value in raw_oem.values():
            if isinstance(value, dict):
                yield value


class SmoothcomputeLogCollectStrategy(BaseLogCollectStrategy):
    """
    Log-collect strategy for smoothcompute servers.

    Trigger + download live on the OEM ``DiagnosticService`` of a Manager;
    the trigger response is a standard Redfish Task, so wait / progress reuse
    the base ``wait_until_ready`` (TaskService polling) unchanged.

    Two publication layouts are observed in the field and both are
    supported: a standalone ``{manager}/DiagnosticService`` sub-resource
    (verified end-to-end on a 6415 X2 BMC) and the same service inlined in
    ``{manager}.Oem.<vendor>.DiagnosticService`` (rebranded SKUs such as
    YLX Y742, where the sub-resource URI answers 404).
    """

    def discover_collect_target(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        log_id: Optional[str],
    ) -> Optional[str]:
        """Return the ``DiagnosticService.CollectBlackBox`` action target."""
        return self._diag_action_target(
            client, log_services_odata_id, _COLLECT_ACTION
        )

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """CollectBlackBox takes an empty body (plus any oem_params)."""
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
        """POST ``DiagnosticService.ExportBlackBox`` and stream the bundle."""
        from ...exceptions import RedfishValidationError

        # The download action lives on the same DiagnosticService the trigger
        # ran under; discover it from the same Manager the task belongs to.
        manager_url = self._task_manager_url(client, task)
        target = self._diag_action_target_via_manager(
            client, manager_url, _DOWNLOAD_ACTION
        )
        if not target:
            raise RedfishValidationError(
                f"smoothcompute BMC does not expose {_DOWNLOAD_ACTION} on "
                f"{manager_url}/{_DIAG_SUBPATH} nor in the Manager OEM block"
            )
        logger.info("smoothcompute ExportBlackBox -> %s", target)
        return client._http_client.download_via_post(target, output_path)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _diag_action_target(
        self,
        client: RedfishClient,
        log_services_odata_id: str,
        action_name: str,
    ) -> Optional[str]:
        """
        Resolve DiagnosticService (a Manager sub-resource) from the
        LogServices link the caller gave us: strip the trailing
        "/LogServices" to get the Manager URL, then follow to
        Manager/DiagnosticService.
        """
        manager_url = log_services_odata_id.rstrip("/")
        if manager_url.endswith("/LogServices"):
            manager_url = manager_url[: -len("/LogServices")]
        return self._diag_action_target_via_manager(
            client, manager_url, action_name
        )

    @staticmethod
    def _diag_action_target_via_manager(
        client: RedfishClient,
        manager_url: str,
        action_name: str,
    ) -> Optional[str]:
        """
        Resolve an action published by the OEM DiagnosticService of a Manager.

        The standalone sub-resource is tried first; the inline
        ``Manager.Oem.<vendor>.DiagnosticService`` block is the fallback for
        BMCs that only publish the service inside the OEM object.
        """
        from ...exceptions import RedfishException
        from ...models.log_collect import DiagnosticService

        manager_url = manager_url.rstrip("/")
        diag_url = f"{manager_url}/{_DIAG_SUBPATH}"
        try:
            diag = client._http_client.get(diag_url, DiagnosticService)
        except RedfishException as exc:
            logger.info(
                "GET %s unavailable (%s); trying the Manager OEM block",
                diag_url, exc,
            )
            diag = None
        action = diag.action(action_name) if diag is not None else None
        if action is not None:
            target = _absolute_action_target(action.target, diag_url)
            if target:
                return target
        return SmoothcomputeLogCollectStrategy._embedded_diag_action_target(
            client, manager_url, action_name
        )

    @staticmethod
    def _embedded_diag_action_target(
        client: RedfishClient,
        manager_url: str,
        action_name: str,
    ) -> Optional[str]:
        """
        Resolve an action from ``Manager.Oem.<vendor>.DiagnosticService``.

        The embedded block may inline the ``Actions`` map or advertise only a
        link, in which case the link is followed.
        """
        from ...exceptions import RedfishException
        from ...models.log_collect import DiagnosticService
        from ...models.managers import Manager

        try:
            manager = client._http_client.get(manager_url, Manager)
        except RedfishException as exc:
            logger.warning("GET %s failed: %s", manager_url, exc)
            return None

        for block in _iter_oem_blocks(manager):
            embedded = block.get(_DIAG_SUBPATH)
            if not isinstance(embedded, dict):
                continue
            base_url = embedded.get("@odata.id") or manager_url
            if isinstance(embedded.get("Actions"), dict):
                try:
                    diag = DiagnosticService.model_validate(embedded)
                except Exception as exc:  # noqa: BLE001 - vendor shapes vary
                    logger.debug(
                        "Embedded DiagnosticService at %s did not parse: %s",
                        base_url, exc,
                    )
                    continue
            else:
                link = embedded.get("@odata.id")
                if not isinstance(link, str) or not link:
                    continue
                try:
                    diag = client._http_client.get(link, DiagnosticService)
                except RedfishException as exc:
                    logger.warning("GET %s failed: %s", link, exc)
                    continue
                base_url = link
            action = diag.action(action_name)
            if action is None:
                continue
            target = _absolute_action_target(action.target, base_url)
            if target:
                logger.info(
                    "smoothcompute %s resolved from the Manager OEM block (%s)",
                    action_name, base_url,
                )
                return target
        return None

    @staticmethod
    def _task_manager_url(client: RedfishClient, task: Task) -> str:
        """
        Best-effort Manager URL the DiagnosticService lives under.

        Resolves the default Manager through its advertised collection.
        """
        manager = client.get_manager()
        return manager.odata_id
