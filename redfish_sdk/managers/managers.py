"""
Managers manager — manages BMC (Baseboard Management Controller) resources.

Provides access to:
- Manager info (BMC firmware version, model, etc.)
- Log services and log entries
- Network protocol configuration
- Ethernet interfaces
- Host interfaces
- KVM service configuration (OEM extension)

"""
from __future__ import annotations

import logging
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Type, TypeVar
from urllib.parse import urlsplit

from .. import models
from ..exceptions import RedfishException, RedfishNotFoundError, RedfishValidationError
from ..models.actions import ActionInfo
from ..models.common import Collection, Link, RedfishResponse
from ..models.firewall import (
    Firewall,
    FirewallCollectionKind,
    FirewallConfigEntry,
    FirewallIpRule,
    FirewallPortRule,
    FirewallRule,
)
from ..models.logs import Log, LogActions, LogEntry
from ..models.managers import (
    DnsService,
    EthernetInterface,
    FirewallRules,
    HostInterface,
    HttpsCert,
    KvmService,
    LldpService,
    Manager,
    ManagerActions,
    ManagerResetRequest,
    NetworkProtocol,
    NtpService,
    SecurityService,
    SerialInterface,
    SerialInterfacePatch,
    SnmpService,
    SolSourceControlInfo,
    SyslogService,
    VirtualMedia,
    VirtualMediaEjectMediaRequest,
    VirtualMediaInsertMediaRequest,
    VncService,
)
from ..models.oem import Bmc
from ..models.task import Task
from ._log_helpers import (
    COLLECT_ACTION,
    _direct_task_artifact_uri,
    _format_failure_message,
    _latest_resulting_log_entry,
    _looks_like_collect_task,
    _merge_task_context,
    _resolve_task_log_entry,
    _serialise_messages,
    _task_monitor_artifact_uri,
    _task_versions,
)
from ._request_helpers import compact_optional_fields
from .oem_extractors import OemExtractorRegistry
from .oem_extractors.base import read_oem_service_link
from .oem_providers import OemCategory
from .system_resources import select_member

if TYPE_CHECKING:
    from ..client import CollectionResult, RedfishClient

logger = logging.getLogger(__name__)

_FIREWALL_COLLECTION_FIELDS = {
    FirewallCollectionKind.CONFIG: "firewall_config",
    FirewallCollectionKind.IP_RULES: "ip_rules",
    FirewallCollectionKind.PORT_RULES: "port_rules",
}
FirewallMember = TypeVar("FirewallMember", bound=FirewallRule)


class ManagersManager:
    """
    Manages Redfish Manager resources (BMC).


    """

    def __init__(self, client: RedfishClient):
        self._client = client
        self._http = client._http_client

    def get(self, manager_id: Optional[str] = "1") -> Manager:
        """
        Get a manager (BMC) resource by ID.



        Args:
            manager_id: Manager ID. ``None`` uses the compatibility default
                ``"1"``. If that member is not found, the advertised
                Managers collection is used as a fallback.

        Returns:
            Manager resource
        """
        manager_id = manager_id or "1"

        if manager_id != "1":
            return select_member(
                self._client._get_managers_collection(), manager_id
            )

        managers_odata_id = self._client._get_managers_collection_odata_id()
        resource_url = f"{managers_odata_id}/{manager_id}"
        try:
            return self._http.get(resource_url, Manager)
        except RedfishNotFoundError:
            if manager_id != "1":
                raise
            manager_members = self._client._get_managers_collection()
            if not manager_members:
                raise
            return manager_members[0]

    def log_services(self, manager_id: Optional[str] = None) -> List[Log]:
        """
        Get the list of log services for a manager (BMC).


        """
        from ._log_helpers import require_log_services_link

        manager = self.get(manager_id)
        odata_id = require_log_services_link(manager, f"Manager {manager.id!r}")
        return self._client._get_collection(odata_id, Log)

    def reset(self, reset_type: str = "ForceRestart", manager_id: Optional[str] = None) -> RedfishResponse:
        manager = self.get(manager_id)
        action = ManagerActions.model_validate(manager.actions or {}).manager_reset
        if not action:
            raise RedfishValidationError("Manager does not advertise #Manager.Reset with an action target")
        target = action.require_target(
            action_name="#Manager.Reset", resource_uri=manager.odata_id or ""
        )
        allowed = action.reset_type_allowable_values
        if allowed is None and action.action_info:
            info = self._http.get(action.action_info, ActionInfo)
            allowed = info.allowable_values(ManagerResetRequest.model_fields["reset_type"].alias)
        if not reset_type or (allowed is not None and reset_type not in allowed):
            raise RedfishValidationError(f"Unsupported ResetType {reset_type!r}; advertised values: {allowed}")
        return self._http.post(target, RedfishResponse, body=ManagerResetRequest(reset_type=reset_type))

    def log_service(self, log_id: Optional[str] = None, manager_id: Optional[str] = None) -> Log:
        from ._log_helpers import require_log_services_link, resolve_log_service

        manager = self.get(manager_id)
        path = require_log_services_link(manager, f"Manager {manager.id!r}")
        return resolve_log_service(self._client, path, log_id)

    def clear_log(self, log_id: Optional[str] = None, manager_id: Optional[str] = None) -> None:
        log = self.log_service(log_id, manager_id)
        action = LogActions.model_validate(log.actions or {}).clear_log
        if not action:
            raise RedfishValidationError(f"Manager log {log.id!r} does not advertise #LogService.ClearLog")
        target = action.require_target(
            action_name="#LogService.ClearLog", resource_uri=log.odata_id or ""
        )
        try:
            self._http.post(target, RedfishResponse, raw_body={})
        except RedfishException as exc:
            if exc.status_code != 400:
                raise
            logger.warning(
                "ClearLog with JSON body rejected (HTTP 400) on %s: %s; "
                "retrying without body",
                target,
                exc,
            )
            self._http.post(target, RedfishResponse)

    def log_entries(
        self,
        log_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> List[LogEntry]:
        """
        Get log entries for a manager (BMC) log service.

        Dynamic Entries link discovery + per-entry GET fallback;
        ``log_id`` is optional. See
        :meth:`SystemsManager.log_entries` for the full behaviour contract.
        """
        from ._log_helpers import (
            fetch_log_entries,
            require_log_services_link,
            resolve_log_service,
        )

        manager = self.get(manager_id)
        odata_id = require_log_services_link(manager, f"Manager {manager.id!r}")
        log = resolve_log_service(self._client, odata_id, log_id)
        return fetch_log_entries(self._client, log)

    # ------------------------------------------------------------------
    # Out-of-band diagnostic log collection + download
    # ------------------------------------------------------------------

    def collect_diagnostic_data(
        self,
        diagnostic_data_type: Optional[str] = None,
        log_id: Optional[str] = None,
        manager_id: Optional[str] = None,
        oem_params: Optional[dict] = None,
    ) -> Task:
        """
        Trigger ``#LogService.CollectDiagnosticData`` on a manager log service.

        Automatically detects the server vendor and builds the vendor-specific
        request body. The action target is discovered dynamically from the
        LogService ``Actions`` block (never string-concatenated).

        Args:
            diagnostic_data_type: ``DiagnosticDataType`` value; ``None`` uses
                the vendor default (OEM when available, else ``Manager``).
            log_id: Log service ID. ``None`` auto-selects the sole service.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            oem_params: Optional dict shallow-merged into the request body.

        Returns:
            A :class:`Task` referencing the asynchronous collection.

        Raises:
            RedfishValidationError: When the log service does not expose the
                ``#LogService.CollectDiagnosticData`` action.
        """
        from .oem_extractors import (
            VendorDetector,
        )

        vendor = self._client.oem_vendor or VendorDetector.detect(self._client)
        strategy = self._client.oem_providers.get(OemCategory.LOG_COLLECT, vendor)
        odata_id = strategy.resolve_log_services_odata_id(
            self._client, manager_id
        )

        logger.info(
            "CollectDiagnosticData: vendor=%s, strategy=%s, log_services=%s",
            vendor, type(strategy).__name__, odata_id,
        )
        return strategy.trigger(
            self._client,
            odata_id,
            log_id=log_id,
            diagnostic_data_type=diagnostic_data_type,
            oem_params=oem_params,
            manager_id=manager_id,
        )

    def download_diagnostic_data(
        self,
        task_or_entry,
        output_path: Optional[str] = None,
    ) -> bytes | str:
        """
        Download the artifact produced by a diagnostic-data collection.

        Args:
            task_or_entry: A completed :class:`Task` (its associated log entry
                is resolved to find the artifact URI) or a :class:`LogEntry`
                that already carries ``AdditionalDataURI``.
            output_path: When provided, stream the bundle to this path and
                return the absolute file path; otherwise return ``bytes``.

        Returns:
            The file bytes, or the absolute written path.

        Raises:
            RedfishValidationError: When no artifact URI can be resolved.
            RedfishException: On download HTTP errors.
        """
        from ..models.logs import LogEntry
        from .oem_extractors import (
            VendorDetector,
        )

        # A LogEntry already carries the artifact URI -> plain GET download.
        if isinstance(task_or_entry, LogEntry):
            uri = task_or_entry.additional_data_uri
            if not uri:
                raise RedfishValidationError(
                    "LogEntry has no AdditionalDataURI to download"
                )
            logger.info("Downloading diagnostic data from %s", uri)
            return self._http.download(uri, output_path)

        # A Task -> let the vendor strategy decide how to fetch the bundle
        # (standard AdditionalDataURI GET, or an OEM POST download).
        if isinstance(task_or_entry, Task):
            vendor = self._client.oem_vendor or VendorDetector.detect(self._client)
            strategy = self._client.oem_providers.get(OemCategory.LOG_COLLECT, vendor)
            return strategy.download_artifact(self._client, task_or_entry, output_path)

        # Duck-typed fallback: object exposing additional_data_uri.
        uri = getattr(task_or_entry, "additional_data_uri", None)
        if not uri:
            raise RedfishValidationError(
                "Could not resolve a diagnostic-data download URI"
            )
        logger.info("Downloading diagnostic data from %s", uri)
        return self._http.download(uri, output_path)

    def collect_and_download_diagnostic_data(
        self,
        output_path: Optional[str] = None,
        diagnostic_data_type: Optional[str] = None,
        log_id: Optional[str] = None,
        manager_id: Optional[str] = None,
        poll_interval: int = 5,
        timeout: int = 1800,
        *,
        reuse_existing: bool = True,
        max_retries: int = 0,
        retry_backoff: int = 30,
    ) -> str:
        """
        End-to-end helper: trigger collection, wait, then download.

        Chains :meth:`collect_diagnostic_data` -> :meth:`wait_for_task` (or a
        vendor-specific waiter) -> :meth:`download_diagnostic_data`.

        Resilience:
        - **Reuse of prior collections** (``reuse_existing=True``, default):
          before triggering a new collection, the strategy is asked whether
          the BMC already has a matching task. If found and already
          ``Completed``, its artifact is downloaded directly (avoids piling
          up tasks on BMCs that don't allow concurrent collections or that
          break after repeated triggers). If found and still ``Running``, the
          waiter runs on it directly instead of triggering a duplicate.
        - **Retry** (``max_retries`` > 0): a failed collection
          (:class:`LogCollectFailedError`) is retried up to ``max_retries``
          extra times with ``retry_backoff`` seconds between attempts. Retry
          is opt-in because a full collection is slow (minutes).

        Args:
            output_path: Destination file path for the downloaded bundle.
            diagnostic_data_type: See :meth:`collect_diagnostic_data`.
            log_id: See :meth:`collect_diagnostic_data`.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            poll_interval: Task poll interval in seconds (default 5).
            timeout: Max wait in seconds (default 1800 — bundles are slow).
            reuse_existing: When True (default), look for a matching prior
                task and reuse its artifact/wait on it. Set False to always
                trigger a fresh collection.
            max_retries: Extra retries after a failed collection (default 0
                — no retry). Applies only to trigger-and-wait failures; a
                reused prior task is never retried.
            retry_backoff: Seconds to sleep between retries (default 30).

        Returns:
            The absolute path of the downloaded file.

        Raises:
            LogCollectFailedError: When collection ultimately fails (all
                retries exhausted); carries BMC messages / progress history.
        """
        import time as _time

        from ..exceptions import LogCollectFailedError
        from .oem_extractors import (
            VendorDetector,
        )

        vendor = self._client.oem_vendor or VendorDetector.detect(self._client)
        strategy = self._client.oem_providers.get(OemCategory.LOG_COLLECT, vendor)

        # --- Step 1: reuse a prior collection when available -------------
        if reuse_existing:
            existing = self._find_existing_collect_task(strategy, manager_id)
            if existing is not None:
                state = (existing.task_state or "").lower()
                if state == "completed":
                    logger.info(
                        "collect_and_download: reusing completed prior task %r",
                        existing.id,
                    )
                    return strategy.download_artifact(
                        self._client, existing, output_path
                    )
                # Non-terminal -> just wait on it.
                logger.info(
                    "collect_and_download: waiting on in-flight prior task %r",
                    existing.id,
                )
                finished = strategy.wait_until_ready(
                    self._client, existing, poll_interval, timeout
                )
                return strategy.download_artifact(
                    self._client, finished, output_path
                )

        # --- Step 2: trigger + wait + download, with optional retry ------
        last_exc: Optional[LogCollectFailedError] = None
        attempts = max_retries + 1
        for attempt in range(1, attempts + 1):
            try:
                task = self.collect_diagnostic_data(
                    diagnostic_data_type, log_id, manager_id, oem_params=None
                )
                finished = strategy.wait_until_ready(
                    self._client, task, poll_interval, timeout
                )
                return strategy.download_artifact(
                    self._client, finished, output_path
                )
            except LogCollectFailedError as exc:
                last_exc = exc
                if attempt >= attempts:
                    break
                logger.warning(
                    "collect_and_download: attempt %d/%d failed (%s); "
                    "retrying in %ds",
                    attempt, attempts, exc, retry_backoff,
                )
                _time.sleep(max(int(retry_backoff), 0))

        assert last_exc is not None
        raise last_exc

    def _find_existing_collect_task(
        self, strategy, manager_id: Optional[str]
    ) -> Optional[Task]:
        """Resolve LogServices link then ask the strategy for a prior task."""
        try:
            odata_id = strategy.resolve_log_services_odata_id(
                self._client, manager_id
            )
        except Exception as exc:  # noqa: BLE001 — reuse discovery is best-effort
            logger.debug(
                "collect_and_download: skip reuse discovery (%s)", exc
            )
            return None
        try:
            return strategy.find_existing_task(
                self._client, odata_id, manager_id
            )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "collect_and_download: find_existing_task failed (%s)", exc
            )
            return None

    def network_protocol(self, manager_id: Optional[str] = None) -> NetworkProtocol:
        """
        Get network protocol configuration for a manager.


        """
        manager = self.get(manager_id)
        path = manager.network_protocol and manager.network_protocol.odata_id
        return self._http.get(
            path or f"{manager.odata_id}/NetworkProtocol", NetworkProtocol
        )

    def https_certificates(self, manager_id: Optional[str] = None) -> Collection[Link]:
        """Get the DMTF-standard HTTPS certificate collection.

        Discovers ``ManagerNetworkProtocol.HTTPS.Certificates`` rather than
        constructing a vendor-specific URI. For legacy OEM certificate
        resources, use :meth:`https_cert` as a separate fallback.
        """
        protocol = self.network_protocol(manager_id)
        certificates = protocol.https and protocol.https.certificates
        if not certificates or not certificates.odata_id:
            raise RedfishNotFoundError(
                f"{protocol.odata_id}/HTTPS/Certificates"
            )
        return self._http.get(certificates.odata_id, Collection[Link])

    def ethernet_interfaces(self, manager_id: Optional[str] = None) -> List[EthernetInterface]:
        """
        Get the list of Ethernet interfaces for a manager (BMC).


        """
        manager = self.get(manager_id)
        return self._client._get_collection(
            manager.ethernet_interfaces.odata_id, EthernetInterface
        )

    def host_interfaces(self, manager_id: Optional[str] = None) -> List[HostInterface]:
        """
        Get the list of host interfaces for a manager.


        """
        manager = self.get(manager_id)
        return self._client._get_collection(
            manager.host_interfaces.odata_id, HostInterface
        )

    def kvm_service(self, manager_id: Optional[str] = None) -> KvmService:
        """
        Get KVM service configuration from OEM links.

        The KVM service URI is dynamically discovered from the Manager's
        ``Oem.{vendor}.KVM`` link rather than being hardcoded.
        For standard console availability, prefer ``Manager.GraphicalConsole``.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            KvmService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose a KVM link
        """
        manager = self.get(manager_id)

        # Discover KVM URI from OEM links
        kvm_link = None
        if manager.oem and manager.oem.bmc:
            bmc = manager.oem.bmc
            # Check both "KVM" and "KvmService" OEM keys (vendor-dependent)
            if bmc.kvm_service and bmc.kvm_service.odata_id:
                kvm_link = bmc.kvm_service.odata_id
            elif bmc.kvm and bmc.kvm.odata_id:
                kvm_link = bmc.kvm.odata_id

        # Inspur/浪潮: KVM entry is exposed as the OEM IKVM resource
        # (/Managers/{id}/IKVM) with a per-request SignURL token instead of
        # a KvmService.KvmUrl property. Prefer IKVM when vendor matches;
        # fall back to the standard KvmService path if IKVM is unavailable.
        if self._detect_vendor() == "inspur":
            ikvm = self._ikvm_as_kvm_service(manager)
            if ikvm is not None:
                if kvm_link:
                    self._fill_kvm_sessions(ikvm, kvm_link)
                return ikvm
            if not kvm_link:
                raise RedfishNotFoundError(
                    f"{manager.odata_id}/IKVM"
                )

        if not kvm_link:
            raise RedfishNotFoundError(
                f"{manager.odata_id}/KvmService"
            )

        return self._http.get(kvm_link, KvmService)

    def _detect_vendor(self) -> str:
        """Detect server vendor via VendorDetector, 'generic' on any failure."""
        try:
            from .oem_extractors import VendorDetector
            return VendorDetector.detect(self._client)
        except Exception:
            logger.debug("Vendor detection failed, treating as generic")
            return "generic"

    def _ikvm_as_kvm_service(self, manager: Manager) -> Optional[KvmService]:
        """Fetch the OEM IKVM resource and adapt it to a KvmService model.

        Returns None when the resource is missing (404) or carries no
        usable SignURL; callers fall back to the standard path.
        """
        base = (manager.odata_id or f"/redfish/v1/Managers/{manager.id or '1'}").rstrip("/")
        ikvm_uri = f"{base}/IKVM"
        try:
            raw = self._client.get_raw(ikvm_uri)
        except RedfishException as e:
            logger.debug("IKVM resource not available at %s: %s", ikvm_uri, e)
            return None
        sign_url = raw.get("SignURL") or ""
        if not sign_url:
            logger.debug("IKVM resource at %s has no SignURL", ikvm_uri)
            return None
        return KvmService.model_validate(
            {
                "@odata.id": ikvm_uri,
                "@odata.type": raw.get("@odata.type", "#IKVM.v1_0_2.IKVM"),
                "Id": raw.get("Id", "IKVM"),
                "Name": raw.get("Name", "IKVM"),
                "KvmUrl": sign_url,
            }
        )

    def _fill_kvm_sessions(self, ikvm: KvmService, kvm_link: str) -> None:
        """Best-effort enrichment of session counters from KvmService."""
        try:
            kvm = self._http.get(kvm_link, KvmService)
            ikvm.maximum_number_of_sessions = kvm.maximum_number_of_sessions
            ikvm.number_of_activated_sessions = kvm.number_of_activated_sessions
            ikvm.odata_id = kvm_link
            ikvm.session_timeout_minutes = kvm.session_timeout_minutes
            ikvm.encryption_enabled = kvm.encryption_enabled
            ikvm.activated_sessions_type = kvm.activated_sessions_type
        except RedfishException as e:
            logger.debug("KvmService session enrichment skipped: %s", e)

    # ------------------------------------------------------------------
    # OEM service helpers (batch SDK-GAP elimination)
    # ------------------------------------------------------------------

    def _get_oem_service(
        self, manager_id: Optional[str], attr: str, fallback_attr: Optional[str],
        model_class, resource_label: str,
    ):
        """Fetch a service through its merged or raw named OEM link."""
        manager = self.get(manager_id)
        link = read_oem_service_link(manager, attr, fallback_attr, resource_label)
        if not link:
            raise RedfishNotFoundError(f"{manager.odata_id}/{resource_label}")
        return self._http.get(link, model_class)

    def _firewall_link_from_manager(self, manager: Manager) -> Optional[str]:
        """Resolve advertised firewall links before vendor compatibility paths."""
        legacy_label = Bmc.model_fields["firewall_rules"].alias
        link = read_oem_service_link(manager, "firewall_rules", "firewall", legacy_label)
        if link:
            return link

        security_label = Bmc.model_fields["security_service"].alias
        security_uri = read_oem_service_link(manager, "security_service", None, security_label)
        if security_uri:
            security = self._http.get(security_uri, SecurityService)
            link = security.links.firewall_rules if security.links else None
            if not link or not link.odata_id:
                link = security.firewall_rules
            if link and link.odata_id:
                return link.odata_id

        for candidate in OemExtractorRegistry.get_firewall_fallback_uris(manager):
            try:
                self._http.get(candidate, Firewall)
            except RedfishException as exc:
                if exc.status_code != HTTPStatus.NOT_FOUND:
                    raise
            else:
                return candidate
        return None

    def ntp_service(self, manager_id: Optional[str] = None) -> NtpService:
        """
        Get NTP service configuration for a manager.

        Discovery order:
        1. OEM-advertised ``NtpService`` link on the Manager resource.
        2. The standalone ``Managers/{managerId}/NtpService`` resource when the
           OEM link is absent or not found.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            NtpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose NtpService
        """
        try:
            return self._get_oem_service(
                manager_id, "ntp_service", None, NtpService, "NtpService"
            )
        except RedfishNotFoundError:
            manager = self.get(manager_id)
            if manager.odata_id:
                try:
                    return self._http.get(
                        f"{manager.odata_id.rstrip('/')}/NtpService", NtpService
                    )
                except RedfishNotFoundError:
                    pass
            raise

    def syslog_service(self, manager_id: Optional[str] = None) -> SyslogService:
        """
        Get Syslog service configuration from OEM links.

        DMTF Redfish has no generic Manager syslog-configuration resource;
        do not treat this optional OEM helper as a compliance requirement.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SyslogService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SyslogService
        """
        return self._get_oem_service(
            manager_id, "syslog_service", None, SyslogService, "SyslogService"
        )

    def snmp_service(self, manager_id: Optional[str] = None) -> SnmpService:
        """
        Get SNMP service configuration from OEM links.

        Prefer the DMTF-standard ``ManagerNetworkProtocol.SNMP`` section.
        This helper is only an optional, dynamically discovered OEM fallback.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SnmpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SnmpService
        """
        return self._get_oem_service(
            manager_id, "snmp_service", None, SnmpService, "SnmpService"
        )

    def lldp_service(self, manager_id: Optional[str] = None) -> LldpService:
        """
        Get LLDP service configuration from OEM links.

        DMTF Redfish has no generic Manager LLDP service resource; this
        optional helper must not be required from standards-compliant BMCs.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            LldpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose LldpService
        """
        return self._get_oem_service(
            manager_id, "lldp_service", None, LldpService, "LldpService"
        )

    def dns_service(self, manager_id: Optional[str] = None) -> DnsService:
        """
        Get DNS service configuration from OEM links.

        Prefer ``EthernetInterface.NameServers`` and
        ``ManagerNetworkProtocol.HostName``. This optional helper is a
        dynamically discovered OEM fallback and is not required by DMTF.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            DnsService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose DnsService
        """
        return self._get_oem_service(
            manager_id, "dns_service", None, DnsService, "DnsService"
        )

    def vnc_service(self, manager_id: Optional[str] = None) -> VncService:
        """
        Get VNC/RFB service configuration from OEM links.

        Prefer the DMTF-standard ``ManagerNetworkProtocol.RFB`` section.
        This helper is only an optional, dynamically discovered OEM fallback.

        Discovery order:
        1. ``Oem.{vendor}.RfbService`` link on the Manager resource.
        2. Named ``VncService`` links in merged and raw OEM vendor blocks.
        3. Vendor compatibility paths (e.g. AMI MegaRAC's
           ``{manager}/Oem/Ami/VncService``) when the manager advertises a
           matching OEM block but no named link.
        Advertised resource URIs are followed unchanged, including custom paths.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            VncService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose VncService
        """
        manager = self.get(manager_id)
        resource_label = Bmc.model_fields["vnc_service"].alias
        link = read_oem_service_link(manager, "rfb_service", "vnc_service", resource_label)
        if link:
            return self._http.get(link, VncService)

        for candidate in OemExtractorRegistry.get_vnc_fallback_uris(manager):
            try:
                return self._http.get(candidate, VncService)
            except RedfishException as exc:
                if exc.status_code != HTTPStatus.NOT_FOUND:
                    raise
        raise RedfishNotFoundError(f"{manager.odata_id}/{resource_label}")

    def security_service(self, manager_id: Optional[str] = None) -> SecurityService:
        """
        Get Security service from OEM links.

        For HTTPS certificates, prefer
        ``ManagerNetworkProtocol.HTTPS.Certificates`` via
        :meth:`https_certificates`. This helper is an OEM fallback.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SecurityService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SecurityService
        """
        return self._get_oem_service(
            manager_id, "security_service", None, SecurityService, "SecurityService"
        )

    def https_cert(self, manager_id: Optional[str] = None) -> HttpsCert:
        """
        Get HTTPS certificate information via SecurityService links.

        Prefer :meth:`https_certificates`, which follows the DMTF-standard
        ``ManagerNetworkProtocol.HTTPS.Certificates`` link. This method keeps
        the legacy OEM ``SecurityService.Links.HttpsCert`` fallback available.

        Discovers SecurityService first, then follows its
        ``Links.HttpsCert`` link.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            HttpsCert resource

        Raises:
            RedfishNotFoundError: If HttpsCert link is not available
        """
        sec = self.security_service(manager_id)
        link = None
        if sec.links and sec.links.https_cert and sec.links.https_cert.odata_id:
            link = sec.links.https_cert.odata_id

        if not link:
            raise RedfishNotFoundError(
                f"{sec.odata_id}/HttpsCert"
            )

        return self._http.get(link, HttpsCert)

    def _get_firewall_link(self, manager_id: Optional[str] = None) -> str:
        """Resolve the firewall URI through the shared OEM resolver."""
        manager = self.get(manager_id)
        link = self._firewall_link_from_manager(manager)
        if not link:
            raise RedfishNotFoundError(f"{manager.odata_id}/Firewall")
        return link

    def firewall(self, manager_id: Optional[str] = None) -> Firewall:
        """Get the manager's firewall navigation container by discovered URI."""
        return self._http.get(self._get_firewall_link(manager_id), Firewall)

    def firewall_rules(self, manager_id: Optional[str] = None) -> FirewallRules:
        """Read the legacy firewall model, preserving its public return type."""
        return self._http.get(self._get_firewall_link(manager_id), FirewallRules)

    def _firewall_collection_uri(self, manager_id: Optional[str], kind: str) -> str:
        if isinstance(kind, FirewallCollectionKind):
            kind = kind.value
        if kind not in _FIREWALL_COLLECTION_FIELDS:
            raise RedfishValidationError(
                f"Unknown firewall collection kind {kind!r}; "
                f"expected one of {sorted(item.value for item in FirewallCollectionKind)}"
            )
        firewall = self.firewall(manager_id)
        link = getattr(firewall, _FIREWALL_COLLECTION_FIELDS[kind])
        if not link or not link.odata_id:
            raise RedfishNotFoundError(f"{firewall.odata_id}/{kind}")
        return link.odata_id

    def firewall_rule_collection(
        self, manager_id: Optional[str] = None, kind: str = FirewallCollectionKind.IP_RULES.value,
    ) -> Firewall:
        """Read a firewall sub-collection index without expanding members."""
        return self._http.get(self._firewall_collection_uri(manager_id, kind), Firewall)

    def _firewall_rule_members(
        self, manager_id: Optional[str], kind: FirewallCollectionKind,
        model_class: Type[FirewallMember],
    ) -> CollectionResult[FirewallMember]:
        uri = self._firewall_collection_uri(manager_id, kind)
        return self._client._get_collection(uri, model_class)

    def firewall_ip_rules(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallIpRule]:
        """Expand IP rules using the shared paginated collection reader."""
        return self._firewall_rule_members(manager_id, FirewallCollectionKind.IP_RULES, FirewallIpRule)

    def firewall_port_rules(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallPortRule]:
        """Expand port rules using the shared paginated collection reader."""
        return self._firewall_rule_members(manager_id, FirewallCollectionKind.PORT_RULES, FirewallPortRule)

    def firewall_config_entries(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallConfigEntry]:
        """Expand firewall configuration entries using the shared collection reader."""
        return self._firewall_rule_members(manager_id, FirewallCollectionKind.CONFIG, FirewallConfigEntry)

    def virtual_media(self, manager_id: Optional[str] = None) -> List[VirtualMedia]:
        """
        Get the list of virtual media resources for a manager.

        Uses the standard Redfish VirtualMedia collection link on the
        Manager resource. Falls back to the OEM link if the standard
        link is not present.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of VirtualMedia resources
        """
        manager = self.get(manager_id)

        # Standard Redfish path first
        vm_odata_id = manager.virtual_media and manager.virtual_media.odata_id

        # Fallback to OEM link
        if not vm_odata_id and manager.oem and manager.oem.bmc:
            oem_vm = manager.oem.bmc.virtual_media_oem
            if oem_vm and oem_vm.odata_id:
                vm_odata_id = oem_vm.odata_id

        # Last resort: construct from manager odata_id
        if not vm_odata_id:
            vm_odata_id = f"{manager.odata_id}/VirtualMedia"

        return self._client._get_collection(vm_odata_id, VirtualMedia)

    def virtual_media_resource(
        self,
        media_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> VirtualMedia:
        """Return one advertised VirtualMedia resource without changing it."""
        return select_member(self.virtual_media(manager_id), media_id)

    def insert_virtual_media(
        self,
        image: str,
        media_id: Optional[str] = None,
        manager_id: Optional[str] = None,
        *,
        inserted: Optional[bool] = None,
        write_protected: Optional[bool] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
        transfer_method: Optional[str] = None,
        transfer_protocol_type: Optional[str] = None,
        http_headers: Optional[dict[str, str]] = None,
    ) -> RedfishResponse:
        """Invoke the advertised standard ``InsertMedia`` action."""
        media = self.virtual_media_resource(media_id, manager_id)
        action = media.actions and media.actions.insert_media
        if not action:
            raise RedfishValidationError(
                f"VirtualMedia {media.id!r} does not advertise "
                "#VirtualMedia.InsertMedia with an action target"
            )
        target = action.require_target(
            action_name="#VirtualMedia.InsertMedia",
            resource_uri=media.odata_id or "",
        )

        supplied = {
            "Inserted": inserted,
            "WriteProtected": write_protected,
            "TransferMethod": transfer_method,
            "TransferProtocolType": transfer_protocol_type,
            "HTTPHeaders": http_headers,
        }
        if http_headers is not None:
            header_protocol = (
                transfer_protocol_type or urlsplit(image).scheme
            ).upper()
            if header_protocol and header_protocol not in {"HTTP", "HTTPS"}:
                raise RedfishValidationError(
                    "HTTPHeaders can only be used with HTTP or HTTPS media"
                )
        info = (
            self._http.get(action.action_info, ActionInfo)
            if action.action_info
            and any(value is not None for value in supplied.values())
            else None
        )
        inline_values = {
            "Inserted": action.inserted_allowable_values,
            "WriteProtected": action.write_protected_allowable_values,
            "TransferMethod": action.transfer_method_allowable_values,
            "TransferProtocolType": (
                action.transfer_protocol_type_allowable_values
            ),
        }
        for name, value in supplied.items():
            if value is None or name == "HTTPHeaders":
                continue
            allowed = inline_values[name]
            if allowed is None and info:
                allowed = info.allowable_values(name)
            if allowed is not None and value not in allowed:
                raise RedfishValidationError(
                    f"Unsupported {name} {value!r}; advertised values: {allowed}"
                )

        if http_headers is not None:
            action_advertises_headers = bool(
                info and info.parameter("HTTPHeaders")
            )
            if media.http_headers is None and not action_advertises_headers:
                raise RedfishValidationError(
                    "VirtualMedia does not advertise HTTPHeaders support"
                )

        request = VirtualMediaInsertMediaRequest(
            image=image,
            **compact_optional_fields(
                inserted=inserted,
                write_protected=write_protected,
                username=username,
                password=password,
                transfer_method=transfer_method,
                transfer_protocol_type=transfer_protocol_type,
                http_headers=http_headers,
            ),
        )
        return self._http.post(target, RedfishResponse, body=request)

    def eject_virtual_media(
        self,
        media_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> RedfishResponse:
        """Invoke the advertised standard ``EjectMedia`` action."""
        media = self.virtual_media_resource(media_id, manager_id)
        action = media.actions and media.actions.eject_media
        if not action:
            raise RedfishValidationError(
                f"VirtualMedia {media.id!r} does not advertise "
                "#VirtualMedia.EjectMedia with an action target"
            )
        target = action.require_target(
            action_name="#VirtualMedia.EjectMedia",
            resource_uri=media.odata_id or "",
        )
        return self._http.post(
            target, RedfishResponse, body=VirtualMediaEjectMediaRequest()
        )

    def serial_interfaces(self, manager_id: Optional[str] = None) -> List[SerialInterface]:
        manager = self.get(manager_id)
        link = manager.serial_interfaces
        if not link or not link.odata_id:
            raise RedfishNotFoundError("Manager does not advertise SerialInterfaces (IPMI SOL may be disabled)")
        return self._client._get_collection(link.odata_id, SerialInterface)

    def serial_interface(
        self, identifier: Optional[str] = None, manager_id: Optional[str] = None
    ) -> SerialInterface:
        return select_member(self.serial_interfaces(manager_id), identifier)

    def update_serial_interface(
        self, identifier: Optional[str] = None, manager_id: Optional[str] = None,
        *, interface_enabled: Optional[bool] = None, bit_rate: Optional[str] = None,
        data_bits: Optional[str] = None, stop_bits: Optional[str] = None,
        parity: Optional[str] = None, flow_control: Optional[str] = None,
    ) -> models.RedfishResponse:
        candidate = SerialInterfacePatch(
            interface_enabled=interface_enabled, bit_rate=bit_rate, data_bits=data_bits,
            stop_bits=stop_bits, parity=parity, flow_control=flow_control,
        )
        payload = candidate.model_dump(by_alias=True, exclude_none=True)
        if not payload:
            raise RedfishValidationError("Supply at least one serial configuration field")
        interface = self.serial_interface(identifier, manager_id)
        if not interface.odata_id:
            raise RedfishNotFoundError("SerialInterface does not advertise @odata.id")
        for name, value in payload.items():
            allowed = (interface.model_extra or {}).get(f"{name}@Redfish.AllowableValues")
            if allowed is not None and value not in allowed:
                raise RedfishValidationError(f"Unsupported {name} {value!r}; advertised values: {allowed}")
        # Revalidation marks only supplied fields as set for presence-aware transport.
        body = SerialInterfacePatch.model_validate(payload)
        body.odata_etag = interface.odata_etag
        return self._http.patch(interface.odata_id, models.RedfishResponse, body)

    def sol_source(self, manager_id: Optional[str] = None) -> SolSourceControlInfo:
        """
        Get SOL source control information from OEM links.

        Note: Not all BMC vendors support this endpoint.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SolSourceControlInfo resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SOLSourceControlInfo
        """
        return self._get_oem_service(
            manager_id, "sol_source_control_info", None,
            SolSourceControlInfo, "SOLSourceControlInfo"
        )

    def _diagnostic_log_services_uri(self, manager_id: Optional[str] = None) -> str:
        """
        Return the LogServices collection used by this strategy.

        Diagnostic logs normally live below a Manager, so that remains the
        default.  A vendor can override this hook when its collection action
        is exposed below another Redfish resource (for example, Enginetech
        publishes BlackBox below ComputerSystem).
        """
        from ._log_helpers import require_log_services_link

        manager = self._client.get_manager(manager_id)
        return require_log_services_link(manager, f"Manager {manager.id!r}")

    def _diagnostic_collect_target(self, log_services_odata_id: str, log_id: Optional[str]) -> Optional[str]:
        """
        Return the action URL used to trigger collection, or ``None``.

        Standard behaviour: resolve a single LogService (auto-selecting the
        only one exposing ``CollectDiagnosticData`` when ``log_id`` is None)
        and return its action target. Vendors that publish a collection-level
        OEM action override this.
        """
        from ..exceptions import RedfishException, RedfishValidationError
        from ..models.logs import Log
        from ._log_helpers import _describe_services, resolve_log_service
        from .systems import _extract_action_target

        if log_id is not None:
            log = resolve_log_service(self._client, log_services_odata_id, log_id)
            return _extract_action_target(log.actions, COLLECT_ACTION)

        services = self._client._get_collection(log_services_odata_id, Log)
        if not services:
            raise RedfishException(HTTPStatus.NOT_FOUND.value, f"No log services found under {log_services_odata_id}")
        if len(services) == 1:
            return _extract_action_target(services[0].actions, COLLECT_ACTION)

        supported = []
        for svc in services:
            if not svc.odata_id:
                continue
            try:
                full = self._client._http_client.get(svc.odata_id, Log)
            except RedfishException:
                continue
            if _extract_action_target(full.actions, COLLECT_ACTION):
                supported.append(full)

        if len(supported) == 1:
            logger.info(
                "Auto-selected log service %r for CollectDiagnosticData",
                supported[0].id,
            )
            return _extract_action_target(supported[0].actions, COLLECT_ACTION)
        if not supported:
            raise RedfishValidationError(
                f"No log service under {log_services_odata_id} exposes "
                f"{COLLECT_ACTION}. Available: {_describe_services(services)}"
            )
        raise RedfishValidationError(
            f"Multiple log services support CollectDiagnosticData, "
            f"please specify log_id. Candidates: {_describe_services(supported)}"
        )

    def _trigger_diagnostic_data(
        self,
        strategy,
        log_services_odata_id: str,
        *,
        log_id: Optional[str] = None,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
        manager_id: Optional[str] = None,
    ) -> Task:
        """
        Trigger collection and return a Task. Standard: discover the action
        target, build the body, POST it and parse a Redfish Task.

        Vendors whose trigger response is not a Redfish Task (e.g. ZTE returns
        a plain success message and tracks progress separately) override this
        and return a synthetic Task carrying the context they need later.
        """
        from ..exceptions import RedfishValidationError

        target = strategy.discover_collect_target(self._client, log_services_odata_id, log_id)
        if not target:
            raise RedfishValidationError(
                f"No diagnostic-data collection action found under "
                f"{log_services_odata_id} (strategy={type(strategy).__name__})"
            )
        body = strategy.build_collect_body(diagnostic_data_type, oem_params)
        logger.info("Collect trigger POST %s body=%s", target, body)
        task = self._client._http_client.post(target, Task, raw_body=body)
        if COLLECT_ACTION.removeprefix("#") in target and "/Actions/" in target:
            task.source_log_service_uri = target.split("/Actions/", 1)[0]
        return task

    @staticmethod
    def _diagnostic_collect_body(
        strategy,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Build the trigger request body. Standard: DMTF CollectDiagnosticData.
        """
        body: Dict[str, Any] = {
            "DiagnosticDataType": strategy.resolve_diagnostic_data_type(diagnostic_data_type),
        }
        if oem_params:
            body.update(oem_params)
        return body

    def _diagnostic_download_uri(self, task: Task) -> Optional[str]:
        """
        Locate the diagnostic-data artifact URI from a finished task.

        Standard behaviour checks every URI source advertised by the
        operation: the initial response, completed Task, task monitor,
        Task messages, linked resources, and the resulting LogEntry.
        Returns ``None`` when unresolved.
        """
        task_versions = _task_versions(self._client, task)

        for candidate in task_versions:
            uri = _direct_task_artifact_uri(candidate)
            if uri:
                return uri

        for candidate in task_versions:
            uri = _task_monitor_artifact_uri(self._client, candidate)
            if uri:
                return uri

        for candidate in task_versions:
            entry = _resolve_task_log_entry(self._client, candidate)
            if entry is not None and entry.additional_data_uri:
                return entry.additional_data_uri

        for candidate in task_versions:
            entry = _latest_resulting_log_entry(self._client, candidate)
            if entry is not None and entry.additional_data_uri:
                return entry.additional_data_uri
        return None

    def _wait_for_diagnostic_data(self, task: Task, poll_interval: int = 5, timeout: int = 1800) -> Task:
        """
        Block until the collection is ready, then return the finished task.

        Standard behaviour polls the Redfish TaskService via
        ``wait_for_task`` and validates the terminal state. Vendors whose
        progress is tracked outside TaskService (e.g. ZTE's bespoke
        ``Dump/Progress`` endpoint) override this.

        Raises:
            LogCollectFailedError: When the task ends in a non-OK terminal
                state; carries the full BMC messages for diagnosis.
            RedfishException: When there is no Task id to poll.
        """
        from ..exceptions import (
            LogCollectFailedError,
            RedfishException,
            RedfishNotFoundError,
        )

        # Prefer the id parsed from ``@odata.id`` because some BMCs
        # (smoothcompute 6415 X2, observed in the wild) put a human-friendly
        # name — e.g. "CollectBlackBox" — into the ``Id`` field of the trigger
        # response while the actual TaskService key sits in the URL path
        # (``/redfish/v1/TaskService/Tasks/1``). Falling back to ``task.id``
        # keeps compatibility with BMCs that populate it correctly.
        task_id: Optional[str] = None
        if task.odata_id:
            tail = task.odata_id.rstrip("/").rsplit("/", 1)[-1]
            if tail:
                task_id = tail
        if not task_id:
            task_id = task.id
        if not task_id:
            raise RedfishException(
                500,
                "Collection did not return a Task id; cannot poll for completion",
            )

        # Poll the Task resource URI directly when the trigger response
        # carried one. Enumerating /TaskService/Tasks costs an extra round
        # trip per poll and is a failure point on BMCs whose collection
        # members are link-only placeholders (they fail strict Task
        # validation). The bare id stays the fallback for BMCs that do not
        # advertise a retrievable Task URI.
        finished: Optional[Task] = None
        task_uri = task.odata_id if (task.odata_id or "").startswith("/") else None
        if task_uri:
            try:
                finished = self._client.wait_for_task(task_uri, poll_interval, timeout)
            except RedfishNotFoundError as exc:
                logger.warning(
                    "Task URI %s is not retrievable (%s); falling back to id %r",
                    task_uri, exc, task_id,
                )
        if finished is None:
            finished = self._client.wait_for_task(task_id, poll_interval, timeout)
        state = finished.task_state or ""
        status = finished.task_status or ""
        if state != "Completed" or (status and status != "OK"):
            raise LogCollectFailedError(
                _format_failure_message(task_id, state, status, finished.messages),
                task_id=str(task_id),
                task_state=state,
                task_status=status,
                messages=_serialise_messages(finished.messages),
            )
        return _merge_task_context(task, finished)

    def _find_diagnostic_collect_task(
        self,
        log_services_odata_id: str,
        manager_id: Optional[str] = None,
    ) -> Optional[Task]:
        """
        Return the most recent collection task on the BMC, or ``None``.

        The default implementation walks ``/redfish/v1/TaskService/Tasks`` and
        keeps tasks whose ``Payload.TargetUri`` targets a
        ``CollectDiagnosticData`` action; the newest match (by ``StartTime``
        when available, else by id) is returned. This lets
        :meth:`ManagersManager.collect_and_download_diagnostic_data` reuse a
        prior artifact instead of triggering a redundant (or failing) run.

        Vendors whose progress is not exposed via TaskService (e.g. ZTE)
        override this. Returning ``None`` means "no prior task to reuse; go
        ahead and trigger a fresh collection".
        """
        from ..exceptions import RedfishException

        try:
            tasks = self._client.get_tasks()
        except RedfishException as exc:
            logger.debug("find_existing_task: enumerate failed: %s", exc)
            return None

        matches: list = []
        for t in tasks:
            if not t.odata_id:
                continue
            try:
                # Fetch the full Task resource — the collection listing often
                # omits Payload / Links.
                full = self._client._http_client.get(t.odata_id, Task)
            except RedfishException:
                continue
            if _looks_like_collect_task(full):
                matches.append((full.start_time or "", full))

        if not matches:
            return None

        matches.sort(key=lambda x: x[0], reverse=True)
        newest = matches[0][1]
        logger.info(
            "find_existing_task: reusing Task %s (state=%s)",
            newest.odata_id,
            newest.task_state,
        )
        return newest

    def _download_diagnostic_artifact(self, strategy, task: Task, output_path: Optional[str] = None) -> bytes | str:
        """
        Download the produced bundle. Standard: resolve ``AdditionalDataURI``
        then GET it. Vendors with a POST-download action override this.

        Raises:
            RedfishValidationError: When no artifact URI can be resolved.
        """
        from ..exceptions import RedfishValidationError

        uri = strategy.extract_download_uri(self._client, task)
        if not uri:
            raise RedfishValidationError(
                "Could not resolve a diagnostic-data download URI "
                "from the initial response, task monitor, completed task, "
                "task messages, or resulting LogEntry"
            )
        logger.info("Downloading diagnostic data from %s", uri)
        return self._client._http_client.download(uri, output_path)
