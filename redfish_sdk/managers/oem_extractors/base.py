"""
OEM strategy contracts, telemetry defaults, and shared extraction helpers.

Each vendor's BMC exposes fan and drive readings under a different Oem
sub-key with a different casing / spelling (xFusion / Public / Lenovo /
gOemCustomeString / DiskTemperatureCelsius, ...). Rather than modelling
every vendor's private field on :class:`Bmc`, we route the read through
a vendor strategy so the model layer stays vendor-agnostic.

Telemetry extension points are provided:

- :meth:`get_fan_speed_ratio` — normalized fan speed as percent (0-100).
- :meth:`get_drive_temperature_celsius` — drive temperature in Celsius.
- :meth:`get_inlet_history_temperature_uri` — vendor-specific history placement.
- :meth:`get_firewall_fallback_uri` — optional vendor firewall resource placement.
- :meth:`get_vnc_fallback_uris` — optional vendor VNC/RFB compatibility paths.

The default implementations here match the standard DMTF behaviour:
:meth:`get_fan_speed_ratio` derives the ratio from
``Reading / MaxReadingRange`` (works for Lenovo / Nettrix which don't
publish an OEM ``SpeedRatio``); :meth:`get_drive_temperature_celsius`
returns ``None`` (DMTF has no top-level drive temperature).

Vendor modules also hold diagnostic and update implementations; this module
retains shared resource-extraction contracts and helpers.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, Dict, List, Optional

from ...models.common import Link
from .. import _log_helpers
from .._log_helpers import COLLECT_ACTION as COLLECT_ACTION
from .._log_helpers import DEFAULT_DIAGNOSTIC_DATA_TYPE as DEFAULT_DIAGNOSTIC_DATA_TYPE

if TYPE_CHECKING:
    from ...client import RedfishClient
    from ...models.common import RedfishResponse
    from ...models.drive import Drive
    from ...models.managers import Manager
    from ...models.oem import Oem
    from ...models.task import Task
    from ...models.thermal import Fan, Thermal

logger = logging.getLogger(__name__)
GENERIC_OEM_VENDOR = "generic"
FIREWALL_RESOURCE = "Firewall"
DEFAULT_UPDATE_PROTOCOL = "HTTP"
SECURE_UPDATE_PROTOCOL = "HTTPS"
_OEM_VENDOR_KEYS = (
    "Public", "BMC", "xFusion", "Lenovo", "Hpe", "Dell", "gOemCustomeString", "Ami", "Enginetech",
)


class BaseOemExtractor:
    """
    Base class for vendor-specific OEM field extraction.

    The default methods retain standard readings and legacy resource links.
    Vendors override only the readings or resource locations that differ.
    """

    # ------------------------------------------------------------------
    # Fan
    # ------------------------------------------------------------------

    def get_fan_speed_ratio(self, fan: Fan) -> Optional[float]:
        """
        Return fan speed as a percentage (0-100).

        Standalone Fan resources expose the standard percentage directly as
        ``SpeedPercent.Reading``. Legacy embedded fans derive it from
        ``Reading / MaxReadingRange``.
        """
        speed_percent = getattr(fan, "speed_percent", None)
        if speed_percent is not None and speed_percent.reading is not None:
            return float(speed_percent.reading)

        reading = getattr(fan, "reading", None)
        max_reading = getattr(fan, "max_reading_range", None)
        if reading is None or not max_reading:
            return None
        try:
            return round(reading / max_reading * 100, 1)
        except (TypeError, ZeroDivisionError):
            return None

    # ------------------------------------------------------------------
    # Drive
    # ------------------------------------------------------------------

    def get_drive_temperature_celsius(self, drive: Drive) -> Optional[float]:
        """
        Return drive temperature in Celsius, or ``None`` when unknown.

        Default: DMTF has no standard top-level drive temperature; vendors
        override this to read their OEM field.
        """
        return None

    def get_inlet_history_temperature_uri(self, thermal: Thermal) -> Optional[str]:
        """Resolve the legacy history link without assuming an OEM layout."""
        link = thermal.inlet_history_temperature
        return link.odata_id if link is not None else None

    def get_firewall_fallback_uri(self, manager: Manager) -> Optional[str]:
        """Return a vendor compatibility URI; generic discovery does not guess paths."""
        return None

    def get_vnc_fallback_uris(self, manager: Manager) -> List[str]:
        """Return vendor-specific VNC service paths; none by default."""
        return []


class GenericOemExtractor(BaseOemExtractor):
    """
    Fallback extractor for unrecognized vendors.

    Uses the DMTF-standard behaviour only: fan speed ratio derived from
    ``Reading / MaxReadingRange``; no drive temperature.
    """


# ----------------------------------------------------------------------
# Shared helpers for vendor strategies
# ----------------------------------------------------------------------


def manager_oem_resource_uri(manager: Manager, vendor_key: str, resource_name: str) -> Optional[str]:
    """Derive a resource URI only when the Manager advertises that OEM vendor block."""
    extra = (manager.oem.model_extra or {}) if manager.oem is not None else {}
    if not manager.odata_id or not isinstance(extra.get(vendor_key), dict):
        return None
    return f"{manager.odata_id.rstrip('/')}/Oem/{vendor_key}/{resource_name}"


def _oem_link_uri(value: Any) -> Optional[str]:
    """Return a non-empty URI from a Link object, link dict, or scalar string."""
    if isinstance(value, str):
        return value.strip() or None

    if isinstance(value, dict):
        value = value.get("@odata.id")
    elif isinstance(value, Link):
        value = value.odata_id

    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def read_oem_service_link(
    manager: Manager, attr: str, fallback_attr: Optional[str], resource_label: str,
) -> Optional[str]:
    """Resolve a named OEM property without assuming a resource URI suffix."""
    from ...models.oem import Bmc

    attributes = [attr]
    if fallback_attr:
        attributes.append(fallback_attr)
    if manager.oem and manager.oem.bmc:
        for name in attributes:
            uri = _oem_link_uri(getattr(manager.oem.bmc, name, None))
            if uri:
                return uri

    # Vendor blocks may contain properties not retained in the merged view.
    raw_oem = (getattr(manager, "model_extra", None) or {}).get("Oem") or {}
    if not raw_oem and manager.oem is not None:
        raw_oem = manager.oem.model_extra or {}
    names = [resource_label, *attributes]
    for name in attributes:
        field = Bmc.model_fields.get(name)
        if field and field.alias and field.alias not in names:
            names.append(field.alias)
    blocks = [raw_oem]
    for vendor_key in _OEM_VENDOR_KEYS:
        block = raw_oem.get(vendor_key)
        if isinstance(block, dict):
            blocks.append(block)
    for block in blocks:
        for name in names:
            uri = _oem_link_uri(block.get(name))
            if uri:
                return uri
    return None


def read_public_field(oem: Optional[Oem], field_alias: str) -> Any:
    """
    Read a field from ``Oem.Public`` by its original JSON alias.

    ``Public`` is modelled as :attr:`Oem.bmc` via ``alias="Public"``.
    Fields typed on :class:`Bmc` are read via the typed attribute; fields
    that are not typed fall through to :attr:`Bmc.model_extra` (pydantic
    ``extra="allow"``), so vendor-specific readings such as
    ``Public.SpeedRatio`` / ``Public.temperature`` /
    ``Public.TemperatureCelsius`` can be looked up here without adding
    per-vendor typed fields on the model.
    """
    if oem is None or oem.bmc is None:
        return None

    # Prefer the typed attribute when present (covers common OEM fields
    # such as Public.ProductName / Public.BMCVersion).
    from ...models.oem import Bmc

    for field_name, field_info in Bmc.model_fields.items():
        # Bmc uses populate_by_name=True; alias may be a single string or a
        # comma-separated list (see Bmc.build_date). Match both forms.
        alias = field_info.alias
        if alias == field_alias or (
            isinstance(alias, str) and field_alias in alias.split(",")
        ):
            value = getattr(oem.bmc, field_name, None)
            if value is not None:
                return value
            break

    extra = oem.bmc.model_extra or {}
    return extra.get(field_alias)


def read_vendor_field(
    oem: Optional[Oem], vendor_key: str, field_alias: str
) -> Any:
    """
    Read ``Oem.<vendor_key>.<field_alias>`` from the raw payload.

    ``vendor_key`` is the JSON key as it appears on the BMC response
    (e.g. ``"xFusion"``, ``"Lenovo"``, ``"gOemCustomeString"``). These
    keys are captured in :attr:`Oem.model_extra` because they are not
    explicit fields on :class:`Oem` — the merged ``bmc`` view is a
    convenience for common fields, but vendor-specific readings are
    intentionally read from the raw sub-dict here so no vendor-specific
    typed fields need to be added to :class:`Bmc`.
    """
    if oem is None:
        return None
    extra = oem.model_extra or {}
    sub = extra.get(vendor_key)
    if not isinstance(sub, dict):
        return None
    return sub.get(field_alias)


def to_float(value: Any) -> Optional[float]:
    """
    Best-effort float coercion. BMCs report temperatures as int / float /
    numeric string (xFusion returns strings, e.g. ``"35"``). Returns
    ``None`` for empty / unparseable inputs so the caller can skip cleanly.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        # bool is a subclass of int; reject it explicitly to avoid
        # accidentally coercing ``True`` -> ``1.0``.
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class BaseLogCollectStrategy:
    """OEM diagnostic hooks with Manager-owned standard implementations."""

    default_diagnostic_data_type: Optional[str] = None

    def resolve_log_services_odata_id(self, client: RedfishClient, manager_id: Optional[str] = None) -> str:
        from ..managers import ManagersManager

        return ManagersManager(client)._diagnostic_log_services_uri(manager_id)

    def discover_collect_target(
        self, client: RedfishClient, log_services_odata_id: str, log_id: Optional[str]
    ) -> Optional[str]:
        from ..managers import ManagersManager

        return ManagersManager(client)._diagnostic_collect_target(log_services_odata_id, log_id)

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
        from ..managers import ManagersManager

        return ManagersManager(client)._trigger_diagnostic_data(
            self,
            log_services_odata_id,
            log_id=log_id,
            diagnostic_data_type=diagnostic_data_type,
            oem_params=oem_params,
            manager_id=manager_id,
        )

    def resolve_diagnostic_data_type(self, diagnostic_data_type: Optional[str]) -> str:
        if diagnostic_data_type:
            return diagnostic_data_type
        return self.default_diagnostic_data_type or _log_helpers.DEFAULT_DIAGNOSTIC_DATA_TYPE

    def build_collect_body(
        self,
        diagnostic_data_type: Optional[str] = None,
        oem_params: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from ..managers import ManagersManager

        return ManagersManager._diagnostic_collect_body(self, diagnostic_data_type, oem_params)

    build_body = build_collect_body

    def extract_download_uri(self, client: RedfishClient, task: Task) -> Optional[str]:
        from ..managers import ManagersManager

        return ManagersManager(client)._diagnostic_download_uri(task)

    def wait_until_ready(self, client: RedfishClient, task: Task, poll_interval: int = 5, timeout: int = 1800) -> Task:
        from ..managers import ManagersManager

        return ManagersManager(client)._wait_for_diagnostic_data(task, poll_interval, timeout)

    def find_existing_task(
        self, client: RedfishClient, log_services_odata_id: str, manager_id: Optional[str] = None
    ) -> Optional[Task]:
        from ..managers import ManagersManager

        return ManagersManager(client)._find_diagnostic_collect_task(log_services_odata_id, manager_id)

    def download_artifact(self, client: RedfishClient, task: Task, output_path: Optional[str] = None) -> bytes | str:
        from ..managers import ManagersManager

        return ManagersManager(client)._download_diagnostic_artifact(self, task, output_path)


class GenericLogCollectStrategy(BaseLogCollectStrategy):
    """Use Manager-owned standard Redfish diagnostic collection behavior."""


class BaseUpdateStrategy(ABC):
    """OEM update hooks; action discovery and HTTP execution belong to the Manager."""

    def _discover_action_target(self, client: RedfishClient) -> str:
        from ..update import UpdateServiceManager

        return UpdateServiceManager._discover_simple_update_target(client)

    def build_body(
        self,
        image_uri: str,
        transfer_protocol: str = DEFAULT_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        from ..update import UpdateServiceManager

        return UpdateServiceManager._simple_update_body(image_uri, transfer_protocol, targets)

    @abstractmethod
    def execute(
        self,
        client: RedfishClient,
        image_uri: str,
        transfer_protocol: str = DEFAULT_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> RedfishResponse:
        from ..update import UpdateServiceManager

        return UpdateServiceManager(client)._execute_simple_update(
            self, image_uri, transfer_protocol, targets, **kwargs
        )


class GenericUpdateStrategy(BaseUpdateStrategy):
    """Keep the public update executor while using Manager-owned standard I/O."""

    def execute(
        self,
        client: RedfishClient,
        image_uri: str,
        transfer_protocol: str = DEFAULT_UPDATE_PROTOCOL,
        targets: Optional[list] = None,
        **kwargs: Any,
    ) -> RedfishResponse:
        return super().execute(client, image_uri, transfer_protocol, targets, **kwargs)
