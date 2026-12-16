"""
Base OEM extractor and the generic (standard Redfish) implementation.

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
from typing import TYPE_CHECKING, Any, List, Optional

if TYPE_CHECKING:
    from ...models.drive import Drive
    from ...models.managers import Manager
    from ...models.oem import Oem
    from ...models.thermal import Fan, Thermal

logger = logging.getLogger(__name__)
GENERIC_OEM_VENDOR = "generic"
FIREWALL_RESOURCE = "Firewall"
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
            link = getattr(manager.oem.bmc, name, None)
            if link is not None and link.odata_id:
                return link.odata_id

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
            link = block.get(name)
            if isinstance(link, dict) and link.get("@odata.id"):
                return link["@odata.id"]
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
