"""
Log service models.

"""
from __future__ import annotations

from typing import Any, Dict, Optional

from pydantic import Field, field_validator

from .actions import ActionDescriptor, ActionMap
from .common import Entity, Link, Status


def _descriptor_target(entry: Any) -> Optional[str]:
    """Return a usable ``target`` URI from one action descriptor, else ``None``."""
    if not isinstance(entry, dict):
        return None
    target = entry.get("target")
    if isinstance(target, str) and target.strip():
        return target
    return None


def find_action_target(actions: Any, name: str) -> Optional[str]:
    """Resolve an action ``target`` across the layouts BMCs publish in the field.

    ``name`` is the full action name, e.g. ``"#LogService.DownloadLog"``. The
    layouts are probed in this order:

    1. ``Actions[<name>]`` — the standard position.
    2. ``Actions.Oem[<name>]`` — OEM action published directly under ``Oem``.
    3. ``Actions.Oem.<vendor>[<name>]`` — OEM action nested one level deeper.

    Accepts a plain dict or any pydantic model exposing ``model_dump`` (e.g.
    :class:`LogActions`). Returns ``None`` when the action is absent or carries
    no usable target, so callers must never build the URL by concatenation.
    """
    if actions is None:
        return None
    if isinstance(actions, dict):
        mapping: Any = actions
    elif hasattr(actions, "model_dump"):
        mapping = actions.model_dump(by_alias=True, exclude_none=True)
    else:
        return None
    if not isinstance(mapping, dict):
        return None

    target = _descriptor_target(mapping.get(name))
    if target:
        return target

    oem = mapping.get("Oem")
    if not isinstance(oem, dict):
        return None
    target = _descriptor_target(oem.get(name))
    if target:
        return target
    for inner in oem.values():
        if isinstance(inner, dict):
            target = _descriptor_target(inner.get(name))
            if target:
                return target
    return None


class LogActions(ActionMap):
    clear_log: Optional[ActionDescriptor] = Field(None, alias="#LogService.ClearLog")
    collect_diagnostic_data: Optional[ActionDescriptor] = Field(
        None, alias="#LogService.CollectDiagnosticData"
    )
    #: Vendor extension on most BMCs (DMTF defines no DownloadLog action);
    #: still published under the standard ``Actions`` key by several vendors.
    download_log: Optional[ActionDescriptor] = Field(None, alias="#LogService.DownloadLog")

    @field_validator(
        "clear_log", "collect_diagnostic_data", "download_log", mode="before"
    )
    @classmethod
    def valid_descriptor(cls, value: Any) -> Any:
        return value if isinstance(value, (dict, ActionDescriptor)) else None

    def action_target(self, name: str) -> Optional[str]:
        """Return the invocation target for ``name`` (standard or OEM layout)."""
        return find_action_target(self, name)


class Log(Entity):
    """
    Represents a log service on a system or manager.
    Endpoint: /redfish/v1/Systems/{id}/LogServices/{logId}
              /redfish/v1/Managers/{id}/LogServices/{logId}

    """
    date_time: Optional[str] = Field(None, alias="DateTime")
    date_time_local_offset: Optional[str] = Field(None, alias="DateTimeLocalOffset")
    entries: Optional[Link] = Field(None, alias="Entries")
    log_entry_type: Optional[str] = Field(None, alias="LogEntryType")
    max_number_of_records: Optional[int] = Field(None, alias="MaxNumberOfRecords")
    overwrite_policy: Optional[str] = Field(None, alias="OverWritePolicy")
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")
    status: Optional[Status] = Field(None, alias="Status")
    # Vendor extension block — the only spec-legal place for SOL-style
    # serial-source configuration that has no standard property.
    oem: Optional[Dict[str, Any]] = Field(None, alias="Oem")
    # Redfish Actions block (e.g. #LogService.ClearLog).
    actions: Optional[LogActions] = Field(None, alias="Actions")


class LogEntry(Entity):
    """
    A single log entry within a log service.
    Endpoint: /redfish/v1/Systems/{id}/LogServices/{logId}/Entries/{entryId}

    """
    created: Optional[str] = Field(None, alias="Created")
    entry_code: Optional[str] = Field(None, alias="EntryCode")
    entry_type: Optional[str] = Field(None, alias="EntryType")
    message: Optional[str] = Field(None, alias="Message")
    message_args: Optional[list] = Field(None, alias="MessageArgs")
    message_id: Optional[str] = Field(None, alias="MessageId")
    oem_log_entry_code: Optional[str] = Field(None, alias="OemLogEntryCode")
    oem_record_format: Optional[str] = Field(None, alias="OemRecordFormat")
    sensor_number: Optional[int] = Field(None, alias="SensorNumber")
    sensor_type: Optional[str] = Field(None, alias="SensorType")
    severity: Optional[str] = Field(None, alias="Severity")
    vendor_code: Optional[str] = Field(None, alias="VendorCode")
    status: Optional[Status] = Field(None, alias="Status")
    # DMTF v1.4 optional fields commonly needed for
    # compliance checks (e.g. bmc_autotest managers_004*_*_log_check.py).
    # ``odata_id`` / ``odata_type`` are already inherited from Entity.
    event_timestamp: Optional[str] = Field(None, alias="EventTimestamp")
    diagnostic_data_size_bytes: Optional[int] = Field(
        None, alias="DiagnosticDataSizeBytes"
    )
    # URI of the diagnostic data artifact produced by
    # ``#LogService.CollectDiagnosticData``. Present on the log entry the
    # collection task creates once the bundle is ready.
    additional_data_uri: Optional[str] = Field(None, alias="AdditionalDataURI")
