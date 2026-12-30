"""
Shared helpers for fetching log services and their entries.

Used by both :mod:`redfish_sdk.managers.systems` and
:mod:`redfish_sdk.managers.managers` so the two log services share the
same behaviour: missing-LogServices guard, dynamic LogService URL
discovery (no path concatenation), and log_id auto-selection.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, List, Optional, Union

from .._redaction import redact_for_log
from ..exceptions import (
    RedfishException,
    RedfishNotFoundError,
    RedfishValidationError,
)
from ..models.common import Link
from ..models.logs import Log, LogEntry, find_action_target
from ..models.task import Task

if TYPE_CHECKING:
    from ..client import RedfishClient

logger = logging.getLogger(__name__)


def require_log_services_link(
    parent_resource: object,
    parent_name: str,
) -> str:
    """
    Extract ``LogServices.@odata.id`` from a System/Manager resource, raising
    a clear error when the BMC did not advertise a LogServices link at all.

    The ``Optional[Link]`` typing on ``System.log_services`` / ``Manager.log_services``
    reflects the Redfish spec: ``LogServices`` is an optional sub-resource and
    some lightweight BMCs (or disabled audit roles) genuinely omit it. Without
    this guard, callers crash with a bare ``AttributeError: 'NoneType' object``
    that doesn't reveal which BMC capability is missing.

    Args:
        parent_resource: A System or Manager instance with a ``log_services`` attr.
        parent_name: Human label for the error message (e.g. ``"System 1"``).

    Returns:
        The ``@odata.id`` of the LogServices collection.

    Raises:
        RedfishException: 404 when the parent resource does not expose
            LogServices.
    """
    link = getattr(parent_resource, "log_services", None)
    odata_id = getattr(link, "odata_id", None) if link is not None else None
    if not odata_id:
        raise RedfishException(
            404,
            f"{parent_name} does not expose a LogServices collection "
            f"(BMC returned no `LogServices` link on the resource)",
        )
    return odata_id


def resolve_log_service(
    client: RedfishClient,
    log_services_odata_id: str,
    log_id: Optional[str],
) -> Log:
    """
    Resolve a single :class:`Log` resource by ID or auto-select when only one.

    Both branches discover the real per-LogService ``@odata.id`` by listing
    the parent ``LogServices`` collection and matching by ``Log.id`` —
    never assume the URL is ``f"{log_services_odata_id}/{log_id}"``. Some
    vendors (e.g. Huawei iBMC OEM logs) publish a non-standard child path,
    so trusting the collection link is the only correct approach.

    Args:
        client: RedfishClient instance (used to fetch the LogServices collection).
        log_services_odata_id: ``@odata.id`` of the parent ``LogServices`` collection.
        log_id: Explicit log service ID, or None to auto-select the sole member.

    Raises:
        RedfishException: 404 when the collection is empty.
        RedfishValidationError: When ``log_id`` is None and multiple members exist.
        RedfishNotFoundError: When the requested ``log_id`` is not present.
    """
    services = client._get_collection(log_services_odata_id, Log)
    if not services:
        raise RedfishException(
            404, f"No log services found under {log_services_odata_id}"
        )

    if log_id is None:
        if len(services) > 1:
            raise RedfishValidationError(
                f"Multiple log services found, please specify log_id. "
                f"Available: {_describe_services(services)}"
            )
        return services[0]

    # Explicit log_id — accept either the ``Log.id`` or the full
    # ``@odata.id`` so callers can disambiguate duplicate ids. Matching the
    # collection member avoids rebuilding the URL by string concatenation.
    matches = [
        s for s in services if s.id == log_id or s.odata_id == log_id
    ]
    if not matches:
        raise RedfishNotFoundError(
            f"{log_services_odata_id}/{log_id} "
            f"(no log service with id or @odata.id={log_id!r}; "
            f"available={_describe_services(services)})"
        )
    if len(matches) > 1:
        # Duplicate ``Log.id`` — the caller must pass the full @odata.id.
        raise RedfishValidationError(
            f"Multiple log services share id={log_id!r}; "
            f"please pass the full @odata.id instead. "
            f"Candidates: {[s.odata_id for s in matches if s.odata_id]}"
        )
    return matches[0]


def _describe_services(services: List[Log]) -> List[str]:
    """
    Render log services as ``id`` when unique, else ``id (@odata.id)``.

    Some BMCs publish several services with the same ``Log.id`` (e.g. one
    on the System side and one on the Manager side). In that case a bare id
    list is ambiguous, so we surface the full ``@odata.id`` to help callers
    pick the right one.
    """
    seen: dict = {}
    for s in services:
        if s.id:
            seen[s.id] = seen.get(s.id, 0) + 1
    labels: List[str] = []
    for s in services:
        if not s.id and not s.odata_id:
            continue
        if s.id and seen.get(s.id, 0) > 1 and s.odata_id:
            labels.append(f"{s.id} ({s.odata_id})")
        else:
            labels.append(s.id or s.odata_id)
    return labels


def fetch_log_entries(client: RedfishClient, log: Log) -> List[LogEntry]:
    """
    Fetch all LogEntry items under a Log resource.

    Strategy: always GET the Entries collection link from
    ``log.entries.odata_id`` (NOT a hard-coded ``/Entries`` suffix) and
    expand its members one by one via the shared ``_get_collection``
    helper.

    Returns an empty list when the LogService has no Entries link at all
    (some BMCs expose log services without entries, e.g. a disabled audit
    log).

    History — why we don't use ``?$expand=.($levels=1)``:
        An earlier prototype tried ``$expand`` first and fell back to per-entry
        GET only on 4xx errors or bare-link responses. Real-world testing
        against multiple BMCs showed that
        some servers **silently swallow** the query and return an empty
        ``Members`` collection with ``Members@odata.count: 0`` even when
        actual entries exist. There is no reliable wire-level signal that
        distinguishes "BMC genuinely has no entries" from "BMC broke
        expand"; both look like the same valid Redfish empty collection.
        Per-entry GET via ``_get_collection`` is the only behaviour that
        is correct across every BMC we have seen. Callers needing more
        throughput can parallelise externally.
    """
    if not log.entries or not log.entries.odata_id:
        logger.debug("Log %s has no Entries link", log.odata_id)
        return []

    return client._get_collection(log.entries.odata_id, LogEntry)

DEFAULT_DIAGNOSTIC_DATA_TYPE = "Manager"
COLLECT_ACTION = "#LogService.CollectDiagnosticData"
DOWNLOAD_ACTION = "#LogService.DownloadLog"
DEFAULT_DOWNLOAD_EXPORT_TYPE = "URI"


def resolve_log_action_target(log: Log, action_name: str = DOWNLOAD_ACTION) -> Optional[str]:
    """Return the advertised target of ``action_name`` on a LogService.

    Looks the action up in the resource's own ``Actions`` block (standard and
    OEM layouts) instead of building ``.../Actions/<name>`` by concatenation,
    because vendors publish vendor-specific target paths.
    """
    return find_action_target(getattr(log, "actions", None), action_name)


def build_download_body(
    content: Optional[str] = None,
    export_type: Optional[str] = None,
) -> dict:
    """Build the POST body of a log-download action.

    An empty body asks the BMC to stream the log over HTTPS. ``content`` names
    a destination (remote ``proto://user:pwd@host/dir/file`` or local
    ``/tmp/file``); ``Type`` then defaults to ``URI`` and cannot be sent on its
    own — a body carrying only ``Type`` is rejected locally instead of being
    silently ignored by the BMC.
    """
    if content is None:
        if export_type is not None:
            raise RedfishValidationError(
                "export_type requires content: the download body needs a Content "
                "destination; omit both to stream the log over HTTPS"
            )
        return {}
    if not isinstance(content, str) or not content.strip():
        raise RedfishValidationError("content must be a non-empty destination string")
    return {"Content": content, "Type": export_type or DEFAULT_DOWNLOAD_EXPORT_TYPE}


def download_log_via_action(
    client: RedfishClient,
    log: Union[Log, str],
    *,
    output_path: Optional[str] = None,
    content: Optional[str] = None,
    export_type: Optional[str] = None,
    action_name: str = DOWNLOAD_ACTION,
) -> bytes | str:
    """POST a log-download action and return the body (or the written path).

    Args:
        client: Active :class:`RedfishClient`.
        log: A :class:`Log` resource or its ``@odata.id`` URI.
        output_path: Optional local file or directory path to save the payload.
        content: Optional destination URI/path for BMC-side export; omit for
            direct HTTPS streaming.
        export_type: Optional ``Type`` field paired with ``content`` (defaults
            to ``URI``).
        action_name: Action key to resolve (defaults to ``#LogService.DownloadLog``).

    Raises:
        RedfishValidationError: When ``log`` is invalid, the log service does
            not advertise the action, or ``export_type`` is given without
            ``content``.
        RedfishException: On non-2xx HTTP responses from the action.
    """
    body = build_download_body(content, export_type)
    if isinstance(log, str):
        log_uri = log.strip()
        if not log_uri:
            raise RedfishValidationError(
                "log must be a Log resource or a non-empty LogService @odata.id URI"
            )
        if not log_uri.startswith("/") and not log_uri.lower().startswith(
            ("http://", "https://")
        ):
            # A bare ``Id`` (``"SOL"``) cannot be resolved without knowing the
            # parent System/Manager, and building the URL by concatenation is
            # exactly what this helper avoids. Fail fast with guidance instead
            # of issuing a request against a bogus relative path.
            raise RedfishValidationError(
                f"log must be a Log resource or a LogService @odata.id URI "
                f"(got {log_uri!r}); pass the resource returned by "
                f"get_system_log_service()/get_manager_log_service() or its "
                f"full @odata.id"
            )
        log_resource = client._http_client.get(log_uri, Log)
        refetched = True
    elif isinstance(log, Log):
        log_resource = log
        refetched = False
    else:
        raise RedfishValidationError(
            f"Expected a Log resource or @odata.id URI, got {type(log).__name__}"
        )

    target = resolve_log_action_target(log_resource, action_name)
    if not target and not refetched:
        # Collection members may omit the Actions block that the single
        # LogService resource carries (see SystemsManager.log_service), so
        # re-read the resource itself before declaring the action missing.
        odata_id = getattr(log_resource, "odata_id", None)
        if odata_id:
            log_resource = client._http_client.get(odata_id, Log)
            target = resolve_log_action_target(log_resource, action_name)
    if not target:
        log_label = getattr(log_resource, "id", None) or getattr(
            log_resource, "odata_id", None
        )
        raise RedfishValidationError(
            f"Log service {log_label!r} does not expose the "
            f"{action_name} action"
        )
    logger.info(
        "POST %s -> %s body=%s",
        action_name,
        redact_for_log(target),
        redact_for_log(body),
    )
    return client._http_client.download_via_post(target, output_path, raw_body=body)


def _serialise_messages(messages) -> list:
    """
    Convert a Task's ``Messages`` list to plain dicts, preserving the fields
    an operator needs to diagnose a failed collection.
    """
    out = []
    if not messages:
        return out
    for m in messages:
        # ``Message`` model — pydantic ``.model_dump`` if available, else best-
        # effort attribute copy.
        if hasattr(m, "model_dump"):
            try:
                out.append(m.model_dump(by_alias=True, exclude_none=True))
                continue
            except Exception:  # noqa: BLE001
                pass
        out.append({
            "MessageId": getattr(m, "message_id", None),
            "Message": getattr(m, "message", None),
            "Severity": getattr(m, "severity", None),
            "Resolution": getattr(m, "resolution", None),
        })
    return out


def _format_failure_message(
    task_id: str, state: str, status: str, messages
) -> str:
    """Build a human-readable one-line summary used as the exception text."""
    serialised = _serialise_messages(messages)
    highlights = []
    for m in serialised[-3:]:  # last few messages are usually the most useful
        mid = m.get("MessageId") or ""
        msg = m.get("Message") or ""
        if mid or msg:
            highlights.append(f"{mid}: {msg}".strip(": "))
    tail = f" | {' | '.join(highlights)}" if highlights else ""
    return (
        f"Diagnostic data collection task {task_id} did not succeed: "
        f"state={state!r}, status={status!r}{tail}"
    )


# Substrings inside ``Payload.TargetUri`` that identify a diagnostic-data
# collection task published on the standard TaskService.
_COLLECT_TARGET_HINTS = (
    "CollectDiagnosticData",
    "CollectAllLog",
    "LogServices.Dump",
)


def _looks_like_collect_task(task: Task) -> bool:
    """
    Heuristic: does this Task's Payload target a log-collection action?

    Reads typed :class:`Task` fields (``payload.target_uri`` / ``name``) —
    no raw-dict indexing.
    """
    target = ""
    if task.payload and task.payload.target_uri:
        target = task.payload.target_uri
    if target and any(h in target for h in _COLLECT_TARGET_HINTS):
        return True
    # Fallback: the Task's ``Name`` sometimes reveals it (e.g. Inspur uses
    # "One-click log collection task").
    name = (task.name or "").lower()
    return "log collect" in name or "diagnostic" in name


def _resolve_task_log_entry(
    client: RedfishClient,
    task: Task,
) -> Optional[LogEntry]:
    """
    Best-effort resolution of the LogEntry a collection task produced.

    Strategy:
    1. If the task itself already carries ``AdditionalDataURI`` (some BMCs
       inline it), wrap it into a synthetic LogEntry.
    2. Otherwise inspect the task's ``Payload`` / ``Links.CreatedResources``
       for a log-entry link and GET it as a :class:`LogEntry`.

    Returns ``None`` when nothing can be resolved; callers then raise a
    descriptive error.
    """
    from ..exceptions import RedfishException

    # Follow a linked log entry when advertised via Links.CreatedResources
    # or a URI-valued task message argument. Payload.TargetUri describes the
    # mutation target and must not be mistaken for a produced resource.
    candidate_links: List[Link] = []
    if task.links and task.links.created_resources:
        candidate_links.extend(task.links.created_resources)
    for message in task.messages or []:
        for value in message.message_args or []:
            if _is_uri(value) and "/Entries/" in value:
                candidate_links.append(Link(**{"@odata.id": value}))

    for link in candidate_links:
        if not link.odata_id:
            continue
        try:
            return client._http_client.get(link.odata_id, LogEntry)
        except RedfishException:
            continue
    return None


_ARTIFACT_KEYS = {
    "additionaldatauri",
    "downloaduri",
    "diagnosticdatauri",
}
_ARCHIVE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".gz", ".zip", ".7z")


def _task_versions(client: RedfishClient, task: Task) -> List[Task]:
    """Return the caller's Task plus a fresh Task resource when available."""
    versions = [task]
    if not task.odata_id:
        return versions
    try:
        full = client._http_client.get(task.odata_id, Task)
    except Exception as exc:  # noqa: BLE001 - artifact discovery is best-effort
        logger.debug("Could not refresh diagnostic Task %s: %s", task.odata_id, exc)
        return versions
    versions.append(_merge_task_context(task, full))
    return versions


def _merge_task_context(source: Task, target: Task) -> Task:
    """Carry initial-response and artifact context into a polled Task."""
    for field in (
        "additional_data_uri",
        "task_monitor",
        "payload",
        "links",
        "initial_http_status",
        "initial_location",
        "initial_content_location",
        "initial_retry_after",
        "source_log_service_uri",
    ):
        if getattr(target, field, None) is None:
            setattr(target, field, getattr(source, field, None))
    return target


def _direct_task_artifact_uri(task: Task) -> Optional[str]:
    if task.additional_data_uri:
        return task.additional_data_uri
    payload_uri = _payload_artifact_uri(task)
    if payload_uri:
        return payload_uri
    if (
        task.initial_content_location
        and not _is_task_tracking_uri(task.initial_content_location)
    ):
        return task.initial_content_location
    if (
        task.initial_location
        and not _is_task_tracking_uri(task.initial_location)
        and task.initial_http_status != 202
    ):
        return task.initial_location
    for message in task.messages or []:
        for value in message.message_args or []:
            if _looks_like_artifact_uri(value):
                return value
    return None


def _payload_artifact_uri(task: Task) -> Optional[str]:
    """Read an artifact URI advertised in ``Task.Payload.HttpHeaders``."""
    if not task.payload or not task.payload.http_headers:
        return None
    for header in task.payload.http_headers:
        name, separator, value = header.partition(":")
        if not separator or name.strip().lower() not in {
            "content-location",
            "location",
        }:
            continue
        uri = value.strip()
        if _is_uri(uri) and not _is_task_tracking_uri(uri):
            return uri
    return None


def _task_monitor_artifact_uri(
    client: RedfishClient, task: Task
) -> Optional[str]:
    monitor = task.task_monitor
    if not monitor or (
        task.odata_id and monitor.rstrip("/") == task.odata_id.rstrip("/")
    ):
        return None
    try:
        response = client._http_client._request("GET", monitor)
    except Exception as exc:  # noqa: BLE001 - monitor may expire after completion
        logger.debug("Could not inspect diagnostic task monitor %s: %s", monitor, exc)
        return None
    if not 200 <= response.status_code < 300:
        return None
    content_location = response.headers.get("Content-Location")
    if content_location:
        return content_location
    location = response.headers.get("Location")
    if location and not _is_task_tracking_uri(location):
        return location
    try:
        return _find_named_artifact_uri(response.json())
    except (TypeError, ValueError):
        return None


def _find_named_artifact_uri(value: Any) -> Optional[str]:
    if isinstance(value, dict):
        for key, item in value.items():
            normalized = "".join(ch for ch in str(key).lower() if ch.isalnum())
            if normalized in _ARTIFACT_KEYS and _is_uri(item):
                return item
        for item in value.values():
            found = _find_named_artifact_uri(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _find_named_artifact_uri(item)
            if found:
                return found
    return None


def _latest_resulting_log_entry(
    client: RedfishClient, task: Task
) -> Optional[LogEntry]:
    """Find the newest downloadable entry under the task's source LogService."""
    from ..exceptions import RedfishException
    from ..models.logs import Log

    log_service_uri = task.source_log_service_uri
    if not log_service_uri:
        target = task.payload and task.payload.target_uri
        if (
            not target
            or "CollectDiagnosticData" not in target
            or "/Actions/" not in target
        ):
            return None
        log_service_uri = target.split("/Actions/", 1)[0]
    try:
        log_service = client._http_client.get(log_service_uri, Log)
    except RedfishException:
        return None
    if not log_service.entries or not log_service.entries.odata_id:
        return None
    try:
        entries = client._get_collection(log_service.entries.odata_id, LogEntry)
    except RedfishException:
        return None
    downloadable = [entry for entry in entries if entry.additional_data_uri]
    task_started = _parse_redfish_timestamp(task.start_time)
    if task_started is not None:
        recent = [
            entry for entry in downloadable
            if (
                (
                    created := _parse_redfish_timestamp(
                        entry.created or entry.event_timestamp
                    )
                ) is not None
                and created >= task_started
            )
        ]
        if recent:
            downloadable = recent
        elif downloadable:
            logger.debug(
                "No diagnostic LogEntry timestamp matched Task %s start time; "
                "falling back to the newest entry advertising AdditionalDataURI",
                task.odata_id or task.id,
            )
    if not downloadable:
        return None
    downloadable.sort(
        key=lambda entry: entry.created or entry.event_timestamp or "",
        reverse=True,
    )
    return downloadable[0]


def _is_uri(value: Any) -> bool:
    return isinstance(value, str) and (
        value.startswith("/")
        or value.startswith("http://")
        or value.startswith("https://")
    )


def _looks_like_artifact_uri(value: Any) -> bool:
    if not _is_uri(value):
        return False
    path = str(value).split("?", 1)[0].lower()
    return path.endswith(_ARCHIVE_SUFFIXES)


def _is_task_tracking_uri(uri: str) -> bool:
    path = uri.split("?", 1)[0]
    return "/TaskService/Tasks/" in path or "/TaskService/TaskMonitors/" in path


def _parse_redfish_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed
