"""
RedfishClient — the top-level entry point for the Redfish Python SDK.

Aggregates all service managers into a single object, providing a clean
and intuitive interface for interacting with a BMC via Redfish.

Usage:
    import os
    from redfish_sdk import RedfishClient

    # Credentials are read from environment variables:
    #   BMC_IP, BMC_USERNAME, BMC_PASSWORD
    client = RedfishClient(
        host=os.environ["BMC_IP"],
        username=os.environ["BMC_USERNAME"],
        password=os.environ["BMC_PASSWORD"],
    )

    # Get system info
    system = client.get_system()

    # List CPUs
    cpus = client.get_processors()

    # Reset server
    client.reset("GracefulRestart")

    # Close when done
    client.close()

    # Or use as context manager
    with RedfishClient(
        host=os.environ["BMC_IP"],
        username=os.environ["BMC_USERNAME"],
        password=os.environ["BMC_PASSWORD"],
    ) as client:
        system = client.get_system()

"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import cached_property
from http import HTTPStatus
from pathlib import Path
from typing import Any, Dict, Generic, List, Literal, Mapping, Optional, Type, TypeVar, Union
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from ._service_root import DEFAULT_SERVICE_ROOT
from ._transport import CaBundle
from .auth import AuthenticationMode
from .changes import ChangeSet
from .exceptions import (
    RedfishException,
    RedfishMissingAttributeError,
    RedfishValidationError,
)
from .http_client import RedfishHttpClient
from .managers.oem_providers import OemProviderRegistry
from .models.account import Account, AccountCreate, AccountPatch, AccountService, Role
from .models.attribute_registry import AttributeRegistry
from .models.chassis import Chassis
from .models.common import Collection, Entity, Link, RedfishResponse
from .models.composition import CompositionService, ResourceBlock, ResourceZone
from .models.cooling import (
    CoolantConnector,
    CoolingUnit,
    EnvironmentMetrics,
    Sensor,
)
from .models.cooling import (
    Fan as StandaloneFan,
)
from .models.drive import Drive
from .models.event import EventService, Subscription
from .models.fabric import CXLLogicalDevice, Port, PortMetrics
from .models.firewall import (
    Firewall,
    FirewallCollectionKind,
    FirewallConfigEntry,
    FirewallIpRule,
    FirewallPortRule,
)
from .models.fru import Fru
from .models.logs import Log, LogEntry
from .models.managers import (
    DnsService,
    EthernetInterface,
    FirewallRules,
    HostInterface,
    HttpsCert,
    KvmService,
    LldpService,
    Manager,
    NetworkProtocol,
    NtpService,
    SecurityService,
    SerialInterface,
    SnmpService,
    SolSourceControlInfo,
    SyslogService,
    VirtualMedia,
    VncService,
)
from .models.memory import Memory
from .models.oem import MainBoard
from .models.policy import Policy, PolicyCondition, PolicyResponse, PolicyService
from .models.power import Power, PowerSubsystem, PowerSupply, PowerSupplyMetrics
from .models.processor import Processor
from .models.registry import Registry, ResolvedMessage
from .models.resource_key import RedfishResource
from .models.root import RootService
from .models.session import Session, SessionService
from .models.settings import ApplyTime, MaintenanceWindow
from .models.system_resources import (
    MemoryChunks,
    MemoryDomain,
    MemoryMetrics,
    NetworkInterface,
    NetworkPort,
    SecureBoot,
)
from .models.systems import Bios, BootOption, System, SystemPatchSetting
from .models.task import AsyncOperationResult, Task, TaskRecoveryPolicy, TaskService
from .models.telemetry import MetricDefinition, MetricReport, MetricReportDefinition, TelemetryService, Triggers
from .models.thermal import Fan, InletHistoryTemperature, Thermal
from .models.update import (
    ClientCertificate,
    FirmwareInventory,
    FirmwareUpdateResponse,
    SoftwareInventory,
    UpdateParameters,
    UpdateService,
    UpdateServiceCapabilities,
)
from .request import _UNSET_BODY, HttpMethod, QueryParameters
from .resource_index import (
    DEFAULT_DISCOVERY_MAX_DEPTH,
    DEFAULT_DISCOVERY_MAX_RESOURCES,
    ResourceIndex,
    _validate_selection,
    discover_resources,
)
from .response import GenericResponse
from .retry import RetryPolicy

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=Entity)


def _require_resource_identity(resource: T, resource_uri: str) -> T:
    """Reject a fetched collection member that cannot identify itself."""
    odata_id = resource.odata_id
    resource_id = resource.id
    has_odata_id = isinstance(odata_id, str) and bool(odata_id.strip())
    has_id = resource_id is not None and (
        not isinstance(resource_id, str) or bool(resource_id.strip())
    )
    if not has_odata_id and not has_id:
        raise RedfishMissingAttributeError(
            "@odata.id or Id", type(resource).__name__, resource_uri
        )
    return resource


@dataclass(frozen=True)
class CollectionFailure:
    """A page or member that could not be retrieved in best-effort mode."""

    stage: Literal["page", "member"]
    resource: str
    error: RedfishException


class CollectionResult(list, Generic[T]):
    """List-compatible collection result with structured partial diagnostics."""

    def __init__(
        self,
        members: Optional[List[T]] = None,
        failures: Optional[List[CollectionFailure]] = None,
    ) -> None:
        super().__init__(members or [])
        self.failures = failures or []

    @property
    def is_partial(self) -> bool:
        """Return whether one or more pages or members could not be retrieved."""
        return bool(self.failures)


class RedfishClient:
    """
    Top-level Redfish Client.

    Aggregates all service managers and provides the main entry point
    for interacting with a BMC via the Redfish protocol.

    All operations are accessible directly via ``client.get_xxx()`` /
    ``client.xxx()`` style methods.  The underlying service managers
    are private implementation details and should not be accessed
    directly.
    """

    def __init__(
        self,
        host: str,
        username: str,
        password: str,
        verify_ssl: bool = False,
        proxy: Optional[str] = None,
        connect_timeout: int = 10,
        read_timeout: int = 30,
        scheme: str = "https",
        retry_5xx: int = 0,
        retry_on_read_timeout: bool = False,
        retry_backoff: float = 1.0,
        strict_collection_errors: bool = False,
        allow_insecure_http_auth: Optional[bool] = None,
        auth_mode: AuthenticationMode | str = AuthenticationMode.BASIC,
        session_key: Optional[str] = None,
        session_location: Optional[str] = None,
        oem_providers: Optional[OemProviderRegistry] = None,
        oem_vendor: Optional[str] = None,
        suppress_insecure_warnings: bool = True,
        session: Optional[requests.Session] = None,
        ca_bundle: Optional[CaBundle] = None,
        external_session: Optional[requests.Session] = None,
        service_root: str = DEFAULT_SERVICE_ROOT,
    ):
        """
        Initialize the Redfish Client.

        Args:
            host: BMC IP address or hostname (e.g., ``os.environ["BMC_IP"]``)
            username: BMC username (e.g., ``os.environ["BMC_USERNAME"]``)
            password: BMC password (e.g., ``os.environ["BMC_PASSWORD"]``)
            verify_ssl: Whether to verify SSL certificates. The legacy False
                default is preserved for compatibility but deprecated.
            proxy: Optional HTTP/HTTPS proxy URL.
                   Example: "http://127.0.0.1:8080" (matches Java's proxy config)
            connect_timeout: TCP connection timeout in seconds (default 10)
            read_timeout: HTTP response read timeout in seconds (default 30)
            scheme: URL scheme — "https" (default) or "http"
            retry_5xx: Extra retries for GET/HEAD requests that receive a
                configured server-error response (default 0 — no retry).
                Writes remain single-shot unless their operation explicitly
                declares an idempotent retry policy.
            retry_on_read_timeout: When True, retry GET/HEAD read timeouts
                within the same retry bound (default False). Writes remain
                single-shot unless explicitly declared idempotent.
            retry_backoff: Base seconds between retries (linear back-off:
                attempt ``n`` sleeps ``retry_backoff * n``). Default 1.0s.
            strict_collection_errors: Raise the original SDK exception when a
                collection member or continuation page fails. The default is
                best-effort expansion with failures attached to the returned
                list-compatible ``CollectionResult``.
            allow_insecure_http_auth: Control credentials over HTTP. Omitting
                this preserves the legacy behavior with a deprecation warning;
                False enforces HTTPS.
            auth_mode: Initial authentication mode. Use
                :class:`AuthenticationMode`; legacy string values remain
                accepted for compatibility.
            session_key: Optional existing Redfish session token.
            session_location: Optional URI for the existing session resource.
            oem_providers: Client-scoped optional provider discovery/registrations.
            oem_vendor: Explicit vendor key for OEM dispatch, including new vendors.
            suppress_insecure_warnings: Hide this BMC hostname's unverified HTTPS
                warning when verify_ssl=False (default True). Set False to show
                it. Warning filters are process-wide per hostname and do not
                affect certificate verification or other diagnostics.
            session: Optional caller-owned Requests session for BMC traffic.
                Its adapters support custom SSLContext, pooling, tracing and retry
                policies. Credentials remain SDK-managed per request. The SDK
                never closes or overwrites a supplied transport's configuration.
                Default authentication headers and session.auth are rejected.
            ca_bundle: CA bundle file or hashed CA directory path. Takes precedence
                over verify_ssl and the supplied session's verification policy.
                Otherwise verify_ssl=True enables verification, while the legacy
                False default preserves a supplied session.verify value. Configure
                session.verify=False explicitly for an unverified supplied session.
            external_session: Optional distinct caller-owned session for external
                artifact downloads. Its verification policy is inherited unless
                ca_bundle or verify_ssl=True overrides it. BMC adapters, cookies
                and client certificates are not copied to external origins.
                Injected transports disable automatic redirects; generic request
                supports explicit same-origin following. Custom adapters control
                their own retries. Avoid concurrent mutation/use of supplied
                sessions outside the client.
            service_root: Service-root path, default /redfish/v1/. Bare request
                paths resolve beneath custom roots. The default retains legacy
                origin-relative requests; absolute same-origin paths are preserved.
        """
        if oem_providers is not None and not isinstance(oem_providers, OemProviderRegistry):
            raise RedfishValidationError("oem_providers must be an OemProviderRegistry")
        if oem_vendor is not None and (not isinstance(oem_vendor, str) or not oem_vendor.strip()):
            raise RedfishValidationError("oem_vendor must be a non-empty string")
        self.oem_providers = oem_providers if oem_providers is not None else OemProviderRegistry()
        self.oem_vendor = oem_vendor.strip().lower() if oem_vendor is not None else None
        self._http_client = RedfishHttpClient(
            host=host,
            username=username,
            password=password,
            verify_ssl=verify_ssl,
            proxy=proxy,
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            scheme=scheme,
            retry_5xx=retry_5xx,
            retry_on_read_timeout=retry_on_read_timeout,
            retry_backoff=retry_backoff,
            allow_insecure_http_auth=allow_insecure_http_auth,
            auth_mode=auth_mode,
            session_key=session_key,
            session_location=session_location,
            suppress_insecure_warnings=suppress_insecure_warnings,
            session=session,
            ca_bundle=ca_bundle,
            external_session=external_session,
            service_root=service_root,
        )

        # Root service cache
        self._root_cache: Optional[RootService] = None
        self.strict_collection_errors = bool(strict_collection_errors)

        logger.info("RedfishClient initialized for host: %s", host)

    # ------------------------------------------------------------------
    # Private manager accessors (lazy-loaded via cached_property)
    # ------------------------------------------------------------------

    @cached_property
    def _systems(self):
        from .managers.systems import SystemsManager
        return SystemsManager(self)

    @cached_property
    def _system_resources(self):
        from .managers.system_resources import SystemResourcesManager
        return SystemResourcesManager(self)

    @cached_property
    def _cooling(self):
        from .managers.cooling import CoolingManager
        return CoolingManager(self)

    @cached_property
    def _fabric(self):
        from .managers.fabric import FabricManager
        return FabricManager(self)

    def get_processor_ports(
        self,
        processor_id: Optional[str] = None,
        system_id: Optional[str] = None,
    ) -> List[Port]:
        """List Ports advertised by one processor or all processors."""
        return self._fabric.processor_ports(processor_id, system_id)

    def get_ports(self, owner_odata_id: str) -> List[Port]:
        """List standard Ports through a resource's advertised Ports link."""
        return self._fabric.ports(owner_odata_id)

    def get_port(self, identifier: str, owner_odata_id: str) -> Port:
        """Select a standard Port by Id or advertised member URI."""
        return self._fabric.port(identifier, owner_odata_id)

    def get_connected_pcie_ports(
        self, pcie_device_id: str, chassis_id: Optional[str] = None
    ) -> List[Port]:
        """Follow a PCIeDevice's advertised ConnectedPCIePorts links."""
        return self._fabric.connected_pcie_ports(pcie_device_id, chassis_id)

    def get_port_metrics(
        self,
        port_id: Optional[str] = None,
        processor_id: Optional[str] = None,
        pcie_device_id: Optional[str] = None,
        system_id: Optional[str] = None,
        chassis_id: Optional[str] = None,
        owner_odata_id: Optional[str] = None,
    ) -> PortMetrics:
        """Get metrics advertised by a selected standard Port."""
        return self._fabric.port_metrics(
            port_id,
            processor_id,
            pcie_device_id,
            system_id,
            chassis_id,
            owner_odata_id,
        )

    def reset_port_transceivers(
        self, port_id: str, owner_odata_id: str
    ) -> RedfishResponse:
        """Invoke a selected Port's advertised ResetTransceivers action."""
        return self._fabric.reset_transceivers(port_id, owner_odata_id)

    def get_cxl_logical_devices(
        self, pcie_device_id: str, chassis_id: Optional[str] = None
    ) -> List[CXLLogicalDevice]:
        """List CXL logical devices advertised by a PCIeDevice."""
        return self._fabric.cxl_logical_devices(pcie_device_id, chassis_id)

    def get_port_cxl_logical_devices(
        self,
        port_id: Optional[str] = None,
        processor_id: Optional[str] = None,
        pcie_device_id: Optional[str] = None,
        system_id: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> List[CXLLogicalDevice]:
        """Follow CXLLogicalDevices links advertised by a selected Port."""
        return self._fabric.port_cxl_logical_devices(
            port_id, processor_id, pcie_device_id, system_id, chassis_id
        )

    def get_cooling_units(self, chassis_id: Optional[str] = None) -> List[CoolingUnit]:
        """List cooling equipment advertised by the selected chassis."""
        return self._cooling.cooling_units(chassis_id)

    def get_coolant_connectors(
        self,
        cooling_unit_id: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> List[CoolantConnector]:
        """List advertised coolant connectors without deriving resource paths."""
        return self._cooling.coolant_connectors(cooling_unit_id, chassis_id)

    def get_sensors(self, chassis_id: Optional[str] = None) -> List[Sensor]:
        """List generic sensors advertised by the selected chassis."""
        return self._cooling.sensors(chassis_id)

    def get_sensor(self, identifier: str, chassis_id: Optional[str] = None) -> Sensor:
        """Select an advertised sensor by Id or full URI."""
        return self._cooling.sensor(identifier, chassis_id)

    def get_environment_metrics(
        self,
        cooling_unit_id: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> EnvironmentMetrics:
        """Get metrics advertised by a chassis or selected cooling unit."""
        return self._cooling.environment_metrics(cooling_unit_id, chassis_id)

    def get_secure_boot(self, system_id: Optional[str] = None) -> SecureBoot:
        """Get optional SecureBoot information through the advertised system link."""
        return self._system_resources.secure_boot(system_id)

    def update_secure_boot(self, enabled: bool, system_id: Optional[str] = None) -> RedfishResponse:
        """Update SecureBootEnable using the resource ETag."""
        return self._system_resources.update_secure_boot(enabled, system_id)

    def reset_secure_boot_keys(self, reset_keys_type: str, system_id: Optional[str] = None) -> RedfishResponse:
        """Invoke the advertised ResetKeys target with supported ResetKeysType values."""
        return self._system_resources.reset_secure_boot_keys(reset_keys_type, system_id)

    def get_network_interfaces(self, system_id: Optional[str] = None) -> List[NetworkInterface]:
        """Enumerate advertised system NetworkInterfaces."""
        return self._system_resources.network_interfaces(system_id)

    def get_network_ports(
        self, network_interface_id: Optional[str] = None, system_id: Optional[str] = None
    ) -> List[NetworkPort]:
        """Read NetworkPorts from one interface or all interfaces that advertise them."""
        return self._system_resources.network_ports(network_interface_id, system_id)

    def get_network_port(
        self, identifier: str, network_interface_id: Optional[str] = None, system_id: Optional[str] = None
    ) -> NetworkPort:
        """Select a NetworkPort by Id or full advertised URI."""
        from .managers.system_resources import select_member
        return select_member(self.get_network_ports(network_interface_id, system_id), identifier)

    def get_memory_domains(self, system_id: Optional[str] = None) -> List[MemoryDomain]:
        """Enumerate advertised system MemoryDomains."""
        return self._system_resources.memory_domains(system_id)

    def get_memory_domain(self, identifier: str, system_id: Optional[str] = None) -> MemoryDomain:
        """Select a MemoryDomain by Id or full advertised URI."""
        from .managers.system_resources import select_member
        return select_member(self.get_memory_domains(system_id), identifier)

    def get_memory_chunks(
        self, memory_domain_id: Optional[str] = None, system_id: Optional[str] = None
    ) -> List[MemoryChunks]:
        """Read MemoryChunks from one domain or all domains that advertise them."""
        return self._system_resources.memory_chunks(memory_domain_id, system_id)

    def get_memory_chunk(
        self, identifier: str, memory_domain_id: Optional[str] = None, system_id: Optional[str] = None
    ) -> MemoryChunks:
        """Select a MemoryChunks resource by Id or full advertised URI."""
        from .managers.system_resources import select_member
        return select_member(self.get_memory_chunks(memory_domain_id, system_id), identifier)

    def get_memory_metrics(self, memory_id: Optional[str] = None, system_id: Optional[str] = None) -> MemoryMetrics:
        """Get a selected DIMM's advertised Metrics; auto-select only a sole DIMM."""
        return self._system_resources.memory_metrics(memory_id, system_id)

    @cached_property
    def _chassis(self):
        from .managers.chassis import ChassisManager
        return ChassisManager(self)

    @cached_property
    def _managers(self):
        from .managers.managers import ManagersManager
        return ManagersManager(self)

    @cached_property
    def _accounts(self):
        from .managers.account import AccountServiceManager
        return AccountServiceManager(self)

    @cached_property
    def _sessions(self):
        from .managers.session import SessionServiceManager
        return SessionServiceManager(self)

    @cached_property
    def _events(self):
        from .managers.event import EventServiceManager
        return EventServiceManager(self)

    @cached_property
    def _updates(self):
        from .managers.update import UpdateServiceManager
        return UpdateServiceManager(self)

    def upload_sign_key(self, file_path: Union[str, Path]) -> FirmwareUpdateResponse:
        """Upload an AMI signing key using the advertised UploadSignKey action."""
        return self._updates.upload_sign_key(file_path)

    def upload_firmware_image(self, file_path: Union[str, Path]) -> FirmwareUpdateResponse:
        """Upload an AMI image using the advertised UploadFirmwareImage action."""
        return self._updates.upload_firmware_image(file_path)

    def upload_firmware_file(
        self, file_path: Union[str, Path], *, field_name: str = "UpdateFile",
        update_parameters: Optional[Union[UpdateParameters, Dict[str, Any]]] = None,
        oem_parameters: Optional[Dict[str, Any]] = None,
    ) -> FirmwareUpdateResponse:
        """Upload through the advertised push URI; HttpPushUri file names may vary by vendor."""
        return self._updates.upload_firmware_file(
            file_path, field_name=field_name, update_parameters=update_parameters,
            oem_parameters=oem_parameters,
        )

    def bmc_firmware_update(
        self, flash_type: str = "FULLFwUpdate", upload_selector: Optional[str] = None
    ) -> FirmwareUpdateResponse:
        """Start an advertised AMI BMC firmware action; completion may restart the BMC."""
        return self._updates.bmc_firmware_update(flash_type, upload_selector)

    def build_update_parameters(
        self,
        *,
        targets: Optional[List[str]] = None,
        exclude_targets: Optional[List[str]] = None,
        force_update: Optional[bool] = None,
        stage: Optional[bool] = None,
        local_image: Optional[bool] = None,
        oem: Optional[Dict[str, Any]] = None,
    ) -> UpdateParameters:
        """Build typed parameters validated against advertised capabilities."""
        return self._updates.build_update_parameters(
            targets=targets,
            exclude_targets=exclude_targets,
            force_update=force_update,
            stage=stage,
            local_image=local_image,
            oem=oem,
        )

    def standard_simple_update(
        self,
        image_uri: str,
        transfer_protocol: str = "HTTP",
        *,
        parameters: Optional[UpdateParameters] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> FirmwareUpdateResponse:
        """Invoke the advertised standard SimpleUpdate action."""
        return self._updates.standard_simple_update(
            image_uri,
            transfer_protocol,
            parameters=parameters,
            username=username,
            password=password,
        )

    def stage_update(
        self,
        image_uri: str,
        targets: List[str],
        transfer_protocol: Optional[str] = None,
        *,
        force_update: Optional[bool] = None,
        username: Optional[str] = None,
        password: Optional[str] = None,
    ) -> FirmwareUpdateResponse:
        """Stage an image on advertised targets for later activation."""
        return self._updates.stage_update(
            image_uri,
            targets,
            transfer_protocol,
            force_update=force_update,
            username=username,
            password=password,
        )

    def activate_software(self, targets: List[Union[str, Link]]) -> FirmwareUpdateResponse:
        """Activate staged software images through UpdateService."""
        return self._updates.activate_software(targets)

    @cached_property
    def _registries(self):
        from .managers.registries import RegistriesManager
        return RegistriesManager(self)

    @cached_property
    def _attribute_registries(self):
        from .managers.attribute_registries import AttributeRegistriesManager
        return AttributeRegistriesManager(self)

    @cached_property
    def _tasks(self):
        from .managers.task import TaskServiceManager
        return TaskServiceManager(self)

    @cached_property
    def _resource_aliases(self):
        from .managers.resource_alias import ResourceAliasManager
        return ResourceAliasManager(self)

    @cached_property
    def _composition(self):
        from .managers.composition import CompositionServiceManager
        return CompositionServiceManager(self)

    def get_composition_service(self) -> CompositionService:
        """Get the optional CompositionService through its advertised root link."""
        return self._composition.get()

    def get_resource_blocks(self) -> List[ResourceBlock]:
        """Enumerate advertised composition resource blocks."""
        return self._composition.blocks()

    def get_resource_block(self, identifier: str) -> ResourceBlock:
        """Select a resource block by Id or advertised @odata.id."""
        return self._composition.member(self._composition.blocks(), identifier)

    def get_resource_zones(self) -> List[ResourceZone]:
        """Enumerate Zone resources advertised by CompositionService."""
        return self._composition.zones()

    def get_resource_zone(self, identifier: str) -> ResourceZone:
        """Select a resource zone by Id or advertised @odata.id."""
        return self._composition.member(self._composition.zones(), identifier)

    @cached_property
    def _policy_service(self):
        from .managers.policy import PolicyServiceManager
        return PolicyServiceManager(self)

    def get_policy_service(self) -> PolicyService:
        """Get the optional PolicyService through its advertised root link."""
        return self._policy_service.service()

    def get_policies(self) -> List[Policy]:
        """List policies through the advertised Policies collection."""
        return self._policy_service.policies()

    def get_policy(self, identifier: str) -> Policy:
        """Select a policy by Id or advertised member URI."""
        return self._policy_service.policy(identifier)

    def create_policy(
        self,
        policy_id: str,
        name: str,
        trigger_condition: PolicyCondition,
        responses: List[PolicyResponse],
        *,
        enabled: Optional[bool] = None,
        oem: Optional[Dict[str, Any]] = None,
    ) -> Policy:
        """Create a policy after validating advertised capabilities."""
        return self._policy_service.create(
            policy_id,
            name,
            trigger_condition,
            responses,
            enabled=enabled,
            oem=oem,
        )

    def update_policy(
        self,
        identifier: str,
        *,
        trigger_condition: Optional[PolicyCondition] = None,
        responses: Optional[List[PolicyResponse]] = None,
        enabled: Optional[bool] = None,
        oem: Optional[Dict[str, Any]] = None,
    ) -> Policy:
        """Update writable fields on a client-defined policy using its ETag."""
        return self._policy_service.update(
            identifier,
            trigger_condition=trigger_condition,
            responses=responses,
            enabled=enabled,
            oem=oem,
        )

    def enable_policy(self, identifier: str) -> Policy:
        """Enable a policy using an ETag-protected PATCH."""
        return self._policy_service.enable(identifier)

    def disable_policy(self, identifier: str) -> Policy:
        """Disable a policy using an ETag-protected PATCH."""
        return self._policy_service.disable(identifier)

    def delete_policy(self, identifier: str) -> str:
        """Delete a client-defined policy using its advertised URI and ETag."""
        return self._policy_service.delete(identifier)

    @cached_property
    def _telemetry(self):
        from .managers.telemetry import TelemetryServiceManager
        return TelemetryServiceManager(self)

    def get_telemetry_service(self) -> TelemetryService:
        """Get the optional TelemetryService through its Service Root link."""
        return self._telemetry.get()

    def get_metric_definitions(self) -> List[MetricDefinition]:
        """Enumerate advertised metric definition members."""
        return self._telemetry.definitions()

    def get_metric_definition(self, identifier: str) -> MetricDefinition:
        """Select a metric definition by Id or advertised @odata.id."""
        return self._telemetry.member(self._telemetry.definitions(), identifier)

    def get_metric_report_definitions(self) -> List[MetricReportDefinition]:
        """Enumerate advertised metric report definitions."""
        return self._telemetry.report_definitions()

    def get_metric_report_definition(self, identifier: str) -> MetricReportDefinition:
        """Select a metric report definition by Id or advertised @odata.id."""
        return self._telemetry.member(self._telemetry.report_definitions(), identifier)

    def get_metric_reports(self) -> List[MetricReport]:
        """Enumerate advertised metric reports and their typed metric values."""
        return self._telemetry.reports()

    def get_metric_report(self, identifier: str) -> MetricReport:
        """Select a metric report by Id or advertised @odata.id."""
        return self._telemetry.member(self._telemetry.reports(), identifier)

    def get_telemetry_triggers(self) -> List[Triggers]:
        """Enumerate advertised telemetry triggers."""
        return self._telemetry.triggers()

    def get_telemetry_trigger(self, identifier: str) -> Triggers:
        """Select a telemetry trigger by Id or advertised @odata.id."""
        return self._telemetry.member(self._telemetry.triggers(), identifier)

    def get_metric_report_log(self) -> Log:
        """Get the advertised telemetry LogService/MetricReportLog."""
        return self._telemetry.log()

    def get_metric_report_log_entries(self) -> List[LogEntry]:
        """Read telemetry log entries through their advertised collection link."""
        return self._telemetry.log_entries()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @property
    def host(self) -> str:
        """Return the configured BMC host."""
        return self._http_client.host

    @property
    def service_root(self) -> str:
        """Return the normalized configured service-root path."""
        return self._http_client.service_root

    def root(self):
        """
        Get the Redfish root service document.
        Returns the raw RootService resource with all top-level links.
        """
        return self._get_root()

    def close(self) -> None:
        """Release managers and SDK-owned transports; leave supplied sessions open."""
        for attribute in list(self.__dict__):
            if isinstance(getattr(type(self), attribute, None), cached_property):
                self.__dict__.pop(attribute, None)
        self._http_client.close()
        logger.info("RedfishClient closed for host: %s", self._http_client.host)

    def __enter__(self) -> RedfishClient:
        return self

    def __exit__(self, *args) -> None:
        self.close()

    def __repr__(self) -> str:
        return f"RedfishClient(host={self._http_client.host!r})"

    # ------------------------------------------------------------------
    # Core methods (absorbed from RootServiceManager)
    # ------------------------------------------------------------------

    def _get_root(self) -> RootService:
        """
        Fetch the Redfish root service document.
        Endpoint: GET /redfish/v1/
        """
        return self._http_client.get(self.service_root, RootService)

    def _collection_path(self, link: str, current_page: str) -> str:
        """Resolve a collection link and reject cross-origin destinations."""
        base_url = f"{self._http_client.scheme}://{self._http_client.host}/"
        current_url = self._http_client._resolve_url(current_page)
        resolved = urlsplit(urljoin(current_url, link))
        origin = urlsplit(base_url)

        def effective_port(parts) -> Optional[int]:
            if parts.port is not None:
                return parts.port
            return 443 if parts.scheme.lower() == "https" else 80

        try:
            same_origin = (
                resolved.scheme.lower() == origin.scheme.lower()
                and (resolved.hostname or "").lower()
                == (origin.hostname or "").lower()
                and effective_port(resolved) == effective_port(origin)
                and resolved.username is None
                and resolved.password is None
            )
        except ValueError as exc:
            raise RedfishValidationError("Invalid Redfish collection link") from exc
        if not same_origin:
            raise RedfishValidationError(
                "Refusing cross-origin Redfish collection link"
            )
        return urlunsplit(("", "", resolved.path or "/", resolved.query, ""))

    def _get_collection(
        self, odata_id: str, model_class: Type[T]
    ) -> CollectionResult[T]:
        """
        Generic collection fetcher.

        1. Fetches the collection index (Members list with @odata.id links)
        2. Individually fetches each member to get full details
        3. Returns a list of fully populated model instances

        Args:
            odata_id: The @odata.id of the collection resource
            model_class: The pydantic model class for collection members

        Returns:
            A list-compatible result. In best-effort mode, inspect
            ``result.is_partial`` and ``result.failures`` to distinguish a
            partial retrieval from an empty collection.
        """
        from pydantic import TypeAdapter

        collection_type = Collection[model_class]
        try:
            adapter = TypeAdapter(collection_type)
        except Exception:
            adapter = None

        failures: List[CollectionFailure] = []
        expanded_members: List[T] = []
        visited_pages = set()
        visited_members = set()
        saw_member_link = False
        page_path = self._collection_path(odata_id, self.service_root)
        first_page = True

        def handle_failure(
            stage: Literal["page", "member"],
            resource: str,
            error: RedfishException,
        ) -> None:
            if self.strict_collection_errors:
                raise error
            failures.append(CollectionFailure(stage, resource, error))
            logger.warning(
                "Failed to fetch collection %s %s: %s, skipping",
                stage,
                resource,
                error,
            )

        while page_path:
            if page_path in visited_pages:
                handle_failure(
                    "page",
                    page_path,
                    RedfishValidationError("Collection paging loop detected"),
                )
                break
            visited_pages.add(page_path)

            try:
                raw = self._http_client.get_raw(page_path)
            except RedfishException as exc:
                if first_page and not self.strict_collection_errors:
                    raise
                handle_failure("page", page_path, exc)
                break
            first_page = False

            if adapter is not None:
                collection = adapter.validate_python(
                    raw, context={"resource_uri": page_path}
                )
                members = collection.members or []
                next_link = collection.members_next_link
            else:
                members = [
                    Link.model_validate(member)
                    for member in raw.get("Members", [])
                ]
                next_link = raw.get("Members@odata.nextLink")

            for member in members:
                if not member.odata_id:
                    continue
                saw_member_link = True
                try:
                    member_path = self._collection_path(
                        member.odata_id, page_path
                    )
                except RedfishException as exc:
                    handle_failure("member", member.odata_id, exc)
                    continue
                if member_path in visited_members:
                    continue
                visited_members.add(member_path)
                try:
                    expanded_members.append(
                        _require_resource_identity(
                            self._http_client.get(member_path, model_class),
                            member_path,
                        )
                    )
                except RedfishException as exc:
                    handle_failure("member", member_path, exc)

            if not next_link:
                break
            try:
                page_path = self._collection_path(next_link, page_path)
            except RedfishException as exc:
                handle_failure("page", next_link, exc)
                break

        if not saw_member_link and not failures:
            logger.warning("Collection %s has no members", odata_id)
        return CollectionResult(expanded_members, failures)

    def _get_list(self, links: List[Link], model_class: Type[T]) -> List[T]:
        """
        Fetch a list of resources from a list of Link objects.
        Skips items that fail to fetch (logs warning and continues).
        """
        results = []
        for link in links:
            if not link.odata_id:
                continue
            try:
                item = _require_resource_identity(
                    self._http_client.get(link.odata_id, model_class),
                    link.odata_id,
                )
                if item is not None:
                    results.append(item)
            except RedfishException as exc:
                logger.warning("Failed to fetch %s: %s, skipping", link.odata_id, exc)
        return results

    # ------------------------------------------------------------------
    # Cached service accessors (absorbed from RootServiceManager)
    # ------------------------------------------------------------------

    def _get_session_service(self) -> SessionService:
        """Get the SessionService resource."""
        root = self._get_root()
        return self._http_client.get(root.session_service.odata_id, SessionService)

    def _get_account_service(self) -> AccountService:
        """Get the AccountService resource."""
        root = self._get_root()
        return self._http_client.get(root.account_service.odata_id, AccountService)

    def _get_chassis_collection(self) -> List[Chassis]:
        """
        Get the Chassis collection.
        """
        root = self._get_root()
        return self._get_collection(root.chassis.odata_id, Chassis)

    def _get_chassis_collection_odata_id(self) -> str:
        """Get the Chassis collection @odata.id from the root service."""
        root = self._get_root()
        return root.chassis.odata_id or self.service_root + "Chassis"

    def _get_event_service(self) -> EventService:
        """Get the EventService resource."""
        root = self._get_root()
        return self._http_client.get(root.event_service.odata_id, EventService)

    def _get_managers_collection(self) -> List[Manager]:
        """Get the Managers collection."""
        root = self._get_root()
        return self._get_collection(root.managers.odata_id, Manager)

    def _get_managers_collection_odata_id(self) -> str:
        """Get the Managers collection @odata.id from the root service."""
        root = self._get_root()
        return root.managers.odata_id

    def _get_registries_collection(self) -> List[Registry]:
        """Get the Registries collection."""
        root = self._get_root()
        return self._get_collection(root.registries.odata_id, Registry)

    def _get_registries_collection_odata_id(self) -> str:
        """Get the Registries collection @odata.id from the root service."""
        root = self._get_root()
        return root.registries.odata_id

    def _get_systems_collection(self) -> List[System]:
        """Get the Systems collection."""
        root = self._get_root()
        return self._get_collection(root.systems.odata_id, System)

    def _get_systems_collection_odata_id(self) -> str:
        """Get the Systems collection @odata.id from the root service."""
        root = self._get_root()
        return root.systems.odata_id

    def _get_task_service(self) -> TaskService:
        """
        Get the TaskService resource.

        Prefers the standard ``TaskService`` root link (present on every
        DMTF-conformant BMC we've seen). Falls back to the non-standard
        ``Tasks`` link some SDK-internal models also expose, and finally to
        the well-known path so a very stripped-down BMC still works.
        """
        root = self._get_root()
        link = getattr(root, "task_service", None) or getattr(root, "tasks", None)
        odata_id = getattr(link, "odata_id", None) if link is not None else None
        if not odata_id:
            odata_id = self.service_root + "TaskService"
        return self._http_client.get(odata_id, TaskService)

    def _get_update_service(self) -> UpdateService:
        """Get the UpdateService resource."""
        root = self._get_root()
        return self._http_client.get(root.update_service.odata_id, UpdateService)

    # ==================================================================
    # Component query methods — Systems side
    # ==================================================================

    def get_system(self, system_id: Optional[str] = None) -> System:
        """
        Get a single system (physical server) resource.

        If system_id is None and there is exactly one system, returns it
        automatically. If there are multiple systems and no ID is specified,
        raises an exception.

        Args:
            system_id: System ID (e.g., "1"). Auto-selected if only one system exists.

        Returns:
            System object with manufacturer, model, serial_number, power_state, etc.

        Raises:
            RedfishException: If system not found or multiple systems exist without ID
        """
        return self._systems.get(system_id)

    def get_systems(self) -> List[System]:
        """
        Get all system (physical server) resources.

        Returns:
            List of System objects
        """
        return self._get_systems_collection()

    def get_processors(self, system_id: Optional[str] = None) -> List[Processor]:
        """
        Get the list of processors (CPUs) for a system.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Processor objects
        """
        return self._systems.processors(system_id)

    def get_processor(self, processor_id: str, system_id: Optional[str] = None) -> Processor:
        """
        Get a single processor (CPU) by ID.

        Args:
            processor_id: Advertised Processor Id or ``@odata.id``.
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            Processor resource
        """
        from .managers.system_resources import select_member

        return select_member(self.get_processors(system_id), processor_id)

    def get_memory(self, system_id: Optional[str] = None) -> List[Memory]:
        """
        Get the list of memory modules (DIMMs) for a system.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Memory objects
        """
        return self._systems.memory(system_id)

    def get_memory_device(self, memory_id: str, system_id: Optional[str] = None) -> Memory:
        """
        Get a single memory module (DIMM) by ID.

        Args:
            memory_id: Advertised Memory Id or ``@odata.id``.
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            Memory resource
        """
        from .managers.system_resources import select_member

        return select_member(self.get_memory(system_id), memory_id)

    def get_storages(self, system_id: Optional[str] = None) -> List:
        """
        Get the list of storage controllers for a system.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Storage objects
        """
        return self._systems.storages(system_id)

    def get_volumes(self, storage_id: str, system_id: Optional[str] = None) -> List:
        """
        Get the list of volumes for a given storage controller.

        Args:
            storage_id: Storage controller ID
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Volume objects
        """
        return self._systems.volumes(storage_id, system_id)

    def get_gpus(self, system_id: Optional[str] = None) -> List:
        """
        Get GPU information for a system.

        Uses multi-vendor fallback strategy:
        1. Try GraphicsControllers (standard path)
        2. Fall back to Chassis PCIeDevices filtered by GPU name
        3. Fall back to System.Links.PCIeDevices

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Gpu objects
        """
        return self._systems.gpus(system_id)

    def get_bios(self, system_id: Optional[str] = None) -> Bios:
        """
        Get BIOS information for a system.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            Bios resource
        """
        return self._systems.bios(system_id)

    def get_bios_settings(self, system_id: Optional[str] = None) -> Bios:
        """Read pending BIOS settings; get_bios continues to read active values."""
        return self._systems.bios_settings(system_id)

    def update_bios(
        self, attributes: Dict[str, Any], system_id: Optional[str] = None, *,
        apply_time: Optional[ApplyTime] = None,
        maintenance_window: Optional[MaintenanceWindow] = None,
    ) -> RedfishResponse:
        """Update the advertised BIOS SettingsObject using its current ETag.

        Explicit apply times require advertised support. Maintenance-window
        modes require a MaintenanceWindow with a timezone-qualified timestamp.
        Immediate/window modes can cause server-side resets. Omitting apply_time
        preserves server-defined scheduling, which callers should inspect before
        updating. No automatic client reset is sent.
        A missing current ETag or unsupported schedule fails before PATCH.
        """
        return self._systems.update_bios(
            attributes, system_id, apply_time=apply_time, maintenance_window=maintenance_window,
        )

    def get_system_log_services(self, system_id: Optional[str] = None) -> List[Log]:
        """
        Get the list of log services for a system.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of Log objects
        """
        return self._systems.log_services(system_id)

    def get_system_log_entries(
        self,
        log_id: Optional[str] = None,
        system_id: Optional[str] = None,
    ) -> List[LogEntry]:
        """
        Get log entries for a system log service.

        Args:
            log_id: Log service ID (e.g., "Log1", "Sel"). Optional
                — when omitted and there is exactly one log service,
                it is auto-selected.
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            List of LogEntry objects (uses ``?$expand=.($levels=1)`` to
            inline members in one HTTP round trip when supported).
        """
        return self._systems.log_entries(log_id, system_id)

    # ------------------------------------------------------------------
    # Log service single resource + ClearLog action
    # ------------------------------------------------------------------

    def get_system_log_service(
        self,
        log_id: Optional[str] = None,
        system_id: Optional[str] = None,
    ) -> Log:
        """
        Get a single LogService resource (includes Actions block such as
        ``#LogService.ClearLog``).

        Differs from :meth:`get_system_log_services` which returns the
        collection members and may omit Actions on some BMCs.

        ``log_id`` is optional (auto-selected when there is exactly one
        log service) and the per-service URL is discovered from the
        LogServices collection rather than built by string concatenation.
        """
        return self._systems.log_service(log_id, system_id)

    def clear_system_log(
        self,
        log_id: Optional[str] = None,
        system_id: Optional[str] = None,
    ) -> None:
        """
        Invoke ``#LogService.ClearLog`` on a system log service.

        Raises :class:`RedfishValidationError` if the BMC does not advertise
        the ClearLog action.
        """
        return self._systems.clear_system_log(log_id, system_id)

    def download_system_log(
        self,
        log_id: Optional[str] = None,
        system_id: Optional[str] = None,
        output_path: Optional[str] = None,
        *,
        content: Optional[str] = None,
        export_type: Optional[str] = None,
    ) -> bytes | str:
        """
        Download a system log through the log service's download action
        (``#LogService.DownloadLog``, standard or OEM layout).

        Args:
            log_id: Log service ID (e.g. "SOL", "Sel"). Optional —
                auto-selected when there is exactly one log service.
            system_id: System ID. Auto-selected if only one system exists.
            output_path: When provided, write the body to this path and return
                the absolute file path; otherwise return the bytes.
            content: Optional destination for the BMC to write the log to;
                omit to stream the log over HTTPS.
            export_type: Export type for ``content``; defaults to ``URI``.

        Returns:
            The log bytes, or the absolute written path.
        """
        return self._systems.download_log(
            log_id, system_id, output_path, content=content, export_type=export_type
        )

    # ------------------------------------------------------------------
    # BootOptions collection
    # ------------------------------------------------------------------

    def get_boot_options(self, system_id: Optional[str] = None) -> List[BootOption]:
        """
        Get the BootOptions collection for a system (modern boot model).

        Returns an empty list when the system does not expose a BootOptions
        link (legacy ``BootSourceOverrideTarget`` only).
        """
        return self._systems.boot_options(system_id)

    def get_boot_option(self, option_id: str, system_id: Optional[str] = None) -> BootOption:
        """Get a single BootOption resource by ID."""
        return self._systems.boot_option(option_id, system_id)

    def set_boot_option_enabled(
        self,
        option_id: str,
        enabled: bool,
        system_id: Optional[str] = None,
    ) -> BootOption:
        """
        Toggle a BootOption's ``BootOptionEnabled`` flag via PATCH and
        return the re-read resource.
        """
        return self._systems.set_boot_option_enabled(option_id, enabled, system_id)

    def get_system_fru(self, system_id: Optional[str] = None) -> Optional[Fru]:
        """
        Get FRU (Field Replaceable Unit) information for a system.

        This is a vendor-specific extension. Returns None if not available.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            Fru object, or None if not available
        """
        return self._systems.fru_info(system_id)

    def get_pcie_device(self, odata_id: str):
        """
        Get a specific PCIe device by its @odata.id.

        Args:
            odata_id: The @odata.id of the PCIe device

        Returns:
            PCIeDevice resource
        """
        return self._systems.pcie_device(odata_id)

    def change_boot_source(
        self,
        target: str,
        system_id: Optional[str] = None,
        mode: str = "UEFI",
        enabled: str = "Once",
    ) -> SystemPatchSetting:
        """
        Change the boot source override target.

        Validates the target against the system's allowable values,
        then sends a PATCH request with the new boot settings.

        Args:
            target: Boot target (e.g., "Pxe", "Hdd", "Cd", "BiosSetup")
            system_id: System ID. Auto-selected if only one system exists.
            mode: Boot source override mode ("UEFI" or "Legacy")
            enabled: Override enable mode ("Once", "Continuous", "Disabled")

        Returns:
            Updated SystemPatchSetting

        Raises:
            RedfishValidationError: If target is not in allowable values
        """
        return self._systems.change_boot_source(target, system_id, mode, enabled)

    def reset(
        self,
        reset_type: str,
        system_id: Optional[str] = None,
        skip_power_state_check: bool = False,
    ):
        """
        Perform a system reset (power on/off/restart).

        Validates that the requested reset type is compatible with the current
        power state before sending the request.

        Args:
            reset_type: Reset type string (e.g., "GracefulRestart", "ForceOff", "On")
            system_id: System ID. Auto-selected if only one system exists.
            skip_power_state_check: Skip power state compatibility check

        Returns:
            RedfishResponse

        Raises:
            RedfishValidationError: If reset_type is incompatible with current power state
        """
        return self._systems.reset(reset_type, system_id, skip_power_state_check)

    def graphical_console_get_one_time_url(
        self,
        console_type: Optional[str] = None,
        access_mode: Optional[str] = None,
        validity_period_seconds: Optional[int] = None,
        system_id: Optional[str] = None,
    ):
        """Request a standard ComputerSystem graphical-console one-time URL."""
        return self._systems.graphical_console_get_one_time_url(
            console_type, access_mode, validity_period_seconds, system_id
        )

    def graphical_console_set_one_time_password(
        self,
        console_type: Optional[str] = None,
        access_mode: Optional[str] = None,
        password: Optional[str] = None,
        validity_period_seconds: Optional[int] = None,
        system_id: Optional[str] = None,
    ):
        """Set or generate a standard graphical-console one-time password."""
        return self._systems.graphical_console_set_one_time_password(
            console_type, access_mode, password,
            validity_period_seconds, system_id,
        )

    def graphical_console_set_password(
        self,
        console_type: str,
        password: str,
        system_id: Optional[str] = None,
    ):
        """Set a standard ComputerSystem graphical-console password."""
        return self._systems.graphical_console_set_password(
            console_type, password, system_id
        )

    # ==================================================================
    # Component query methods — Chassis side
    # ==================================================================

    def get_chassis(self, chassis_id: Optional[str] = None) -> Chassis:
        """
        Get chassis (physical enclosure) information.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Chassis resource with manufacturer, model, serial number, etc.
        """
        return self._chassis.get(chassis_id)

    def get_drives(self, chassis_id: Optional[str] = None) -> List:
        """
        Get the list of physical drives (HDD/SSD/NVMe) in a chassis.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of Drive objects
        """
        return self._chassis.drives(chassis_id)

    # ------------------------------------------------------------------
    # Drive single-resource + Drive.Reset action
    # ------------------------------------------------------------------

    def get_drive(self, odata_id: str) -> Drive:
        """
        Get a single Drive resource directly by its ``@odata.id``.

        Useful when a Storage controller only exposes Link references and the
        caller needs the full Drive detail.
        """
        return self._systems.drive_by_odata_id(odata_id)

    def drive_reset(self, drive_odata_id: str, reset_type: str) -> None:
        """
        Invoke ``#Drive.Reset`` on a drive (NVMe power cycle, etc.).

        See :meth:`SystemsManager.drive_reset` for behaviour.
        """
        return self._systems.drive_reset(drive_odata_id, reset_type)

    # ------------------------------------------------------------------
    # IndicatorLED writes
    # ------------------------------------------------------------------

    def set_indicator_led(self, state: str, chassis_id: Optional[str] = None) -> str:
        """
        Set ``Chassis.IndicatorLED``. ``state`` must be one of
        ``Lit`` / ``Blinking`` / ``Off``.
        """
        return self._chassis.set_indicator_led(state, chassis_id)

    def set_drive_indicator_led(self, drive_odata_id: str, state: str) -> str:
        """
        Set drive identification through the deprecated string API.

        Legacy ``IndicatorLED`` drives remain supported. Modern-only drives
        translate ``Lit`` and ``Off`` to ``LocationIndicatorActive``.
        """
        return self._chassis.set_drive_indicator_led(drive_odata_id, state)

    def set_drive_location_indicator(
        self, drive_odata_id: str, active: bool
    ) -> bool:
        """Set drive identification using its advertised Redfish property."""
        return self._chassis.set_drive_location_indicator(drive_odata_id, active)

    def get_network_adapters(self, chassis_id: Optional[str] = None) -> List:
        """
        Get the list of network adapters (NICs) in a chassis.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of NetworkAdapter objects
        """
        return self._chassis.network_adapters(chassis_id)

    def get_pcie_devices(self, chassis_id: Optional[str] = None) -> List:
        """
        Get the list of PCIe devices in a chassis.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of PCIeDevice objects
        """
        return self._chassis.pcie_devices(chassis_id)

    def get_power(self, chassis_id: Optional[str] = None) -> Power:
        """
        Get power information (PSUs, power controls, voltages) for a chassis.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Power resource
        """
        return self._chassis.power(chassis_id)

    def get_power_subsystem(
        self, chassis_id: Optional[str] = None
    ) -> PowerSubsystem:
        """Get the modern PowerSubsystem through its advertised link."""
        return self._chassis.power_subsystem(chassis_id)

    def get_power_supply(
        self,
        identifier: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> PowerSupply:
        """Select a modern or legacy power supply by Id or URI."""
        return self._chassis.power_supply(identifier, chassis_id)

    def get_power_supply_metrics(
        self,
        identifier: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> PowerSupplyMetrics:
        """Get metrics advertised by a selected modern power supply."""
        return self._chassis.power_supply_metrics(identifier, chassis_id)

    def get_thermal(self, chassis_id: Optional[str] = None) -> Thermal:
        """
        Get thermal information (fans, temperatures) for a chassis.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Thermal resource
        """
        return self._chassis.thermal(chassis_id)

    def get_inlet_history_temperature(
        self, chassis_id: Optional[str] = None
    ) -> Optional[InletHistoryTemperature]:
        """
        Get air inlet historical temperature samples for a chassis.

        Wraps ``ChassisManager.inlet_history_temperature``. By default the
        advertised Thermal link is followed. AMI MegaRAC uses its dedicated
        OEM path when Thermal.Oem.Ami identifies the firmware, or when the
        client explicitly selects ``oem_vendor="ami"``. Custom OEM extractors
        can override resource placement without changing the return model.

        Returns ``None`` when no history URI is available or it returns 404;
        other errors (auth/network/parse) propagate.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            InletHistoryTemperature model, or None when not supported.
        """
        return self._chassis.inlet_history_temperature(chassis_id)

    def get_fru_service(self, chassis_id: Optional[str] = None) -> List[dict]:
        """
        Get FRU service data from the chassis OEM extension.

        This is a vendor-specific feature (e.g., Huawei/xFusion iBMC).

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of raw FRU service data dicts
        """
        return self._chassis.fru_service(chassis_id)

    # ==================================================================
    # Component query methods — Managers (BMC) side
    # ==================================================================

    def get_manager(self, manager_id: Optional[str] = None) -> Manager:
        """
        Get BMC manager information.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Manager resource with firmware_version, model, etc.
        """
        return self._managers.get(manager_id)

    def get_serial_interfaces(self, manager_id: Optional[str] = None) -> List[SerialInterface]:
        """List advertised Manager serial ports; IPMI SOL is optional."""
        return self._managers.serial_interfaces(manager_id)

    def get_serial_interface(
        self, identifier: Optional[str] = None, manager_id: Optional[str] = None
    ) -> SerialInterface:
        """Select a serial interface by Id/URI, or auto-select a sole member."""
        return self._managers.serial_interface(identifier, manager_id)

    def update_serial_interface(
        self, identifier: Optional[str] = None, manager_id: Optional[str] = None,
        *, interface_enabled: Optional[bool] = None, bit_rate: Optional[str] = None,
        data_bits: Optional[str] = None, stop_bits: Optional[str] = None,
        parity: Optional[str] = None, flow_control: Optional[str] = None,
    ) -> RedfishResponse:
        """PATCH supplied serial settings using advertised constraints and the resource ETag."""
        return self._managers.update_serial_interface(
            identifier, manager_id, interface_enabled=interface_enabled, bit_rate=bit_rate,
            data_bits=data_bits, stop_bits=stop_bits, parity=parity, flow_control=flow_control,
        )

    def get_manager_log_services(self, manager_id: Optional[str] = None) -> List[Log]:
        """
        Get the list of log services for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of Log objects
        """
        return self._managers.log_services(manager_id)

    def reset_manager(
        self, reset_type: str = "ForceRestart", manager_id: Optional[str] = None
    ) -> RedfishResponse:
        """Reset the BMC using its advertised Manager.Reset target and allowable values."""
        return self._managers.reset(reset_type, manager_id)

    def get_manager_log_service(
        self, log_id: Optional[str] = None, manager_id: Optional[str] = None
    ) -> Log:
        """Select a Manager LogService by advertised Id/URI, or a sole member."""
        return self._managers.log_service(log_id, manager_id)

    def clear_manager_log(
        self, log_id: Optional[str] = None, manager_id: Optional[str] = None
    ) -> None:
        """Clear a Manager log only when it advertises LogService.ClearLog."""
        self._managers.clear_log(log_id, manager_id)

    def download_manager_log(
        self,
        log_id: Optional[str] = None,
        manager_id: Optional[str] = None,
        output_path: Optional[str] = None,
        *,
        content: Optional[str] = None,
        export_type: Optional[str] = None,
    ) -> bytes | str:
        """
        Download a manager log through the log service's download action
        (``#LogService.DownloadLog``, standard or OEM layout).

        Args:
            log_id: Log service ID. Optional — auto-selected when there is
                exactly one log service.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            output_path: When provided, write the body to this path and return
                the absolute file path; otherwise return the bytes.
            content: Optional destination for the BMC to write the log to;
                omit to stream the log over HTTPS.
            export_type: Export type for ``content``; defaults to ``URI``.

        Returns:
            The log bytes, or the absolute written path.
        """
        return self._managers.download_log(
            log_id, manager_id, output_path, content=content, export_type=export_type
        )

    def get_manager_log_entries(
        self,
        log_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> List[LogEntry]:
        """
        Get log entries for a BMC manager log service.

        Args:
            log_id: Log service ID (e.g., "Sel", "OperateLog"). Optional
                — when omitted and there is exactly one log
                service, it is auto-selected.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of LogEntry objects (uses ``?$expand=.($levels=1)`` to
            inline members in one HTTP round trip when supported).
        """
        return self._managers.log_entries(log_id, manager_id)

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
        Trigger ``#LogService.CollectDiagnosticData`` to generate an
        out-of-band diagnostic log bundle.

        Automatically detects the server vendor and builds the vendor-specific
        request body; the action target is discovered dynamically from the
        LogService ``Actions`` block.

        Args:
            diagnostic_data_type: ``DiagnosticDataType`` value; ``None`` uses
                the vendor default (OEM when available, else ``Manager``).
            log_id: Log service ID. ``None`` auto-selects the sole service.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            oem_params: Optional dict shallow-merged into the request body.

        Returns:
            A :class:`Task` referencing the asynchronous collection.
        """
        return self._managers.collect_diagnostic_data(
            diagnostic_data_type, log_id, manager_id, oem_params
        )

    def download_diagnostic_data(
        self,
        task_or_entry,
        output_path: Optional[str] = None,
    ) -> bytes | str:
        """
        Download the artifact produced by a diagnostic-data collection.

        Args:
            task_or_entry: A completed :class:`Task` or a :class:`LogEntry`
                carrying ``AdditionalDataURI``.
            output_path: When provided, stream the bundle to this path and
                return the absolute file path; otherwise return ``bytes``.

        Returns:
            The file bytes, or the absolute written path.
        """
        return self._managers.download_diagnostic_data(task_or_entry, output_path)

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
        One-click helper: trigger collection, wait for the task, then download.

        Reuses a prior matching collection when available (``reuse_existing``,
        default True) and can retry a failed collection up to ``max_retries``
        times (default 0 — no retry). See
        :meth:`ManagersManager.collect_and_download_diagnostic_data` for the
        full behaviour contract.

        Args:
            output_path: Destination file path for the downloaded bundle.
            diagnostic_data_type: See :meth:`collect_diagnostic_data`.
            log_id: See :meth:`collect_diagnostic_data`.
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            poll_interval: Task poll interval in seconds (default 5).
            timeout: Max wait in seconds (default 1800 — bundles are slow).
            reuse_existing: Reuse a matching prior task on the BMC when
                available (default True).
            max_retries: Extra retries on failure (default 0).
            retry_backoff: Seconds between retries (default 30).

        Returns:
            The absolute path of the downloaded file.

        Raises:
            LogCollectFailedError: When the collection ultimately fails.
        """
        return self._managers.collect_and_download_diagnostic_data(
            output_path,
            diagnostic_data_type,
            log_id,
            manager_id,
            poll_interval,
            timeout,
            reuse_existing=reuse_existing,
            max_retries=max_retries,
            retry_backoff=retry_backoff,
        )

    def get_network_protocol(self, manager_id: Optional[str] = None) -> NetworkProtocol:
        """
        Get network protocol configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            NetworkProtocol resource
        """
        return self._managers.network_protocol(manager_id)

    def get_manager_ethernet_interfaces(self, manager_id: Optional[str] = None) -> List[EthernetInterface]:
        """
        Get the list of Ethernet interfaces for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of EthernetInterface objects
        """
        return self._managers.ethernet_interfaces(manager_id)

    def get_host_interfaces(self, manager_id: Optional[str] = None) -> List[HostInterface]:
        """
        Get the list of host interfaces for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of HostInterface objects
        """
        return self._managers.host_interfaces(manager_id)

    def get_kvm_service(self, manager_id: Optional[str] = None) -> KvmService:
        """
        Get KVM service configuration for a BMC manager.

        The KVM service URI is dynamically discovered from the Manager's
        OEM links (``Oem.{vendor}.KVM``).

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            KvmService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose a KVM link
        """
        return self._managers.kvm_service(manager_id)

    def get_ntp_service(self, manager_id: Optional[str] = None) -> NtpService:
        """
        Get NTP service configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            NtpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose NtpService
        """
        return self._managers.ntp_service(manager_id)

    def get_syslog_service(self, manager_id: Optional[str] = None) -> SyslogService:
        """
        Get Syslog service configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SyslogService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SyslogService
        """
        return self._managers.syslog_service(manager_id)

    def get_snmp_service(self, manager_id: Optional[str] = None) -> SnmpService:
        """
        Get SNMP service configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SnmpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SnmpService
        """
        return self._managers.snmp_service(manager_id)

    def get_lldp_service(self, manager_id: Optional[str] = None) -> LldpService:
        """
        Get LLDP service configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            LldpService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose LldpService
        """
        return self._managers.lldp_service(manager_id)

    def get_dns_service(self, manager_id: Optional[str] = None) -> DnsService:
        """
        Get DNS service configuration for a BMC manager.

        Note: Not all BMC vendors support this endpoint.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            DnsService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose DnsService
        """
        return self._managers.dns_service(manager_id)

    def get_vnc_service(self, manager_id: Optional[str] = None) -> VncService:
        """
        Get VNC/RFB service configuration for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            VncService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose VncService
        """
        return self._managers.vnc_service(manager_id)

    def get_security_service(self, manager_id: Optional[str] = None) -> SecurityService:
        """
        Get Security service for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SecurityService resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SecurityService
        """
        return self._managers.security_service(manager_id)

    def get_https_cert(self, manager_id: Optional[str] = None) -> HttpsCert:
        """
        Get HTTPS certificate information for a BMC manager.

        Discovered via SecurityService links.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            HttpsCert resource

        Raises:
            RedfishNotFoundError: If HttpsCert is not available
        """
        return self._managers.https_cert(manager_id)

    def get_https_certificates(self, manager_id: Optional[str] = None) -> Collection[Link]:
        """Get the standard HTTPS certificate collection for a BMC manager.

        This follows ``ManagerNetworkProtocol.HTTPS.Certificates``. Use
        :meth:`get_https_cert` only for a legacy OEM ``SecurityService``
        fallback.
        """
        return self._managers.https_certificates(manager_id)

    def get_firewall(self, manager_id: Optional[str] = None) -> Firewall:
        """
        Get the manager's firewall navigation container.

        The URI is discovered from the Manager's OEM block (including AMI
        MegaRAC ``Oem/Ami/Firewall``); no resource ID or vendor path is assumed.
        """
        return self._managers.firewall(manager_id)

    def get_firewall_rules(self, manager_id: Optional[str] = None) -> FirewallRules:
        """
        Get Firewall rules collection for a BMC manager.

        Deprecated compatibility getter: prefer :meth:`get_firewall` and the
        typed collection getters below for AMI/Enginetech BMCs.
        """
        return self._managers.firewall_rules(manager_id)

    def get_firewall_rule_collection(
        self, manager_id: Optional[str] = None, kind: str = FirewallCollectionKind.IP_RULES.value
    ) -> Firewall:
        """
        Get one firewall sub-collection index (links only).

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.
            kind: ``FirewallConfig``, ``IPRules`` or ``PortRules``

        Returns:
            Firewall collection resource with ``members`` / ``members_count``
        """
        return self._managers.firewall_rule_collection(manager_id, kind)

    def get_firewall_ip_rules(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallIpRule]:
        """Get fully populated members of the firewall IP rules collection."""
        return self._managers.firewall_ip_rules(manager_id)

    def get_firewall_port_rules(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallPortRule]:
        """Get fully populated members of the firewall port rules collection."""
        return self._managers.firewall_port_rules(manager_id)

    def get_firewall_config_entries(self, manager_id: Optional[str] = None) -> CollectionResult[FirewallConfigEntry]:
        """Get fully populated firewall configuration entries."""
        return self._managers.firewall_config_entries(manager_id)

    def get_virtual_media(self, manager_id: Optional[str] = None) -> List[VirtualMedia]:
        """
        Get the list of virtual media resources for a BMC manager.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of VirtualMedia resources
        """
        return self._managers.virtual_media(manager_id)

    def get_virtual_media_resource(
        self,
        media_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> VirtualMedia:
        """Get one advertised VirtualMedia resource without modifying it."""
        return self._managers.virtual_media_resource(media_id, manager_id)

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
        """Insert remote media through the advertised standard action."""
        return self._managers.insert_virtual_media(
            image,
            media_id,
            manager_id,
            inserted=inserted,
            write_protected=write_protected,
            username=username,
            password=password,
            transfer_method=transfer_method,
            transfer_protocol_type=transfer_protocol_type,
            http_headers=http_headers,
        )

    def eject_virtual_media(
        self,
        media_id: Optional[str] = None,
        manager_id: Optional[str] = None,
    ) -> RedfishResponse:
        """Eject media through the advertised standard action."""
        return self._managers.eject_virtual_media(media_id, manager_id)

    def get_sol_source(self, manager_id: Optional[str] = None) -> SolSourceControlInfo:
        """
        Get SOL source control information for a BMC manager.

        Note: Not all BMC vendors support this endpoint.

        Args:
            manager_id: Manager ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            SolSourceControlInfo resource

        Raises:
            RedfishNotFoundError: If the manager does not expose SOLSourceControlInfo
        """
        return self._managers.sol_source(manager_id)

    # ==================================================================
    # Component query methods — Account service
    # ==================================================================

    def get_accounts(self) -> List[Account]:
        """
        Get all user accounts.

        Returns:
            List of Account objects
        """
        return self._accounts.accounts()

    def get_roles(self) -> List[Role]:
        """
        Get all user roles.

        Returns:
            List of Role objects
        """
        return self._accounts.roles()

    def add_account(self, account: Union[AccountCreate, Account]) -> Account:
        """
        Create a new user account.

        Args:
            account: Prefer AccountCreate for strict writable-field validation.
                Account remains supported as a filtered compatibility input.

        Returns:
            Created Account resource
        """
        return self._accounts.add(account)

    def update_account(
        self, username: str, account: Union[AccountPatch, Account]
    ) -> Account:
        """
        Update an existing user account.

        Args:
            username: Username of the account to update
            account: Prefer AccountPatch for strict writable-field validation.
                Account remains supported as a filtered compatibility input.

        Returns:
            Updated Account resource
        """
        return self._accounts.update(username, account)

    def delete_account(self, username: str) -> str:
        """
        Delete a user account.

        Args:
            username: Username of the account to delete

        Returns:
            Response body (usually empty)
        """
        return self._accounts.delete(username)

    # ==================================================================
    # Component query methods — Session service
    # ==================================================================

    def get_sessions(self) -> List[Session]:
        """
        Get all active sessions.

        Returns:
            List of Session objects
        """
        return self._sessions.sessions()

    def get_session(self, session_id: str) -> Session:
        """
        Get a specific session by ID.

        Args:
            session_id: Session ID

        Returns:
            Session resource
        """
        return self._sessions.get(session_id)

    def create_session(
        self,
        username: str,
        password: str,
        switch_to_token_auth: bool = False,
    ) -> Session:
        """
        Create a new session (login to the BMC).

        After creation, the X-Auth-Token is returned in the response header.
        If switch_to_token_auth=True, the SDK client will use this token
        for subsequent requests instead of Basic Auth.

        Args:
            username: BMC username
            password: BMC password
            switch_to_token_auth: If True, switch client to token-based auth

        Returns:
            Session resource with x_auth_token populated
        """
        return self._sessions.create(username, password, switch_to_token_auth)

    def delete_session(self, session_id: str) -> str:
        """
        Delete a session (logout).

        Args:
            session_id: Session ID to delete

        Returns:
            Response body (usually empty)
        """
        return self._sessions.delete(session_id)

    # ==================================================================
    # Component query methods — Event service
    # ==================================================================

    def get_subscriptions(self) -> List[Subscription]:
        """
        Get all event subscriptions (collection-expanded).

        Internally lists the ``Subscriptions`` collection and fetches each
        member by its ``@odata.id``; members that fail to fetch are skipped
        with a warning.

        Returns:
            List of Subscription objects
        """
        return self._events.subscriptions()

    def get_subscription(self, id_or_uri: str) -> Subscription:
        """
        Get a single event subscription by Id or full ``@odata.id``.

        Args:
            id_or_uri: Either a bare subscription Id (e.g. ``"1"``) or the
                full ``@odata.id`` path
                (e.g. ``"/redfish/v1/EventService/Subscriptions/1"``).

        Returns:
            The Subscription resource.
        """
        return self._events.get_subscription(id_or_uri)

    def subscribe(
        self,
        destination: str,
        event_types: Optional[List[str]] = None,
        context: Optional[str] = None,
        *,
        protocol: str = "Redfish",
        http_headers: Optional[Any] = None,
        origin_resources: Optional[List[Dict[str, Any]]] = None,
        subscription_type: Optional[str] = None,
        registry_prefixes: Optional[List[str]] = None,
        resource_types: Optional[List[str]] = None,
        message_ids: Optional[List[str]] = None,
        delivery_retry_policy: Optional[str] = None,
        event_format_type: Optional[str] = None,
        severities: Optional[List[str]] = None,
        oem_subscription_type: Optional[str] = None,
        extra: Optional[Dict[str, Any]] = None,
        raw_body: Optional[Dict[str, Any]] = None,
    ) -> Subscription:
        """
        Create a new event subscription (webhook).

        Every Redfish ``EventDestination`` field observed in the wild is
        exposed as a keyword-only argument, and ``extra`` / ``raw_body``
        provide an escape hatch for OEM-specific payloads. The SDK does
        **not** apply any vendor-default values — callers wishing to support
        multiple BMC vendors may try several payload shapes in sequence
        (catching :class:`RedfishException` between attempts).

        Args:
            destination: URL to receive events (e.g. ``"https://my-server/events"``).
            event_types: Optional list of event types (e.g. ``["Alert"]``).
            context: Optional context string identifying the subscription.
            protocol: Wire protocol; defaults to ``"Redfish"``.
            http_headers: Optional headers to send on the callback POST.
                Pass a ``dict`` or a ``list[dict]``. Dictionaries are converted
                to the standard array form; ``raw_body`` preserves vendor forms.
            origin_resources: Optional list of ``{"@odata.id": "..."}``.
            subscription_type: Optional ``SubscriptionType`` value.
            registry_prefixes: Optional message-registry filter list.
            resource_types: Optional list of resource-type filters.
            message_ids: Optional list of message Ids to filter on.
            delivery_retry_policy: Optional retry policy.
            event_format_type: Optional event format type.
            severities: Optional severity filter list.
            oem_subscription_type: Optional vendor-specific subscription type.
            extra: Optional dict shallow-merged into the request body.
            raw_body: If provided, replaces the entire auto-generated body.

        Returns:
            The created Subscription resource (as echoed by the BMC).
        """
        return self._events.subscribe(
            destination,
            event_types,
            context,
            protocol=protocol,
            http_headers=http_headers,
            origin_resources=origin_resources,
            subscription_type=subscription_type,
            registry_prefixes=registry_prefixes,
            resource_types=resource_types,
            message_ids=message_ids,
            delivery_retry_policy=delivery_retry_policy,
            event_format_type=event_format_type,
            severities=severities,
            oem_subscription_type=oem_subscription_type,
            extra=extra,
            raw_body=raw_body,
        )

    def delete_subscription(self, id_or_uri: str) -> str:
        """
        Delete an event subscription.

        Args:
            id_or_uri: Either a bare subscription Id (e.g. ``"1"``) or the
                full ``@odata.id`` path
                (e.g. ``"/redfish/v1/EventService/Subscriptions/1"``).

        Returns:
            Raw response body (typically empty on 204).
        """
        return self._events.delete(id_or_uri)

    # ------------------------------------------------------------------
    # Event service — extra accessors
    # ------------------------------------------------------------------

    def get_event_service(self) -> EventService:
        """
        Get the full EventService resource (includes Actions block).

        Use this when you need ``event_service.actions`` (e.g. to discover
        the SubmitTestEvent target or its AllowableValues).
        """
        return self._events.service()

    def submit_test_event(
        self,
        event_type: Optional[str] = None,
        message: Optional[str] = None,
        message_id: Optional[str] = None,
        severity: Optional[str] = None,
        message_args: Optional[List[str]] = None,
        *,
        message_severity: Optional[str] = None,
        event_id: Optional[str] = None,
        event_timestamp: Optional[str] = None,
        origin_of_condition: Optional[Any] = None,
    ) -> None:
        """
        Invoke ``#EventService.SubmitTestEvent`` on the BMC.

        See :meth:`EventServiceManager.submit_test_event` for details.
        """
        return self._events.submit_test_event(
            event_type=event_type,
            message=message,
            message_id=message_id,
            severity=severity,
            message_args=message_args,
            message_severity=message_severity,
            event_id=event_id,
            event_timestamp=event_timestamp,
            origin_of_condition=origin_of_condition,
        )

    # ==================================================================
    # Component query methods — Update service
    # ==================================================================

    def get_firmware_inventory(self) -> List[FirmwareInventory]:
        """
        Get the list of firmware inventory entries.

        Returns all firmware/software component versions installed on the system
        (BIOS, BMC, CPLD, NIC firmware, etc.).

        Returns:
            List of FirmwareInventory objects
        """
        return self._updates.firmware_inventory()

    def get_software_inventory(self) -> List[SoftwareInventory]:
        """Get software images and their active, staged, or armed state."""
        return self._updates.software_inventory()

    def get_update_service_capabilities(self) -> UpdateServiceCapabilities:
        """Get the optional capabilities resource advertised by UpdateService."""
        return self._updates.capabilities()

    def get_client_certificates(self) -> List[ClientCertificate]:
        """
        Get the list of client certificates for firmware update authentication.

        Returns:
            List of ClientCertificate objects
        """
        return self._updates.client_certificates()

    def simple_update(
        self,
        image_uri: str,
        transfer_protocol: str = "HTTP",
        targets: Optional[list] = None,
        vendor: Optional[str] = None,
        **kwargs,
    ) -> RedfishResponse:
        """
        Trigger a firmware update via a remote image URI (e.g., NFS, HTTP).

        Automatically detects the server vendor and uses the appropriate
        request body format. The vendor can be manually overridden.

        Args:
            image_uri: URI of the firmware image (e.g., "http://nas/fw/bmc.bin")
            transfer_protocol: Transfer protocol (e.g., "HTTP", "NFS", "TFTP")
            targets: Optional list of firmware target paths
            vendor: Optional vendor override (e.g., "inspur", "lenovo").
                    If not set, the vendor is auto-detected.
            **kwargs: Vendor-specific parameters (e.g., preserve_config,
                      username, password, flash_item, etc.)

        Returns:
            RedfishResponse (may contain a task reference for async update)
        """
        return self._updates.simple_update(
            image_uri, transfer_protocol, targets, vendor, **kwargs
        )

    # ==================================================================
    # Component query methods — Registries
    # ==================================================================

    def get_registries(self) -> List[Registry]:
        """
        Get the list of message registries.

        Returns:
            List of Registry objects
        """
        return self._registries.registries()

    def get_registry(self, registry_id: str) -> Registry:
        """
        Get a specific message registry by ID.

        Args:
            registry_id: Registry ID (e.g., "Base.1.15.0")

        Returns:
            Registry resource
        """
        return self._registries.get(registry_id)

    def resolve_message(
        self,
        message_id: str,
        message_args: Optional[List[object]] = None,
        language: Optional[str] = None,
    ) -> ResolvedMessage:
        """Resolve and optionally format a Redfish ``MessageId``.

        RegistryFile resources and their language-specific locations are
        discovered from the service. References return the source registry's
        ``MessageId``, as required for event subscription interoperability.

        Args:
            message_id: ``Prefix.Major.Minor.MessageKey`` identifier.
            message_args: Optional values for ``%1``, ``%2``, and subsequent
                placeholders in the registry message.
            language: Preferred RFC 5646 language tag. The resolver falls back
                to the primary language, English, then the first advertised
                location.
        """
        return self._registries.resolve(message_id, message_args, language)

    def clear_registry_cache(self) -> None:
        """Clear cached message and attribute registry documents."""
        self._registries.clear_cache()
        self._attribute_registries.clear_cache()

    def get_attribute_registry(self, registry_id: str, language: Optional[str] = None) -> AttributeRegistry:
        """Load a typed AttributeRegistry using advertised RegistryFile locations.

        Full versions are pinned; Major.Minor picks highest matching errata.
        Language preference is exact, primary, English, then lexical location.
        Attribute and message document caches are separate and each bounded.
        """
        return self._attribute_registries.get(registry_id, language)

    def get_bios_attribute_registry(
        self, system_id: Optional[str] = None, language: Optional[str] = None,
    ) -> AttributeRegistry:
        """Resolve the active BIOS resource's advertised AttributeRegistry."""
        bios = self.get_bios(system_id)
        if not bios.attribute_registry:
            from .exceptions import RegistryResolutionError
            raise RegistryResolutionError("BIOS does not advertise an AttributeRegistry")
        return self.get_attribute_registry(bios.attribute_registry, language)

    def validate_bios_attributes(
        self, attributes: Dict[str, Any], system_id: Optional[str] = None, language: Optional[str] = None,
    ) -> None:
        """Preflight static BIOS types, bounds, enumerations, and mutability.

        This read-only opt-in does not change update_bios behavior. Dynamic
        dependencies and ValueExpression remain available in the typed registry
        but are not evaluated here; the BMC remains the final authority.
        """
        self.get_bios_attribute_registry(system_id, language).validate_attribute_values(attributes)

    # ==================================================================
    # Component query methods — Tasks
    # ==================================================================

    def get_tasks(self) -> List[Task]:
        """
        Get the list of all tasks.

        Returns:
            List of Task objects
        """
        return self._tasks.tasks()

    def get_task(self, task_id: str) -> Task:
        """
        Get a specific task by ID.

        Args:
            task_id: Task ID

        Returns:
            Task resource
        """
        return self._tasks.get(task_id)

    def wait_for_task(
        self,
        task_id: str,
        poll_interval: int = 5,
        timeout: int = 600,
        *,
        recovery_policy: Optional[TaskRecoveryPolicy] = None,
    ) -> Task:
        """
        Poll a task until it completes or times out.

        Useful for monitoring long-running firmware update tasks.

        Args:
            task_id: Task ID to monitor
            poll_interval: Seconds between polls (default 5)
            timeout: Maximum wait time in seconds (default 600)

        Returns:
            Completed Task resource

        Raises:
            TimeoutError: If task does not complete within timeout
        """
        if recovery_policy is None:
            return self._tasks.wait_for_task(task_id, poll_interval, timeout)
        return self._tasks.wait_for_task(
            task_id, poll_interval, timeout, recovery_policy=recovery_policy
        )

    def wait_for_operation(
        self,
        operation: RedfishResponse,
        poll_interval: int = 5,
        timeout: int = 600,
        *,
        recovery_policy: Optional[TaskRecoveryPolicy] = None,
    ) -> AsyncOperationResult:
        """Wait for an HTTP 202 task monitor to return its final response."""
        return self._tasks.wait_for_operation(
            operation,
            poll_interval,
            timeout,
            recovery_policy=recovery_policy,
        )

    def get_resource_by_alias(
        self,
        collection_uri: str,
        alias: str,
        model_class: Type[T],
    ) -> T:
        """Get a collection member using a ``~alias`` URI segment."""
        return self._resource_aliases.get(collection_uri, alias, model_class)

    def resource_alias_uri(self, collection_uri: str, alias: str) -> str:
        """Build a capability-checked ``~alias`` collection-member URI."""
        return self._resource_aliases.alias_uri(collection_uri, alias)

    def set_resource_alias(self, resource: T, alias: str) -> T:
        """Assign a user-defined alias to a resource with ETag protection."""
        return self._resource_aliases.set(resource, alias)

    def clear_resource_alias(self, resource: T) -> T:
        """Clear a resource alias by assigning the standard empty value."""
        return self._resource_aliases.clear(resource)

    # ==================================================================
    # Component query methods — Firmware / FRU
    # ==================================================================

    def get_baseboard_fru(self, chassis_id: Optional[str] = None) -> Optional[dict]:
        """
        Get baseboard (motherboard) FRU data.

        Uses the Chassis OEM FRU service to retrieve FRU board info.
        This is a vendor-specific extension (e.g., Huawei/xFusion iBMC).

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Raw FRU board data dict, or None if not available
        """
        return self._chassis.fru_service_board(chassis_id)

    def get_mainboard(
        self,
        system_id: Optional[str] = None,
        chassis_id: Optional[str] = None,
    ) -> Optional[MainBoard]:
        """
        Get mainboard (motherboard) information with multi-path fallback.

        Fallback order:
        1. System FRU board info
        2. Chassis OEM FRU service board info
        3. Chassis OEM mainboard field

        Args:
            system_id: System ID. Auto-selected if only one system exists.
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            MainBoard model, or None if not available from any supported source
        """
        try:
            system_fru = self.get_system_fru(system_id)
            if system_fru is not None and system_fru.board is not None:
                logger.debug("Mainboard found via system FRU")
                return system_fru.board
        except RedfishException as exc:
            logger.debug("Failed to get mainboard via system FRU: %s", exc)

        try:
            board_raw = self.get_baseboard_fru(chassis_id)
            if board_raw:
                if "BoardInfo" in board_raw:
                    mainboard_raw = board_raw["BoardInfo"]
                    mainboard_raw["@odata.type"] = board_raw.get("@odata.type", "#MainBoard.v1_0_0.MainBoard")
                    mainboard_raw["@odata.id"] = board_raw.get("@odata.id")
                    mainboard_raw["@odata.context"] = board_raw.get("@odata.context")
                    logger.debug("Mainboard found via chassis FRU service")
                    return MainBoard.model_validate(mainboard_raw)
                return MainBoard.model_validate(board_raw)
        except RedfishException as exc:
            logger.debug("Failed to get mainboard via chassis FRU service: %s", exc)
        except Exception as exc:
            logger.warning("Failed to parse mainboard from chassis FRU service: %s", exc)

        try:
            chassis = self.get_chassis(chassis_id)
            if chassis.oem and chassis.oem.bmc and chassis.oem.bmc.mainboard:
                logger.debug("Mainboard found via chassis OEM mainboard")
                return chassis.oem.bmc.mainboard
        except RedfishException as exc:
            logger.debug("Failed to get mainboard via chassis OEM data: %s", exc)

        logger.debug("Mainboard not available from any supported source")
        return None

    # ------------------------------------------------------------------
    # Component query methods — Extracted sub-resources
    # ------------------------------------------------------------------

    def get_fan(
        self, chassis_id: Optional[str] = None
    ) -> List[Union[StandaloneFan, Fan]]:
        """
        Get fan information with multi-path fallback.

        Fallback order:
        1. Follow the advertised ``Chassis.ThermalSubsystem`` and
           ``ThermalSubsystem.Fans`` links and parse standalone Fan resources.
        2. ``/redfish/v1/Chassis/{id}/Thermal`` — legacy schema,
           extracts the ``Fans`` array from the Thermal resource.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of Fan objects (empty list if not available from any supported path)
        """
        # Path 1: ThermalSubsystem/Fans (newer Redfish schema)
        try:
            from .models.cooling import ThermalSubsystem

            chassis = self.get_chassis(chassis_id)
            if chassis.thermal_subsystem and chassis.thermal_subsystem.odata_id:
                subsystem = self._http_client.get(
                    chassis.thermal_subsystem.odata_id, ThermalSubsystem
                )
                if subsystem.fans and subsystem.fans.odata_id:
                    fans = self._get_collection(
                        subsystem.fans.odata_id, StandaloneFan
                    )
                    if fans:
                        logger.debug(
                            "Standalone Fans found via %s (%d fans)",
                            subsystem.fans.odata_id,
                            len(fans),
                        )
                        return fans
        except RedfishException as exc:
            logger.debug("Failed to get fans via ThermalSubsystem: %s", exc)

        # Path 2: Thermal (legacy schema)
        try:
            thermal = self.get_thermal(chassis_id)
            if thermal.fans:
                logger.debug("Fans found via Thermal resource (%d fans)", len(thermal.fans))
                return thermal.fans
        except RedfishException as exc:
            logger.debug("Failed to get fans via Thermal: %s", exc)

        logger.debug("Fan info not available from any supported source")
        return []

    def get_power_supplies(self, chassis_id: Optional[str] = None) -> List[PowerSupply]:
        """
        Get the list of power supply units (PSUs) for a chassis.

        Extracts the PowerSupplies array from the Power resource.

        Args:
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            List of PowerSupply objects (empty list if no PSUs found)
        """
        return self._chassis.power_supplies(chassis_id)

    # ------------------------------------------------------------------
    # Component query methods — System-level convenience
    # ------------------------------------------------------------------

    def get_manufacturer(self, system_id: Optional[str] = None) -> str:
        """
        Get the server manufacturer name.

        Args:
            system_id: System ID. Auto-selected if only one system exists.

        Returns:
            Manufacturer name string (e.g., "Huawei", "Inspur", "H3C", "Lenovo")

        Raises:
            RedfishException: If manufacturer field is not available
        """
        system = self._systems.get(system_id)
        if not system.manufacturer:
            raise RedfishException(500, "Manufacturer field not found in system resource")
        return system.manufacturer

    # ------------------------------------------------------------------
    # Resource metadata methods (ETag / @odata.id)
    # ------------------------------------------------------------------

    def get_etag(self, path: str) -> Optional[str]:
        """
        Get the cached ETag for a Redfish resource path.

        ETag is used for concurrency control in Redfish:
        - GET responses include an ETag header (or @odata.etag in JSON body)
        - PATCH/PUT requests should include If-Match header with the ETag
        - This prevents "lost update" problems when multiple clients modify the same resource

        If the resource has not been fetched yet (no cached ETag), this method
        will perform a HEAD-like GET to retrieve and cache the ETag.

        Args:
            path: Redfish resource path (e.g., "/redfish/v1/Systems/1")

        Returns:
            ETag string (e.g., '"W/12345"'), or None if the server does not provide ETags
        """
        # Check cached ETag first
        cached = self._http_client._last_etag.get(path)
        if cached:
            return cached

        # Fetch the resource to populate the ETag cache
        try:
            self._http_client.get_raw(path)
        except RedfishException:
            return None

        return self._http_client._last_etag.get(path)

    def get_odata_id(self, key: RedfishResource) -> Optional[str]:
        """
        Look up the @odata.id for a Redfish resource by its ``RedfishResource`` key.

        Automatically searches the Redfish resource tree in a fixed order:

        1. RootService (``/redfish/v1/``)
        2. First member of the Systems collection
        3. First member of the Chassis collection
        4. First member of the Managers collection

        The first match wins and is returned immediately.

        Args:
            key: A ``RedfishResource`` enum member identifying the resource
                 (e.g., ``RedfishResource.PROCESSORS``, ``RedfishResource.THERMAL``)

        Returns:
            The @odata.id string (e.g., ``"/redfish/v1/Systems/1/Processors"``),
            or ``None`` if the key was not found in any layer.

        Example::

            from redfish_sdk import RedfishClient, RedfishResource

            client = RedfishClient(host="10.0.0.1", username="admin", password="pwd")
            url = client.get_odata_id(RedfishResource.PROCESSORS)
            # → "/redfish/v1/Systems/1/Processors"
        """
        field_name = key.value  # e.g. "Processors", "Thermal"

        # Step 1: Search in RootService
        try:
            root_data = self._http_client.get_raw(self.service_root)
            result = self._extract_odata_id(root_data, field_name)
            if result is not None:
                return result
        except Exception as exc:
            logger.warning("get_odata_id: failed to fetch RootService: %s", exc)

        # Step 2–4: Search in first member of Systems, Chassis, Managers
        collection_keys = ["Systems", "Chassis", "Managers"]
        for col_key in collection_keys:
            try:
                first_member_data = self._get_first_collection_member_raw(col_key)
                if first_member_data is None:
                    continue
                result = self._extract_odata_id(first_member_data, field_name)
                if result is not None:
                    return result
            except Exception as exc:
                logger.warning(
                    "get_odata_id: failed to search in %s collection: %s",
                    col_key, exc,
                )

        return None

    @staticmethod
    def get_resource_odata_id(resource) -> Optional[str]:
        """
        Extract the @odata.id from a Redfish resource object.

        This is a backward-compatible convenience method that works with any
        SDK model object (Entity, Link, or any pydantic model with an odata_id field).

        Args:
            resource: Any Redfish resource model instance (e.g., System, Chassis, Processor)

        Returns:
            The @odata.id string (e.g., "/redfish/v1/Systems/1"), or None if not present
        """
        return getattr(resource, "odata_id", None)

    # ------------------------------------------------------------------
    # get_odata_id internal helpers
    # ------------------------------------------------------------------

    def _get_first_collection_member_raw(self, collection_key: str) -> Optional[dict]:
        """
        Fetch the raw JSON of the first member in a top-level collection.

        Args:
            collection_key: Top-level collection name (e.g., "Systems", "Chassis", "Managers")

        Returns:
            Raw JSON dict of the first member, or None if not available
        """
        # Get collection @odata.id from root
        root_data = self._http_client.get_raw(self.service_root)
        col_ref = root_data.get(collection_key)
        if col_ref is None:
            return None

        col_odata_id = col_ref.get("@odata.id") if isinstance(col_ref, dict) else None
        if not col_odata_id:
            return None

        # Get collection members list
        col_data = self._http_client.get_raw(col_odata_id)
        members = col_data.get("Members", [])
        if not members:
            return None

        # Get first member
        first_member_id = members[0].get("@odata.id")
        if not first_member_id:
            return None

        return self._http_client.get_raw(first_member_id)

    @staticmethod
    def _extract_odata_id(data: dict, field_name: str) -> Optional[str]:
        """
        Extract @odata.id for a given field name from a resource JSON dict.

        Search order:
        1. Top-level fields
        2. Links section
        3. Oem section (recursive)

        Args:
            data: Raw JSON dict of a Redfish resource
            field_name: The field name to look for (e.g., "Processors", "Thermal")

        Returns:
            The @odata.id string, or None if not found
        """
        # 1. Top-level field
        value = data.get(field_name)
        if value is not None:
            odata_id = RedfishClient._resolve_odata_id(value)
            if odata_id:
                return odata_id

        # 2. Links section
        links = data.get("Links")
        if isinstance(links, dict):
            value = links.get(field_name)
            if value is not None:
                odata_id = RedfishClient._resolve_odata_id(value)
                if odata_id:
                    return odata_id

        # 3. Oem section (recursive search)
        oem = data.get("Oem")
        if isinstance(oem, dict):
            odata_id = RedfishClient._search_oem_for_key(oem, field_name)
            if odata_id:
                return odata_id

        return None

    @staticmethod
    def _resolve_odata_id(value) -> Optional[str]:
        """
        Resolve @odata.id from a field value.

        Handles:
        - dict with "@odata.id" key
        - str (direct path)
        - list of dicts (takes first element's @odata.id)
        """
        if isinstance(value, dict):
            return value.get("@odata.id")
        if isinstance(value, str) and value.startswith("/"):
            return value
        if isinstance(value, list) and value:
            first = value[0]
            if isinstance(first, dict):
                return first.get("@odata.id")
        return None

    @staticmethod
    def _search_oem_for_key(oem_data: dict, field_name: str) -> Optional[str]:
        """
        Recursively search the Oem section for a field matching field_name.
        """
        for k, v in oem_data.items():
            if k == field_name:
                return RedfishClient._resolve_odata_id(v)
            if isinstance(v, dict):
                result = RedfishClient._search_oem_for_key(v, field_name)
                if result:
                    return result
        return None

    # ------------------------------------------------------------------
    # Raw JSON access (generic CRUD)
    # ------------------------------------------------------------------

    def request(
        self, method: Union[HttpMethod, str], odata_id: str, *,
        params: Optional[QueryParameters] = None,
        headers: Optional[Mapping[str, str]] = None, body: Any = _UNSET_BODY,
        connect_timeout: Optional[float] = None, read_timeout: Optional[float] = None,
        allow_redirects: bool = False, retry_policy: RetryPolicy = RetryPolicy.DEFAULT,
    ) -> GenericResponse:
        """Send GET/HEAD/POST/PUT/PATCH/DELETE with explicit request controls.

        params accepts a mapping (including list values) or repeated key/value
        pairs; Requests encodes the query. Headers cannot override Authorization
        or X-Auth-Token. Timeouts override the configured connect/read defaults
        for this operation only. body is JSON; omitted differs from explicit None
        (JSON null). GET/HEAD bodies are rejected.

        Redirects are returned with status/Location by default. allow_redirects
        follows only same-origin HTTP redirects; cross-origin/downgrade targets
        are rejected before following. Writes are single-shot unless retry_policy
        explicitly opts into idempotent retries. Pass If-Match explicitly when
        required: this API does not issue an implicit ETag GET or update caches.
        Legacy convenience methods and typed managers retain their behavior.
        """
        return self._http_client.request(
            method, odata_id, params=params, headers=headers, body=body,
            connect_timeout=connect_timeout, read_timeout=read_timeout,
            allow_redirects=allow_redirects, retry_policy=retry_policy,
        )

    def change_set(self) -> ChangeSet:
        """Create an optional client-side plan; existing mutations stay immediate.

        Stage explicit requests, inspect plan()/to_json(), optionally capture
        ETags, then commit(). No atomicity, rollback or automatic retry is implied.
        Settings/ApplyTime annotations can be included in staged request bodies.
        """
        return ChangeSet(self)

    def discover_resources(
        self, *, start: Optional[str] = None,
        max_depth: int = DEFAULT_DISCOVERY_MAX_DEPTH,
        max_resources: int = DEFAULT_DISCOVERY_MAX_RESOURCES,
        include_expensive: bool = False,
    ) -> ResourceIndex:
        """Index a bounded subtree, starting at service_root by default.

        The returned iterable contains lightweight descriptors and exposes sorted
        ``types``, ``failures``, ``limits_reached``, ``excluded`` and ``is_partial``.
        Links must be same-origin and inside the starting subtree. Logs and
        telemetry require include_expensive=True. No redirects are followed.
        Root depth is zero; pagination stays at the same depth. max_resources
        bounds unique scheduled GETs plus rejected links, including failures.
        This is a fresh traversal; no inventory is cached or implicitly fetched
        by existing typed APIs. See ResourceIndex.find for filter semantics.
        """
        return discover_resources(self, start=start, max_depth=max_depth,
                                  max_resources=max_resources, include_expensive=include_expensive)

    def find_resources(
        self, *, odata_type: Optional[str] = None,
        where: Optional[Mapping[str, Any]] = None, start: Optional[str] = None,
        max_depth: int = DEFAULT_DISCOVERY_MAX_DEPTH,
        max_resources: int = DEFAULT_DISCOVERY_MAX_RESOURCES,
        include_expensive: bool = False,
    ) -> ResourceIndex:
        """Discover and select full/unversioned types with exact property filters.

        Diagnostics survive filtering, including when no resources match. Inspect
        is_partial before treating an empty result as an absent resource type.
        Reuse discover_resources().find(...) for multiple selections without
        fetching the inventory again. Invalid selectors fail before any request.
        """
        _validate_selection(odata_type, where)
        return self.discover_resources(start=start, max_depth=max_depth, max_resources=max_resources,
                                       include_expensive=include_expensive).find(odata_type=odata_type, where=where)

    def get_raw(self, odata_id: str) -> dict:
        """
        Fetch the raw JSON data for any Redfish resource by its @odata.id.

        Unlike typed getter methods (e.g., ``get_system()``), this returns the
        unprocessed JSON dict exactly as the BMC returns it — useful for
        inspecting vendor-specific (OEM) fields, debugging, or accessing
        resources that the SDK does not yet model.

        Args:
            odata_id: The @odata.id path of the resource
                      (e.g., ``"/redfish/v1/Systems/1"``)

        Returns:
            Raw JSON dict of the resource

        Raises:
            RedfishException: On HTTP errors (404, 500, etc.)

        Example::

            from redfish_sdk import RedfishClient

            client = RedfishClient(host="10.0.0.1", username="admin", password="pwd")
            data = client.get_raw("/redfish/v1/Systems/1")
            print(data["Manufacturer"])
            # → "Huawei"
        """
        return self._http_client.get_raw(odata_id)

    def _send_generic_patch(self, odata_id: str, body: dict) -> Any:
        """Send a generic PATCH after populating the ETag cache when possible."""
        if odata_id not in self._http_client._last_etag:
            try:
                self._http_client.get_raw(odata_id)
            except RedfishException:
                pass
        return self._http_client.patch_raw(odata_id, body)

    def patch(self, odata_id: str, body: dict) -> dict:
        """
        Send a PATCH request to partially update a Redfish resource.

        Automatically handles ETag-based concurrency control:
        if no ETag is cached for the target path, a GET is issued first
        to obtain one. The ETag is then sent as the ``If-Match`` header.

        Args:
            odata_id: The @odata.id path of the resource to update
                      (e.g., ``"/redfish/v1/Systems/1"``)
            body: A dict containing only the fields to modify

        Returns:
            Raw JSON dict of the BMC response (empty dict ``{}`` on 204 No Content)

        Raises:
            RedfishException: On HTTP errors (412 Precondition Failed, 500, etc.)

        Example::

            client.patch("/redfish/v1/Systems/1", {
                "Boot": {
                    "BootSourceOverrideEnabled": "Once",
                    "BootSourceOverrideTarget": "Pxe",
                }
            })
        """
        response = self._send_generic_patch(odata_id, body)
        if (
            response.status_code == HTTPStatus.NO_CONTENT
            or not response.text.strip()
        ):
            return {}
        return response.json()

    def patch_response(self, odata_id: str, body: dict) -> GenericResponse:
        """PATCH a resource and preserve HTTP metadata and arbitrary content.

        Use this additive API when status, headers, asynchronous task metadata,
        or non-JSON response bodies are required. The legacy :meth:`patch`
        method continues to return dictionaries.
        """
        return GenericResponse.from_response(
            self._send_generic_patch(odata_id, body)
        )

    def post(
        self,
        odata_id: str,
        body: Optional[dict] = None,
    ) -> dict:
        """
        Send a POST request to create a resource or trigger an action.

        Args:
            odata_id: The target path
                      (e.g., ``"/redfish/v1/AccountService/Accounts"`` or
                      ``"/redfish/v1/Systems/1/Actions/ComputerSystem.Reset"``)
            body: Optional request body dict

        Returns:
            Raw JSON dict of the BMC response (empty dict ``{}`` on 204 No Content)

        Raises:
            RedfishException: On HTTP errors (400, 500, etc.)

        Example::

            # Trigger a system reset
            client.post(
                "/redfish/v1/Systems/1/Actions/ComputerSystem.Reset",
                {"ResetType": "GracefulRestart"},
            )

            # Create a user account
            client.post("/redfish/v1/AccountService/Accounts", {
                "UserName": "operator",
                "Password": "Op3r@tor!",
                "RoleId": "Operator",
            })
        """
        response = self._http_client.post_raw(odata_id, body)
        if (
            response.status_code == HTTPStatus.NO_CONTENT
            or not response.text.strip()
        ):
            return {}
        return response.json()

    def post_response(
        self,
        odata_id: str,
        body: Optional[dict] = None,
    ) -> GenericResponse:
        """POST to a resource and preserve metadata and arbitrary content.

        Use this additive API for asynchronous or OEM operations. The legacy
        :meth:`post` method retains its dictionary-oriented behavior.
        """
        response = self._http_client.post_raw(odata_id, body)
        return GenericResponse.from_response(response)

    def delete(self, odata_id: str) -> None:
        """
        Send a DELETE request to remove a Redfish resource.

        Args:
            odata_id: The @odata.id path of the resource to delete
                      (e.g., ``"/redfish/v1/SessionService/Sessions/abc123"``)

        Returns:
            None

        Raises:
            RedfishException: On HTTP errors (404, 500, etc.)

        Example::

            client.delete("/redfish/v1/SessionService/Sessions/abc123")
        """
        self._http_client.delete(odata_id)

    def delete_response(self, odata_id: str) -> GenericResponse:
        """DELETE a resource and preserve metadata and arbitrary content.

        The legacy :meth:`delete` method retains its ``None`` return value.
        """
        response = self._http_client.delete_raw(odata_id)
        return GenericResponse.from_response(response)

    # ------------------------------------------------------------------
    # Convenience aggregation method
    # ------------------------------------------------------------------

    def get_all_components_summary(
        self, system_id: Optional[str] = None, chassis_id: Optional[str] = None
    ) -> dict:
        """
        Get a summary of all hardware components in a single call.

        Args:
            system_id: System ID. Auto-selected if only one system exists.
            chassis_id: Chassis ID. Uses default "1" when omitted; discovers a collection member only after a 404.

        Returns:
            Dictionary with all component lists/resources::

                {
                    "processors": List[Processor],
                    "memory": List[Memory],
                    "storages": List[Storage],
                    "gpus": List[Gpu],
                    "drives": List[Drive],
                    "network_adapters": List[NetworkAdapter],
                    "pcie_devices": List[PCIeDevice],
                    "power": Power,
                    "thermal": Thermal,
                    "fans": List[Fan],
                    "power_supplies": List[PowerSupply],
                    "firmware_inventory": List[FirmwareInventory],
                }
        """
        return {
            "processors": self.get_processors(system_id),
            "memory": self.get_memory(system_id),
            "storages": self.get_storages(system_id),
            "gpus": self.get_gpus(system_id),
            "drives": self.get_drives(chassis_id),
            "network_adapters": self.get_network_adapters(chassis_id),
            "pcie_devices": self.get_pcie_devices(chassis_id),
            "power": self.get_power(chassis_id),
            "thermal": self.get_thermal(chassis_id),
            "fans": self.get_fan(chassis_id),
            "power_supplies": self.get_power_supplies(chassis_id),
            "firmware_inventory": self.get_firmware_inventory(),
        }
