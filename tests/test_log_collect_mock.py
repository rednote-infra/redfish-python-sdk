"""
Unit tests for out-of-band diagnostic log collection + download.

Pure-stdlib (``unittest``) tests — no pytest required. Run with:

    python -m unittest tests.test_log_collect_mock -v

Covers:
  - collect_diagnostic_data: action discovery, vendor default body,
    explicit type override, oem_params merge, missing-action error.
  - download_diagnostic_data: URI resolution from Task/LogEntry, bytes vs
    file output, missing-URI error.
  - collect_and_download_diagnostic_data: end-to-end chaining and task
    failure handling.
  - Multi-vendor strategy registration + generic fallback.
  - RedfishHttpClient.download: relative/absolute URI, bytes and file modes.
  - LogEntry.additional_data_uri model field.

These tests never hit a real BMC; HTTP calls are stubbed on the client.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from typing import Any, Dict, List
from unittest.mock import patch

import requests

from redfish_sdk import (
    LogCollectFailedError,
    LogEntry,
    RedfishClient,
    RedfishValidationError,
)
from redfish_sdk.exceptions import RedfishException, RedfishNotFoundError
from redfish_sdk.managers.oem_extractors import (
    EnginetechLogCollectStrategy,
    GenericLogCollectStrategy,
    H3cLogCollectStrategy,
    IeitLogCollectStrategy,
    InspurLogCollectStrategy,
    LenovoLogCollectStrategy,
    LogCollectStrategyRegistry,
    SmoothcomputeLogCollectStrategy,
    VendorDetector,
    XFusionLogCollectStrategy,
    ZteLogCollectStrategy,
)
from redfish_sdk.models.common import Link
from redfish_sdk.models.logs import Log
from redfish_sdk.models.managers import Manager
from redfish_sdk.models.systems import System
from redfish_sdk.models.task import Message, Task

# Fixed dummy credentials — these tests are fully offline (all HTTP calls are
# stubbed), so they must never depend on env vars or reach a real BMC.
MOCK_HOST = "mock-bmc-host"
MOCK_USER = "mock-user"
MOCK_PASSWORD = "mock-password"

COLLECT_TARGET = (
    "/redfish/v1/Managers/1/LogServices/Log1/Actions/"
    "LogService.CollectDiagnosticData"
)


def _make_client() -> RedfishClient:
    return RedfishClient(host=MOCK_HOST, username=MOCK_USER, password=MOCK_PASSWORD)


class _CallRecorder:
    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []

    def record(self, **kwargs: Any) -> None:
        self.calls.append(kwargs)

    @property
    def last(self) -> Dict[str, Any]:
        assert self.calls, "no call recorded"
        return self.calls[-1]


def _stub_manager(client: RedfishClient) -> None:
    manager = Manager.model_construct(
        id="1",
        odata_id="/redfish/v1/Managers/1",
        log_services=Link(**{"@odata.id": "/redfish/v1/Managers/1/LogServices"}),
    )
    client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]


def _stub_log_service(client: RedfishClient, *, actions) -> None:
    log = Log.model_construct(
        id="Log1",
        odata_id="/redfish/v1/Managers/1/LogServices/Log1",
        actions=actions,
    )
    client._get_collection = (  # type: ignore[assignment]
        lambda odata_id, mc: [log] if mc is Log else []
    )


def _install_get_dispatch(client: RedfishClient, fetch) -> None:
    """
    Wire both ``_http_client.get_raw`` and ``_http_client.get`` to a single
    ``fetch(path) -> dict`` callable so a test can describe the BMC as a
    URL→JSON map exactly once.

    - ``.get_raw(path)`` returns the dict as-is.
    - ``.get(path, ModelClass)`` runs ``ModelClass.model_validate(dict)`` so
      strategies that switched from ``get_raw`` to typed ``get`` (see
      ``models/log_collect.py``) work transparently.
    """
    def _get_raw(path):
        return fetch(path)

    def _get(path, model_class):
        return model_class.model_validate(fetch(path))

    client._http_client.get_raw = _get_raw  # type: ignore[assignment]
    client._http_client.get = _get  # type: ignore[assignment]


# Track VendorDetector.detect overrides so tearDown can restore the original.
_ORIGINAL_DETECT = VendorDetector.detect


def _force_vendor(vendor: str) -> None:
    VendorDetector.detect = classmethod(lambda cls, c: vendor)  # type: ignore[assignment]


def _restore_vendor() -> None:
    VendorDetector.detect = _ORIGINAL_DETECT  # type: ignore[assignment]


class _FakeResponse:
    """Minimal stand-in for requests.Response used by download tests."""

    class _Req:
        method = "GET"

    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status_code = status
        self.headers: Dict[str, str] = {}
        self.request = self._Req()

    @property
    def content(self) -> bytes:
        return self._body

    def iter_content(self, chunk_size: int = 65536):
        yield self._body

    @property
    def text(self) -> str:
        return ""


class VendorRestoreMixin(unittest.TestCase):
    """Restore VendorDetector.detect after every test that may override it."""

    def tearDown(self) -> None:  # noqa: D401
        _restore_vendor()


class TestH3cLogCollect(VendorRestoreMixin):
    """H3C uses Manager.Dump + Manager.GeneralDownload for SDS bundles."""

    _MANAGER = "/redfish/v1/Managers/1"
    _DUMP = f"{_MANAGER}/Actions/Oem/Public/Manager.Dump"
    _DOWNLOAD = f"{_MANAGER}/Actions/Oem/Public/Manager.GeneralDownload"
    _TASK = "/redfish/v1/TaskService/Tasks/9"

    @staticmethod
    def _manager_payload():
        return {
            "@odata.id": TestH3cLogCollect._MANAGER,
            "Id": "1",
            "Actions": {
                "Oem": {
                    "Public": {
                        "#Manager.Dump": {"target": TestH3cLogCollect._DUMP},
                        # H3C HDM 2.09 advertises this action but omits target.
                        "#Manager.GeneralDownload": {},
                    }
                }
            },
            "LogServices": {"@odata.id": f"{TestH3cLogCollect._MANAGER}/LogServices"},
        }

    def test_end_to_end_uses_h3c_sds_actions(self) -> None:
        client = _make_client()
        manager = Manager.model_validate(self._manager_payload())
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]
        _force_vendor("h3c")

        recorder = _CallRecorder()

        def post(path, model_class, body=None, raw_body=None):
            recorder.record(kind="collect", path=path, body=raw_body)
            return model_class.model_validate(
                {"Members": [{"@odata.id": self._TASK}]}
            )

        client._http_client.post = post  # type: ignore[assignment]
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id=task_id,
                odata_id=self._TASK,
                task_state="Completed",
                task_status="OK",
            )
        )

        def download_via_post(path, output_path=None, raw_body=None):
            recorder.record(
                kind="download", path=path, output_path=output_path, body=raw_body
            )
            return os.path.abspath(output_path)

        client._http_client.download_via_post = download_via_post  # type: ignore[assignment]

        path = client.collect_and_download_diagnostic_data(
            "/tmp/h3c-sds.tar.gz", reuse_existing=False
        )

        self.assertEqual(path, "/tmp/h3c-sds.tar.gz")
        self.assertEqual(recorder.calls[0]["path"], self._DUMP)
        self.assertEqual(
            recorder.calls[0]["body"],
            {
                "Type": "URI",
                "Content": "/mnt/sdmmc0p1/sds/bmc/dump.tar.gz",
            },
        )
        self.assertEqual(recorder.calls[1]["path"], self._DOWNLOAD)
        self.assertEqual(
            recorder.calls[1]["body"],
            {
                "TransferProtocol": "HTTPS",
                "Content": "/mnt/sdmmc0p1/sds/bmc/dump.tar.gz",
            },
        )
        client.close()

    def test_explicit_type_maps_to_h3c_log_type(self) -> None:
        strategy = H3cLogCollectStrategy()
        self.assertEqual(
            strategy.build_collect_body("EventLog"),
            {
                "Type": "URI",
                "Content": "/mnt/sdmmc0p1/sds/bmc/dump.tar.gz",
                "LogType": "EventLog",
            },
        )

    def test_missing_dump_action_raises_validation_error(self) -> None:
        client = _make_client()
        manager = Manager.model_validate({
            "@odata.id": self._MANAGER,
            "Id": "1",
            "Actions": {
                "Oem": {
                    "Public": {
                        "#Manager.GeneralDownload": {},
                    }
                }
            },
            "LogServices": {"@odata.id": f"{self._MANAGER}/LogServices"},
        })
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]
        _force_vendor("h3c")

        with self.assertRaisesRegex(RedfishValidationError, "#Manager.Dump"):
            client.collect_diagnostic_data()

        client.close()

    def test_dump_response_without_task_raises_validation_error(self) -> None:
        client = _make_client()
        manager = Manager.model_validate(self._manager_payload())
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]
        _force_vendor("h3c")
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, model_class, body=None, raw_body=None: (
                model_class.model_validate({"Members": []})
            )
        )

        with self.assertRaisesRegex(RedfishValidationError, "Task"):
            client.collect_diagnostic_data()

        client.close()

    def test_missing_download_action_raises_validation_error(self) -> None:
        client = _make_client()
        manager = Manager.model_validate({
            "@odata.id": self._MANAGER,
            "Id": "1",
            "Actions": {
                "Oem": {
                    "Public": {
                        "#Manager.Dump": {"target": self._DUMP},
                    }
                }
            },
            "LogServices": {"@odata.id": f"{self._MANAGER}/LogServices"},
        })
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]

        task = Task.model_construct(id="9", _h3c_manager_id="1")
        with self.assertRaisesRegex(
            RedfishValidationError, "#Manager.GeneralDownload"
        ):
            H3cLogCollectStrategy().download_artifact(client, task)

        client.close()

    def test_registry_contains_h3c_strategy(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("h3c"), H3cLogCollectStrategy
        )


# ---------------------------------------------------------------------------
# collect_diagnostic_data
# ---------------------------------------------------------------------------


class TestCollectDiagnosticData(VendorRestoreMixin):
    def test_generic_default_body(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")

        recorder = _CallRecorder()

        def fake_post(path, model_class, body=None, raw_body=None):
            recorder.record(path=path, raw_body=raw_body)
            return Task.model_construct(
                id="42", odata_id="/redfish/v1/TaskService/Tasks/42"
            )

        client._http_client.post = fake_post  # type: ignore[assignment]

        task = client.collect_diagnostic_data()
        self.assertEqual(recorder.last["path"], COLLECT_TARGET)
        self.assertEqual(recorder.last["raw_body"], {"DiagnosticDataType": "Manager"})
        self.assertEqual(task.id, "42")
        self.assertEqual(
            task.source_log_service_uri,
            "/redfish/v1/Managers/1/LogServices/Log1",
        )
        client.close()

    def test_explicit_type_overrides_default(self) -> None:
        client = _make_client()
        _force_vendor("xfusion")

        dump_target = "/redfish/v1/Managers/1/Actions/Oem/xFusion/Manager.Dump"
        manager = Manager.model_validate({
            "@odata.id": "/redfish/v1/Managers/1",
            "Id": "1",
            "Actions": {"Oem": {"xFusion": {"#Manager.Dump": {"target": dump_target}}}},
            "LogServices": {"@odata.id": "/redfish/v1/Managers/1/LogServices"},
        })
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]

        recorder = _CallRecorder()

        def fake_post(path, mc, body=None, raw_body=None):
            recorder.record(path=path, raw_body=raw_body)
            return Task.model_construct(id="1")

        client._http_client.post = fake_post  # type: ignore[assignment]

        client.collect_diagnostic_data(diagnostic_data_type="Manager")
        self.assertEqual(recorder.last["path"], dump_target)
        self.assertEqual(recorder.last["raw_body"]["Type"], "URI")
        self.assertTrue(recorder.last["raw_body"]["Content"].startswith("/tmp/web/"))
        self.assertNotIn("DiagnosticDataType", recorder.last["raw_body"])
        client.close()

    def test_oem_params_merged(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")

        recorder = _CallRecorder()

        def fake_post(path, mc, body=None, raw_body=None):
            recorder.record(raw_body=raw_body)
            return Task.model_construct(id="1")

        client._http_client.post = fake_post  # type: ignore[assignment]

        client.collect_diagnostic_data(oem_params={"OEMDiagnosticDataType": "Full"})
        self.assertEqual(recorder.last["raw_body"]["OEMDiagnosticDataType"], "Full")
        client.close()

    def test_missing_action_raises(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(client, actions=None)
        _force_vendor("generic")

        with self.assertRaises(RedfishValidationError) as ctx:
            client.collect_diagnostic_data()
        self.assertIn("collection action", str(ctx.exception))
        client.close()


# ---------------------------------------------------------------------------
# Multi-LogService resolution for CollectDiagnosticData
# ---------------------------------------------------------------------------


class TestMultiLogServiceResolution(VendorRestoreMixin):
    """Auto-selection + duplicate-id handling for collect_diagnostic_data."""

    @staticmethod
    def _stub_services(client, members, singles):
        """
        members: list[Log] returned by the collection listing.
        singles: dict[odata_id -> Log] returned by single-resource GET.
        """
        _stub_manager(client)
        client._get_collection = (  # type: ignore[assignment]
            lambda odata_id, mc: members if mc is Log else []
        )
        client._http_client.get = (  # type: ignore[assignment]
            lambda path, mc: singles[path]
        )
        _force_vendor("generic")

    def _member(self, log_id, url):
        return Log.model_construct(id=log_id, odata_id=url)

    def _single(self, log_id, url, *, supports):
        actions = (
            {"#LogService.CollectDiagnosticData": {"target": f"{url}/Actions/collect"}}
            if supports
            else None
        )
        return Log.model_construct(id=log_id, odata_id=url, actions=actions)

    def test_auto_selects_only_supported_service(self) -> None:
        client = _make_client()
        u_log = "/redfish/v1/Managers/1/LogServices/Log"
        u_audit = "/redfish/v1/Managers/1/LogServices/AuditLog"
        members = [self._member("Log", u_log), self._member("AuditLog", u_audit)]
        singles = {
            u_log: self._single("Log", u_log, supports=True),
            u_audit: self._single("AuditLog", u_audit, supports=False),
        }
        self._stub_services(client, members, singles)

        recorder = _CallRecorder()
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                recorder.record(path=path) or Task.model_construct(id="1")
            )
        )

        # log_id=None but only "Log" supports the action -> auto-selected.
        client.collect_diagnostic_data()
        self.assertEqual(recorder.last["path"], f"{u_log}/Actions/collect")
        client.close()

    def test_none_supported_raises(self) -> None:
        client = _make_client()
        u_a = "/redfish/v1/Managers/1/LogServices/A"
        u_b = "/redfish/v1/Managers/1/LogServices/B"
        members = [self._member("A", u_a), self._member("B", u_b)]
        singles = {
            u_a: self._single("A", u_a, supports=False),
            u_b: self._single("B", u_b, supports=False),
        }
        self._stub_services(client, members, singles)

        with self.assertRaises(RedfishValidationError) as ctx:
            client.collect_diagnostic_data()
        self.assertIn("No log service", str(ctx.exception))
        client.close()

    def test_multiple_supported_raises(self) -> None:
        client = _make_client()
        u_a = "/redfish/v1/Managers/1/LogServices/A"
        u_b = "/redfish/v1/Managers/1/LogServices/B"
        members = [self._member("A", u_a), self._member("B", u_b)]
        singles = {
            u_a: self._single("A", u_a, supports=True),
            u_b: self._single("B", u_b, supports=True),
        }
        self._stub_services(client, members, singles)

        with self.assertRaises(RedfishValidationError) as ctx:
            client.collect_diagnostic_data()
        self.assertIn("specify log_id", str(ctx.exception))
        client.close()

    def test_duplicate_id_resolved_by_odata_id(self) -> None:
        client = _make_client()
        # Two services share id "Log"; caller passes the full @odata.id.
        u1 = "/redfish/v1/Systems/1/LogServices/Log"
        u2 = "/redfish/v1/Managers/1/LogServices/Log"
        members = [self._member("Log", u1), self._member("Log", u2)]
        # Explicit log_id path uses resolve_log_service (no single GET needed);
        # the target comes from the matched member's actions.
        members[1].actions = {
            "#LogService.CollectDiagnosticData": {"target": f"{u2}/Actions/collect"}
        }
        _stub_manager(client)
        client._get_collection = (  # type: ignore[assignment]
            lambda odata_id, mc: members if mc is Log else []
        )
        _force_vendor("generic")

        recorder = _CallRecorder()
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                recorder.record(path=path) or Task.model_construct(id="1")
            )
        )

        client.collect_diagnostic_data(log_id=u2)
        self.assertEqual(recorder.last["path"], f"{u2}/Actions/collect")
        client.close()

    def test_duplicate_id_ambiguous_raises(self) -> None:
        client = _make_client()
        u1 = "/redfish/v1/Systems/1/LogServices/Log"
        u2 = "/redfish/v1/Managers/1/LogServices/Log"
        members = [self._member("Log", u1), self._member("Log", u2)]
        _stub_manager(client)
        client._get_collection = (  # type: ignore[assignment]
            lambda odata_id, mc: members if mc is Log else []
        )
        _force_vendor("generic")

        # Bare duplicate id -> ambiguous, must pass full @odata.id.
        with self.assertRaises(RedfishValidationError) as ctx:
            client.collect_diagnostic_data(log_id="Log")
        self.assertIn("full @odata.id", str(ctx.exception))
        client.close()


# ---------------------------------------------------------------------------
# download_diagnostic_data
# ---------------------------------------------------------------------------


class TestDownloadDiagnosticData(VendorRestoreMixin):
    def test_from_log_entry_bytes(self) -> None:
        client = _make_client()
        entry = LogEntry.model_construct(
            id="1", additional_data_uri="/redfish/v1/download/bundle.tar.gz"
        )

        recorder = _CallRecorder()

        def fake_download(uri, output_path=None, chunk_size=65536):
            recorder.record(uri=uri, output_path=output_path)
            return b"BUNDLE"

        client._http_client.download = fake_download  # type: ignore[assignment]

        data = client.download_diagnostic_data(entry)
        self.assertEqual(data, b"BUNDLE")
        self.assertEqual(recorder.last["uri"], "/redfish/v1/download/bundle.tar.gz")
        self.assertIsNone(recorder.last["output_path"])
        client.close()

    def test_from_task_resolves_uri(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_construct(
            id="42", odata_id="/redfish/v1/TaskService/Tasks/42"
        )

        # Generic strategy resolves via task's AdditionalDataURI (now typed).
        _install_get_dispatch(client, lambda path: {
            "Id": "42",
            "TaskState": "Completed",
            "AdditionalDataURI": "/redfish/v1/download/42.tar.gz",
        })

        recorder = _CallRecorder()

        def fake_download(uri, output_path=None, chunk_size=65536):
            recorder.record(uri=uri, output_path=output_path)
            return "/tmp/42.tar.gz"

        client._http_client.download = fake_download  # type: ignore[assignment]

        path = client.download_diagnostic_data(task, output_path="/tmp/42.tar.gz")
        self.assertEqual(path, "/tmp/42.tar.gz")
        self.assertEqual(recorder.last["uri"], "/redfish/v1/download/42.tar.gz")
        client.close()

    def test_from_completed_task_payload_location_header(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_validate({
            "Id": "3",
            "TaskState": "Completed",
            "TaskStatus": "OK",
            "Payload": {
                "HttpHeaders": [
                    "Location: /redfish/v1/Managers/Self/LogServices/"
                    "BMCDebugLogs/attachment",
                ],
            },
        })
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(
            recorder.last["uri"],
            "/redfish/v1/Managers/Self/LogServices/BMCDebugLogs/attachment",
        )
        client.close()

    def test_from_initial_response_body(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_construct(
            id="42",
            additional_data_uri="/redfish/v1/download/initial-body.tar.gz",
        )
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(
            recorder.last["uri"], "/redfish/v1/download/initial-body.tar.gz"
        )
        client.close()

    def test_from_initial_response_content_location(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_construct(
            id="42",
            initial_http_status=200,
            initial_content_location="/redfish/v1/download/initial.tar.gz",
        )
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri, output_path=output_path) or b"BUNDLE"
            )
        )

        data = client.download_diagnostic_data(task)

        self.assertEqual(data, b"BUNDLE")
        self.assertEqual(
            recorder.last["uri"], "/redfish/v1/download/initial.tar.gz"
        )
        client.close()

    def test_from_completed_task_message_argument(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_construct(
            id="42", odata_id="/redfish/v1/TaskService/Tasks/42"
        )
        _install_get_dispatch(client, lambda path: {
            "@odata.id": "/redfish/v1/TaskService/Tasks/42",
            "Id": "42",
            "TaskState": "Completed",
            "Messages": [{
                "MessageId": "LogService.1.0.DiagnosticDataReady",
                "MessageArgs": ["/redfish/v1/download/message.tar.gz"],
            }],
        })
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(
            recorder.last["uri"], "/redfish/v1/download/message.tar.gz"
        )
        client.close()

    def test_from_task_monitor_response(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task = Task.model_construct(
            id="42",
            task_monitor="/redfish/v1/TaskService/TaskMonitors/42",
        )
        monitor_response = requests.Response()
        monitor_response.status_code = 200
        monitor_response._content = json.dumps({
            "AdditionalDataURI": "/redfish/v1/download/monitor.tar.gz",
        }).encode()
        monitor_response.headers["Content-Type"] = "application/json"
        client._http_client._request = (  # type: ignore[assignment]
            lambda method, path, **kwargs: monitor_response
        )
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(
            recorder.last["uri"], "/redfish/v1/download/monitor.tar.gz"
        )
        client.close()

    def test_from_latest_resulting_log_entry(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task_uri = "/redfish/v1/TaskService/Tasks/42"
        log_uri = "/redfish/v1/Managers/Self/LogServices/BMCDebugLogs"
        entries_uri = f"{log_uri}/Entries"
        action_uri = f"{log_uri}/Actions/LogService.CollectDiagnosticData"
        task = Task.model_construct(id="42", odata_id=task_uri)

        def fetch(path):
            if path == task_uri:
                return {
                    "@odata.id": task_uri,
                    "Id": "42",
                    "TaskState": "Completed",
                    "StartTime": "2026-10-27T06:20:00Z",
                    "Payload": {"TargetUri": action_uri},
                }
            if path == log_uri:
                return {
                    "@odata.id": log_uri,
                    "Id": "BMCDebugLogs",
                    "Entries": {"@odata.id": entries_uri},
                }
            raise AssertionError(f"Unexpected GET {path}")

        _install_get_dispatch(client, fetch)
        client._get_collection = (  # type: ignore[assignment]
            lambda path, model: [
                LogEntry.model_construct(
                    id="old",
                    created="2026-10-27T06:00:00Z",
                    additional_data_uri="/redfish/v1/download/old.tar.gz",
                ),
                LogEntry.model_construct(
                    id="new",
                    created="2026-10-27T06:20:44Z",
                    additional_data_uri="/redfish/v1/download/new.tar.gz",
                ),
            ] if path == entries_uri and model is LogEntry else []
        )
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(recorder.last["uri"], "/redfish/v1/download/new.tar.gz")
        client.close()

    def test_from_resulting_log_entry_without_created_timestamp(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        task_uri = "/redfish/v1/TaskService/Tasks/42"
        log_uri = "/redfish/v1/Managers/Self/LogServices/BMCDebugLogs"
        entries_uri = f"{log_uri}/Entries"
        action_uri = f"{log_uri}/Actions/LogService.CollectDiagnosticData"
        task = Task.model_construct(id="42", odata_id=task_uri)

        def fetch(path):
            if path == task_uri:
                return {
                    "@odata.id": task_uri,
                    "Id": "42",
                    "TaskState": "Completed",
                    "StartTime": "2026-10-27T06:20:00Z",
                    "Payload": {"TargetUri": action_uri},
                }
            if path == log_uri:
                return {
                    "@odata.id": log_uri,
                    "Id": "BMCDebugLogs",
                    "Entries": {"@odata.id": entries_uri},
                }
            raise AssertionError(f"Unexpected GET {path}")

        _install_get_dispatch(client, fetch)
        client._get_collection = (  # type: ignore[assignment]
            lambda path, model: [
                LogEntry.model_construct(
                    id="diagnostic-42",
                    additional_data_uri="/redfish/v1/download/diagnostic.tar.gz",
                ),
            ] if path == entries_uri and model is LogEntry else []
        )
        recorder = _CallRecorder()
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: (
                recorder.record(uri=uri) or b"BUNDLE"
            )
        )

        client.download_diagnostic_data(task)

        self.assertEqual(
            recorder.last["uri"],
            "/redfish/v1/download/diagnostic.tar.gz",
        )
        client.close()

    def test_missing_uri_raises(self) -> None:
        client = _make_client()
        entry = LogEntry.model_construct(id="1", additional_data_uri=None)
        with self.assertRaises(RedfishValidationError) as ctx:
            client.download_diagnostic_data(entry)
        self.assertIn("AdditionalDataURI", str(ctx.exception))
        client.close()


# ---------------------------------------------------------------------------
# collect_and_download_diagnostic_data
# ---------------------------------------------------------------------------


class TestCollectAndDownload(VendorRestoreMixin):
    def test_end_to_end(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")

        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: Task.model_construct(id="7")
        )
        completed = Task.model_construct(
            id="7",
            odata_id="/redfish/v1/TaskService/Tasks/7",
            task_state="Completed",
            task_status="OK",
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: completed
        )
        # Generic download resolves AdditionalDataURI from the task body.
        _install_get_dispatch(client, lambda path: {
            "Id": "7", "TaskState": "Completed",
            "AdditionalDataURI": "/redfish/v1/download/7.tar.gz",
        })
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: os.path.abspath(output_path)
        )

        path = client.collect_and_download_diagnostic_data("/tmp/7.tar.gz")
        self.assertEqual(path, os.path.abspath("/tmp/7.tar.gz"))
        client.close()

    def test_task_failure_raises(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")

        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: Task.model_construct(id="9")
        )
        failed = Task.model_construct(
            id="9", task_state="Exception", task_status="Warning"
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: failed
        )

        with self.assertRaises(RedfishException) as ctx:
            client.collect_and_download_diagnostic_data("/tmp/9.tar.gz")
        self.assertIn("did not succeed", str(ctx.exception))
        client.close()


# ---------------------------------------------------------------------------
# Reuse-of-prior-task + retry + rich failure details
# ---------------------------------------------------------------------------


class TestReusePriorTask(VendorRestoreMixin):
    """
    ``collect_and_download_diagnostic_data(reuse_existing=True)`` should
    prefer downloading the artifact of a prior collect task on the BMC
    rather than triggering a new (possibly redundant or failing) collection.
    """

    def _stub_common(self, client) -> None:
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")

    def test_reuse_completed_prior_task_skips_trigger(self) -> None:
        client = _make_client()
        self._stub_common(client)

        # Strategy reports a completed prior task -> should NOT call post.
        prior = Task.model_construct(
            id="7",
            odata_id="/redfish/v1/TaskService/Tasks/7",
            task_state="Completed",
            task_status="OK",
        )
        client._managers._find_existing_collect_task = (  # type: ignore[assignment]
            lambda strategy, manager_id: prior
        )

        def unexpected_post(*a, **kw):
            raise AssertionError("collect trigger must not run when reusing")

        client._http_client.post = unexpected_post  # type: ignore[assignment]
        _install_get_dispatch(client, lambda path: {
            "Id": "7", "TaskState": "Completed",
            "AdditionalDataURI": "/redfish/v1/dl/7.tgz",
        })
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: os.path.abspath(output_path)
        )

        path = client.collect_and_download_diagnostic_data("/tmp/7.tgz")
        self.assertEqual(path, os.path.abspath("/tmp/7.tgz"))
        client.close()

    def test_reuse_running_prior_task_waits_only(self) -> None:
        client = _make_client()
        self._stub_common(client)

        prior = Task.model_construct(
            id="8",
            odata_id="/redfish/v1/TaskService/Tasks/8",
            task_state="Running",
        )
        client._managers._find_existing_collect_task = (  # type: ignore[assignment]
            lambda strategy, manager_id: prior
        )

        # wait_for_task returns a completed version of the same task.
        completed = Task.model_construct(
            id="8",
            odata_id="/redfish/v1/TaskService/Tasks/8",
            task_state="Completed",
            task_status="OK",
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: completed
        )
        _install_get_dispatch(client, lambda path: {
            "Id": "8", "TaskState": "Completed",
            "AdditionalDataURI": "/redfish/v1/dl/8.tgz",
        })
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: os.path.abspath(output_path)
        )

        def unexpected_post(*a, **kw):
            raise AssertionError("collect trigger must not run when reusing")

        client._http_client.post = unexpected_post  # type: ignore[assignment]

        path = client.collect_and_download_diagnostic_data("/tmp/8.tgz")
        self.assertEqual(path, os.path.abspath("/tmp/8.tgz"))
        client.close()

    def test_reuse_existing_false_forces_new_trigger(self) -> None:
        client = _make_client()
        self._stub_common(client)

        # Even if a prior task exists, reuse_existing=False must trigger fresh.
        prior = Task.model_construct(
            id="99", odata_id="/redfish/v1/TaskService/Tasks/99",
            task_state="Completed", task_status="OK",
        )
        client._managers._find_existing_collect_task = (  # type: ignore[assignment]
            lambda strategy, manager_id: prior
        )

        triggered = []
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                triggered.append(path)
                or Task.model_construct(id="new-1")
            )
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id="new-1",
                odata_id="/redfish/v1/TaskService/Tasks/new-1",
                task_state="Completed",
                task_status="OK",
            )
        )
        _install_get_dispatch(client, lambda path: {
            "Id": "new-1", "TaskState": "Completed",
            "AdditionalDataURI": "/x",
        })
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: os.path.abspath(output_path)
        )

        client.collect_and_download_diagnostic_data(
            "/tmp/x.tgz", reuse_existing=False
        )
        self.assertEqual(len(triggered), 1, "trigger must run when reuse disabled")
        client.close()


class TestRetryOnFailure(VendorRestoreMixin):
    """
    ``collect_and_download_diagnostic_data(max_retries=N)`` should retry the
    trigger-and-wait sequence on :class:`LogCollectFailedError` up to N extra
    times, and give up (raising the last error) otherwise.
    """

    def _stub_common(self, client) -> None:
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")
        # Disable reuse and neutralise sleep.
        client._managers._find_existing_collect_task = (  # type: ignore[assignment]
            lambda strategy, manager_id: None
        )

    def test_no_retry_by_default(self) -> None:
        client = _make_client()
        self._stub_common(client)
        attempts = []
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                attempts.append(path)
                or Task.model_construct(id=str(len(attempts)))
            )
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id=task_id, task_state="Exception", task_status="Critical"
            )
        )
        with self.assertRaises(LogCollectFailedError):
            client.collect_and_download_diagnostic_data("/tmp/x.tgz")
        self.assertEqual(len(attempts), 1, "must not retry by default")
        client.close()

    def test_retry_succeeds_on_second_attempt(self) -> None:
        client = _make_client()
        self._stub_common(client)
        attempts = []
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                attempts.append(path)
                or Task.model_construct(
                    id=str(len(attempts)),
                    odata_id=f"/redfish/v1/TaskService/Tasks/{len(attempts)}",
                )
            )
        )

        def fake_wait(task_id, poll_interval, timeout):
            # First attempt fails, second succeeds.
            # Polling may be handed the Task URI or the bare id; both must
            # resolve to the same attempt.
            tail = str(task_id).rstrip("/").rsplit("/", 1)[-1]
            if tail == "1":
                return Task.model_construct(
                    id="1", task_state="Exception", task_status="Warning"
                )
            return Task.model_construct(
                id=tail,
                odata_id=f"/redfish/v1/TaskService/Tasks/{tail}",
                task_state="Completed",
                task_status="OK",
            )

        client.wait_for_task = fake_wait  # type: ignore[assignment]
        _install_get_dispatch(client, lambda path: {
            "Id": "2", "TaskState": "Completed",
            "AdditionalDataURI": "/dl/2",
        })
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None, chunk_size=65536: os.path.abspath(output_path)
        )

        path = client.collect_and_download_diagnostic_data(
            "/tmp/ok.tgz", max_retries=1, retry_backoff=0
        )
        self.assertEqual(path, os.path.abspath("/tmp/ok.tgz"))
        self.assertEqual(len(attempts), 2)
        client.close()

    def test_retry_exhausted_raises_last_error(self) -> None:
        client = _make_client()
        self._stub_common(client)
        attempts = []
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                attempts.append(path)
                or Task.model_construct(id=str(len(attempts)))
            )
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id=task_id, task_state="Exception", task_status="Critical",
                messages=[Message.model_construct(
                    message_id="Base.1.13.0.InternalError",
                    message="Internal service error",
                )],
            )
        )

        with self.assertRaises(LogCollectFailedError) as ctx:
            client.collect_and_download_diagnostic_data(
                "/tmp/x.tgz", max_retries=2, retry_backoff=0
            )
        # 1 initial + 2 retries = 3 attempts.
        self.assertEqual(len(attempts), 3)
        # Last error carries detailed BMC context.
        self.assertEqual(ctx.exception.task_state, "Exception")
        self.assertEqual(ctx.exception.task_status, "Critical")
        self.assertTrue(
            any("InternalError" in (m.get("MessageId") or "")
                for m in ctx.exception.messages)
        )
        client.close()


class TestFailureDetails(VendorRestoreMixin):
    """LogCollectFailedError must expose full BMC diagnostic context."""

    def test_generic_failure_populates_messages(self) -> None:
        client = _make_client()
        _stub_manager(client)
        _stub_log_service(
            client,
            actions={"#LogService.CollectDiagnosticData": {"target": COLLECT_TARGET}},
        )
        _force_vendor("generic")
        client._managers._find_existing_collect_task = (  # type: ignore[assignment]
            lambda strategy, manager_id: None
        )
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: Task.model_construct(id="42")
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id="42",
                task_state="Cancelled",
                task_status="Warning",
                messages=[
                    Message.model_construct(
                        message_id="TaskEvent.1.0.3.TaskStarted",
                        message="Task started",
                    ),
                    Message.model_construct(
                        message_id="TaskEvent.1.0.3.TaskAborted",
                        message="Task completed with errors",
                        severity="Warning",
                    ),
                    Message.model_construct(
                        message_id="Base.1.13.0.InternalError",
                        message="The request failed due to an internal service error.",
                        resolution="Retry later.",
                    ),
                ],
            )
        )
        with self.assertRaises(LogCollectFailedError) as ctx:
            client.collect_and_download_diagnostic_data("/tmp/x.tgz")
        e = ctx.exception
        self.assertEqual(e.task_id, "42")
        self.assertEqual(e.task_state, "Cancelled")
        self.assertEqual(e.task_status, "Warning")
        self.assertEqual(len(e.messages), 3)
        # The one-line summary highlights the tail messages.
        self.assertIn("InternalError", str(e))
        client.close()


class TestFindExistingTaskDiscovery(VendorRestoreMixin):
    """base find_existing_task (TaskService heuristic) + ZTE override."""

    def test_generic_finds_task_by_payload_target(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        strategy = client._managers  # placeholder just to satisfy signature

        from redfish_sdk.managers.oem_extractors import (
            GenericLogCollectStrategy,
        )
        strategy = GenericLogCollectStrategy()

        # get_tasks returns two members; only one is a collection task.
        client.get_tasks = (  # type: ignore[assignment]
            lambda: [
                Task.model_construct(id="1", odata_id="/redfish/v1/TaskService/Tasks/1"),
                Task.model_construct(id="2", odata_id="/redfish/v1/TaskService/Tasks/2"),
            ]
        )

        def fake_get_raw(path):
            if path.endswith("/Tasks/1"):
                return {"Id": "1", "TaskState": "Completed", "StartTime": "2026-01-01"}
            if path.endswith("/Tasks/2"):
                return {
                    "Id": "2",
                    "TaskState": "Running",
                    "StartTime": "2026-02-01",
                    "Payload": {
                        "TargetUri": (
                            "/redfish/v1/Systems/1/LogServices/Log/Actions/"
                            "LogService.CollectDiagnosticData"
                        )
                    },
                }
            raise AssertionError(f"unexpected get_raw: {path}")

        _install_get_dispatch(client, fake_get_raw)

        found = strategy.find_existing_task(client, "/x", manager_id="1")
        self.assertIsNotNone(found)
        self.assertEqual(found.id, "2")
        client.close()

    def test_generic_returns_none_when_no_collect_task(self) -> None:
        client = _make_client()
        _force_vendor("generic")
        from redfish_sdk.managers.oem_extractors import (
            GenericLogCollectStrategy,
        )
        strategy = GenericLogCollectStrategy()

        client.get_tasks = lambda: []  # type: ignore[assignment]
        self.assertIsNone(
            strategy.find_existing_task(client, "/x", manager_id="1")
        )
        client.close()

    def test_zte_does_not_reuse_completed_progress(self) -> None:
        client = _make_client()
        _force_vendor("zte")
        from redfish_sdk.managers.oem_extractors import ZteLogCollectStrategy

        strategy = ZteLogCollectStrategy()

        def fake_get_raw(path):
            if path == "/x/LogServices":
                return {
                    "@odata.id": "/x/LogServices",
                    "Actions": {"Oem": {"#LogServices.Dump": {
                        "target": "/x/LogServices/Actions/LogServices.Dump"
                    }}},
                }
            if path.endswith("Dump/Progress"):
                return {
                    "State": "STATE_SUCCESSED",
                    "Percentage": "100",
                    "TarPath": "/var/bmcdata/stale.tar.gz",
                    "Type": "AllLogs",
                }
            raise AssertionError(f"unexpected: {path}")

        _install_get_dispatch(client, fake_get_raw)
        found = strategy.find_existing_task(client, "/x/LogServices", "Self")
        self.assertIsNone(found)
        client.close()

    def test_zte_reuses_running_progress(self) -> None:
        client = _make_client()
        _force_vendor("zte")
        from redfish_sdk.managers.oem_extractors import ZteLogCollectStrategy

        strategy = ZteLogCollectStrategy()

        def fake_get_raw(path):
            if path == "/x/LogServices":
                return {
                    "@odata.id": "/x/LogServices",
                    "Actions": {"Oem": {"#LogServices.Dump": {
                        "target": "/x/LogServices/Actions/LogServices.Dump"
                    }}},
                }
            if path.endswith("Dump/Progress"):
                return {
                    "State": "STATE_RUNNING",
                    "Percentage": "65",
                    "TarPath": ".tar.gz",
                    "Type": "AllLogs",
                }
            raise AssertionError(f"unexpected: {path}")

        _install_get_dispatch(client, fake_get_raw)
        found = strategy.find_existing_task(client, "/x/LogServices", "Self")
        self.assertIsNotNone(found)
        self.assertEqual(found.task_state, "Running")
        client.close()

    def test_zte_returns_none_when_progress_failed(self) -> None:
        client = _make_client()
        _force_vendor("zte")
        from redfish_sdk.managers.oem_extractors import ZteLogCollectStrategy

        strategy = ZteLogCollectStrategy()

        def fake_get_raw(path):
            if path == "/x/LogServices":
                return {
                    "Actions": {"Oem": {"#LogServices.Dump": {
                        "target": "/x/LogServices/Actions/LogServices.Dump"
                    }}},
                }
            if path.endswith("Dump/Progress"):
                return {"State": "STATE_FAILED", "TarPath": ".tar.gz"}
            raise AssertionError(f"unexpected: {path}")

        _install_get_dispatch(client, fake_get_raw)
        self.assertIsNone(
            strategy.find_existing_task(client, "/x/LogServices", "Self")
        )
        client.close()


# ---------------------------------------------------------------------------
# Strategy registry + vendor defaults
# ---------------------------------------------------------------------------


class TestStrategies(unittest.TestCase):
    def test_registered_vendors(self) -> None:
        vendors = LogCollectStrategyRegistry.registered_vendors()
        # Only vendors that differ from the DMTF default get a strategy.
        for v in ("generic", "h3c", "xfusion"):
            self.assertIn(v, vendors)

    def test_standard_vendors_fall_back_to_generic(self) -> None:
        # Nettrix has no dedicated strategy yet -> generic fallback.
        # (Lenovo used to be here, but a real Lenovo BMC turned out to use an
        # OEM CollectAllLog trio — see TestLenovoStrategy.)
        for v in ("nettrix",):
            self.assertIsInstance(
                LogCollectStrategyRegistry.get(v), GenericLogCollectStrategy
            )

    def test_unknown_vendor_falls_back_to_generic(self) -> None:
        strategy = LogCollectStrategyRegistry.get("does-not-exist")
        self.assertIsInstance(strategy, GenericLogCollectStrategy)

    def test_generic_default_type(self) -> None:
        body = GenericLogCollectStrategy().build_body(None)
        self.assertEqual(body, {"DiagnosticDataType": "Manager"})

    def test_inspur_registered(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("inspur"), InspurLogCollectStrategy
        )

    def test_ieit_uses_inspur_compatible_strategy(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("ieit"), IeitLogCollectStrategy
        )

    def test_zte_registered(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("zte"), ZteLogCollectStrategy
        )

    def test_smoothcompute_registered(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("smoothcompute"),
            SmoothcomputeLogCollectStrategy,
        )

    def test_lenovo_registered(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("lenovo"), LenovoLogCollectStrategy
        )

    def test_enginetech_registered(self) -> None:
        self.assertIsInstance(
            LogCollectStrategyRegistry.get("enginetech"),
            EnginetechLogCollectStrategy,
        )


# ---------------------------------------------------------------------------
# Enginetech Systems/Self/LogServices/BlackBox flow
# ---------------------------------------------------------------------------


class TestEnginetechStrategy(VendorRestoreMixin):
    """Verify Enginetech uses System BlackBox and Entries/Latest."""

    _LOGSVCS = "/redfish/v1/Systems/Self/LogServices"
    _BLACKBOX = f"{_LOGSVCS}/BlackBox"
    _COLLECT = f"{_BLACKBOX}/Actions/LogService.CollectDiagnosticData"
    _LATEST = f"{_BLACKBOX}/Entries/Latest"
    _DOWNLOAD = f"{_LATEST}/AdditionalData"

    def _stub_system_and_blackbox(self, client) -> None:
        system = System.model_construct(
            id="Self",
            odata_id="/redfish/v1/Systems/Self",
            manufacturer="Enginetech",
            log_services=Link(**{"@odata.id": self._LOGSVCS}),
        )
        client.get_system = lambda system_id=None: system  # type: ignore[assignment]

        log = Log.model_construct(
            id="BlackBox",
            odata_id=self._BLACKBOX,
            entries=Link(**{"@odata.id": f"{self._BLACKBOX}/Entries"}),
            actions={
                "#LogService.CollectDiagnosticData": {
                    "target": self._COLLECT
                }
            },
        )
        client._get_collection = (  # type: ignore[assignment]
            lambda odata_id, mc: [log] if mc is Log else []
        )

    def test_collect_and_download_end_to_end(self) -> None:
        client = _make_client()
        self._stub_system_and_blackbox(client)
        _force_vendor("enginetech")

        # The Enginetech strategy must not try the legacy Manager path.
        client._managers.get = (  # type: ignore[assignment]
            lambda manager_id="1": self.fail("Manager must not be queried")
        )

        recorder = _CallRecorder()

        def fake_post(path, model_class, body=None, raw_body=None):
            recorder.record(kind="post", path=path, raw_body=raw_body)
            return Task.model_construct(
                id="7", odata_id="/redfish/v1/TaskService/Tasks/7"
            )

        def fake_get(path, model_class):
            self.assertEqual(path, self._LATEST)
            self.assertIs(model_class, LogEntry)
            return LogEntry.model_construct(
                id="Latest",
                odata_id=self._LATEST,
                additional_data_uri=self._DOWNLOAD,
            )

        client._http_client.post = fake_post  # type: ignore[assignment]
        client._http_client.get = fake_get  # type: ignore[assignment]
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval=5, timeout=1800: Task.model_construct(
                id=task_id,
                odata_id=f"/redfish/v1/TaskService/Tasks/{task_id}",
                task_state="Completed",
                task_status="OK",
            )
        )
        client._http_client.download = (  # type: ignore[assignment]
            lambda uri, output_path=None: (
                recorder.record(
                    kind="download", uri=uri, output_path=output_path
                )
                or output_path
            )
        )

        output = client.collect_and_download_diagnostic_data(
            "/tmp/enginetech-blackbox.tar", reuse_existing=True
        )

        self.assertEqual(output, "/tmp/enginetech-blackbox.tar")
        post = next(c for c in recorder.calls if c["kind"] == "post")
        self.assertEqual(post["path"], self._COLLECT)
        self.assertEqual(
            post["raw_body"],
            {
                "DiagnosticDataType": "OEM",
                "OEMDiagnosticDataType": "BlackBox",
            },
        )
        download = next(
            c for c in recorder.calls if c["kind"] == "download"
        )
        self.assertEqual(download["uri"], self._DOWNLOAD)
        client.close()

    def test_vendor_detector_recognises_manufacturer(self) -> None:
        client = _make_client()
        self._stub_system_and_blackbox(client)
        VendorDetector.clear_cache()
        try:
            self.assertEqual(VendorDetector.detect(client), "enginetech")
        finally:
            VendorDetector.clear_cache()
            client.close()


# ---------------------------------------------------------------------------
# Inspur collection-level CollectAllLog / DownloadAllLog OEM flow
# ---------------------------------------------------------------------------


class TestInspurStrategy(VendorRestoreMixin):
    """Verify Inspur uses the collection-level OEM action pair."""

    _COLLECTION = "/redfish/v1/Managers/1/LogServices"
    _COLLECT = f"{_COLLECTION}/Actions/Oem/Public/CollectAllLog"
    _DOWNLOAD = f"{_COLLECTION}/Actions/Oem/Public/DownloadAllLog"

    def _stub_collection_actions(self, client) -> None:
        _install_get_dispatch(client, lambda path: {
            "@odata.id": self._COLLECTION,
            "Actions": {
                "Oem": {
                    "Public": {
                        "#LogService.CollectAllLog": {"target": self._COLLECT},
                        "#LogService.DownloadAllLog": {"target": self._DOWNLOAD},
                    }
                }
            },
        })

    def _stub_member_actions(self, client) -> None:
        public = f"{self._COLLECTION}/Public"

        def fetch(path):
            if path == self._COLLECTION:
                return {
                    "@odata.id": self._COLLECTION,
                    "Members": [{"@odata.id": public}],
                    "Members@odata.count": 1,
                }
            if path == public:
                return {
                    "@odata.id": public,
                    "Id": "Public",
                    "Actions": {
                        "Oem": {
                            "#LogService.CollectAllLog": {
                                "target": self._COLLECT,
                            },
                            "#LogService.DownloadAllLog": {
                                "target": self._DOWNLOAD,
                            },
                        }
                    },
                }
            if path == "/redfish/v1/TaskService/Tasks/7":
                return {
                    "@odata.id": path,
                    "Id": "7",
                    "Name": "One-click log collection task",
                    "TaskState": "Running",
                    "TaskStatus": "OK",
                    "PercentComplete": 1,
                }
            raise AssertionError(f"unexpected GET: {path}")

        _install_get_dispatch(client, fetch)

    def test_collect_uses_collection_action_and_empty_body(self) -> None:
        client = _make_client()
        _stub_manager(client)
        self._stub_collection_actions(client)
        _force_vendor("inspur")

        recorder = _CallRecorder()
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                recorder.record(path=path, raw_body=raw_body)
                or Task.model_construct(id="0")
            )
        )

        task = client.collect_diagnostic_data()
        self.assertEqual(recorder.last["path"], self._COLLECT)
        self.assertEqual(recorder.last["raw_body"], {})  # empty body
        self.assertEqual(task.id, "0")
        client.close()

    def test_download_uses_post_action(self) -> None:
        client = _make_client()
        _force_vendor("inspur")

        collection = "/redfish/v1/Managers/Self/LogServices"
        download = f"{collection}/Actions/Oem/Public/DownloadAllLog"
        _install_get_dispatch(client, lambda path: {
            "@odata.id": collection,
            "Actions": {
                "Oem": {
                    "Public": {
                        "#LogService.DownloadAllLog": {"target": download},
                    }
                }
            },
        })

        client.get_manager = lambda manager_id=None: Manager.model_construct(  # type: ignore[assignment]
            id="Self",
            odata_id="/redfish/v1/Managers/Self",
            log_services=Link(
                **{"@odata.id": "/redfish/v1/Managers/Self/LogServices"}
            ),
        )

        recorder = _CallRecorder()
        client._http_client.download_via_post = (  # type: ignore[assignment]
            lambda path, output_path=None, raw_body=None: (
                recorder.record(path=path, output_path=output_path)
                or "/tmp/out/dump_x.tar.gz"
            )
        )
        task = Task.model_construct(id="0", odata_id="/redfish/v1/TaskService/Tasks/0")
        path = client.download_diagnostic_data(task, output_path="/tmp/out/")
        self.assertEqual(path, "/tmp/out/dump_x.tar.gz")
        self.assertEqual(recorder.last["path"], download)
        client.close()

    def test_ieit_member_actions_end_to_end(self) -> None:
        client = _make_client()
        _stub_manager(client)
        self._stub_member_actions(client)
        client.get_system = lambda system_id=None: System.model_construct(  # type: ignore[assignment]
            id="1",
            odata_id="/redfish/v1/Systems/1",
            manufacturer="IEIT SYSTEMS",
        )
        VendorDetector.clear_cache()

        recorder = _CallRecorder()
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                recorder.record(kind="collect", path=path, body=raw_body)
                or Task.model_construct(
                    id="7",
                    odata_id="/redfish/v1/TaskService/Tasks/7",
                )
            )
        )
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id=task_id,
                odata_id=f"/redfish/v1/TaskService/Tasks/{task_id}",
                task_state="Completed",
                task_status="OK",
            )
        )
        client._http_client.download_via_post = (  # type: ignore[assignment]
            lambda path, output_path=None, raw_body=None: (
                recorder.record(kind="download", path=path, body=raw_body)
                or os.path.abspath(output_path)
            )
        )

        try:
            result = client.collect_and_download_diagnostic_data(
                "/tmp/ieit-logs.tar.gz", reuse_existing=False
            )
            self.assertEqual(result, "/tmp/ieit-logs.tar.gz")
            self.assertEqual(
                [(call["kind"], call["path"]) for call in recorder.calls],
                [
                    ("collect", self._COLLECT),
                    ("download", self._DOWNLOAD),
                ],
            )
        finally:
            VendorDetector.clear_cache()
            client.close()

    def test_member_discovery_skips_unreadable_services(self) -> None:
        client = _make_client()
        broken = f"{self._COLLECTION}/Broken"
        public = f"{self._COLLECTION}/Public"

        def fetch(path):
            if path == self._COLLECTION:
                return {
                    "@odata.id": self._COLLECTION,
                    "Members": [
                        {"@odata.id": broken},
                        {"@odata.id": public},
                    ],
                }
            if path == broken:
                raise RedfishException(503, "temporarily unavailable")
            if path == public:
                return {
                    "@odata.id": public,
                    "Actions": {
                        "Oem": {
                            "#LogService.CollectAllLog": {
                                "target": self._COLLECT,
                            }
                        }
                    },
                }
            raise AssertionError(f"unexpected GET: {path}")

        _install_get_dispatch(client, fetch)
        self.assertEqual(
            InspurLogCollectStrategy().discover_collect_target(
                client, self._COLLECTION, None
            ),
            self._COLLECT,
        )
        client.close()

    def test_find_existing_task_always_none(self) -> None:
        """
        Inspur must never reuse a prior task — its collection artifact
        (/tmp/onekeylog.tar.gz) is transient and DownloadAllLog 404s when
        it's gone. Return None so the caller triggers a fresh collection.
        """
        client = _make_client()
        _force_vendor("inspur")
        strategy = InspurLogCollectStrategy()
        # Even if TaskService is populated, Inspur must return None.
        client.get_tasks = lambda: [  # type: ignore[assignment]
            Task.model_construct(
                id="1",
                odata_id="/redfish/v1/TaskService/Tasks/1",
                task_state="Completed",
                name="One-click log collection task",
            )
        ]
        self.assertIsNone(
            strategy.find_existing_task(client, self._COLLECTION, manager_id="1")
        )
        client.close()


# ---------------------------------------------------------------------------
# IEIT SYSTEMS task lifecycle compatibility
# ---------------------------------------------------------------------------


class TestIeitStrategy(unittest.TestCase):
    def test_reuses_running_one_click_log_task(self) -> None:
        client = _make_client()
        task_url = "/redfish/v1/TaskService/Tasks/99"
        client.get_tasks = lambda: [  # type: ignore[assignment]
            Task.model_construct(id="99", odata_id=task_url)
        ]
        client._http_client.get = (  # type: ignore[assignment]
            lambda path, model_class: Task.model_construct(
                id="99",
                odata_id=task_url,
                name="One-click log collection task",
                task_state="Running",
                task_status="OK",
                percent_complete=65,
            )
        )

        task = IeitLogCollectStrategy().find_existing_task(
            client, "/redfish/v1/Managers/1/LogServices"
        )

        self.assertIsNotNone(task)
        self.assertEqual(task.id, "99")
        self.assertEqual(task.percent_complete, 65)
        client.close()

    def test_does_not_reuse_completed_one_click_log_task(self) -> None:
        client = _make_client()
        task_url = "/redfish/v1/TaskService/Tasks/99"
        client.get_tasks = lambda: [  # type: ignore[assignment]
            Task.model_construct(id="99", odata_id=task_url)
        ]
        client._http_client.get = (  # type: ignore[assignment]
            lambda path, model_class: Task.model_construct(
                id="99",
                odata_id=task_url,
                name="One-click log collection task",
                task_state="Completed",
                task_status="OK",
                percent_complete=100,
            )
        )

        task = IeitLogCollectStrategy().find_existing_task(
            client, "/redfish/v1/Managers/1/LogServices"
        )

        self.assertIsNone(task)
        client.close()

    def test_wait_retries_until_new_task_becomes_visible(self) -> None:
        client = _make_client()
        task_url = "/redfish/v1/TaskService/Tasks/99"
        responses = [
            RedfishException(
                500,
                f"Request to {task_url} failed",
                '{"error":"No running task!","code":17017}',
            ),
            Task.model_construct(
                id="99",
                odata_id=task_url,
                name="One-click log collection task",
                task_state="Running",
                task_status="OK",
                percent_complete=1,
            ),
        ]

        def get(path, model_class):
            response = responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        client._http_client.get = get  # type: ignore[assignment]
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval, timeout: Task.model_construct(
                id=task_id,
                odata_id=task_url,
                task_state="Completed",
                task_status="OK",
                percent_complete=100,
            )
        )

        finished = IeitLogCollectStrategy().wait_until_ready(
            client,
            Task.model_construct(id="99", odata_id=task_url),
            poll_interval=0.001,
            timeout=1,
        )

        self.assertEqual(finished.task_state, "Completed")
        self.assertEqual(finished.percent_complete, 100)
        self.assertEqual(responses, [])
        client.close()

    def test_wait_does_not_hide_unrelated_task_errors(self) -> None:
        client = _make_client()
        client._http_client.get = (  # type: ignore[assignment]
            lambda path, model_class: (_ for _ in ()).throw(
                RedfishException(500, "unexpected", '{"code":999}')
            )
        )

        with self.assertRaisesRegex(RedfishException, "unexpected"):
            IeitLogCollectStrategy().wait_until_ready(
                client,
                Task.model_construct(
                    id="99",
                    odata_id="/redfish/v1/TaskService/Tasks/99",
                ),
                poll_interval=0.001,
                timeout=1,
            )
        client.close()


# ---------------------------------------------------------------------------
# Lenovo (AMI-based) CollectAllLog + CollectProgress + DownloadAllLog
# ---------------------------------------------------------------------------


class TestLenovoStrategy(VendorRestoreMixin):
    """
    Verify Lenovo uses the CollectAllLog/CollectProgress/DownloadAllLog OEM
    trio and a synthetic Task that carries progress + download URLs.
    """

    _LOGSVCS = "/redfish/v1/Managers/1/LogServices"
    _COLLECT = f"{_LOGSVCS}/Actions/Oem/Public/CollectAllLog"
    _PROGRESS = f"{_LOGSVCS}/Actions/Oem/Public/CollectProgress"
    _DOWNLOAD = f"{_LOGSVCS}/Actions/Oem/Public/DownloadAllLog"

    def _stub_collection_actions(self, client) -> None:
        _install_get_dispatch(client, lambda path: {
            "@odata.id": self._LOGSVCS,
            "Actions": {"Oem": {
                "#LogService.CollectAllLog": {"target": self._COLLECT},
                "#LogService.GetLogCollectProgress": {"target": self._PROGRESS},
                "#LogService.DownloadAllLog": {"target": self._DOWNLOAD},
            }},
        })

    def test_trigger_posts_collect_and_returns_synthetic_task(self) -> None:
        client = _make_client()
        _stub_manager(client)
        self._stub_collection_actions(client)
        _force_vendor("lenovo")

        recorder = _CallRecorder()

        def fake_post(path, mc, body=None, raw_body=None):
            recorder.record(path=path, raw_body=raw_body)
            # Lenovo returns a plain success message, not a Task.
            return mc.model_construct()

        client._http_client.post = fake_post  # type: ignore[assignment]

        task = client.collect_diagnostic_data()
        self.assertEqual(recorder.last["path"], self._COLLECT)
        self.assertEqual(recorder.last["raw_body"], {})
        # Synthetic Task should carry both auxiliary URLs.
        self.assertEqual(getattr(task, "_lenovo_progress_url"), self._PROGRESS)
        self.assertEqual(getattr(task, "_lenovo_download_url"), self._DOWNLOAD)
        client.close()

    def test_wait_until_ready_polls_progress_until_100(self) -> None:
        client = _make_client()

        # Preserve the legacy Public layout while accepting the observed
        # Lenovo namespace and string values at completion.
        responses = iter([
            {"Oem": {"Public": {"Progress": 40, "Status": 0}}},
            {"Oem": {"Lenovo": {"Progress": "100", "Status": "5"}}},
        ])

        def fetch(path):
            if path == self._PROGRESS:
                return next(responses)
            raise AssertionError(f"unexpected path: {path}")

        _install_get_dispatch(client, fetch)

        strategy = LenovoLogCollectStrategy()
        task = Task.model_construct(
            id="lenovo-collect",
            _lenovo_progress_url=self._PROGRESS,
            _lenovo_download_url=self._DOWNLOAD,
        )
        finished = strategy.wait_until_ready(
            client, task, poll_interval=1, timeout=10
        )
        self.assertEqual(finished.task_state, "Completed")
        client.close()

    def test_wait_until_ready_raises_on_nonzero_status(self) -> None:
        client = _make_client()
        # Progress hits 100 but Status is non-zero -> failure.
        _install_get_dispatch(client, lambda path: {
            "Oem": {"Public": {"Progress": 100, "Status": 3}}
        })
        strategy = LenovoLogCollectStrategy()
        task = Task.model_construct(
            id="lenovo-collect",
            _lenovo_progress_url=self._PROGRESS,
        )
        with self.assertRaises(LogCollectFailedError) as ctx:
            strategy.wait_until_ready(client, task, poll_interval=1, timeout=5)
        self.assertIn("non-OK", str(ctx.exception))
        self.assertEqual(ctx.exception.task_status, "3")
        client.close()

    def test_download_uses_download_all_log(self) -> None:
        client = _make_client()

        recorder = _CallRecorder()
        client._http_client.download_via_post = (  # type: ignore[assignment]
            lambda path, output_path=None, raw_body=None: (
                recorder.record(
                    path=path,
                    output_path=output_path,
                    raw_body=raw_body,
                )
                or "/tmp/out/lenovo_dump.tar.gz"
            )
        )

        strategy = LenovoLogCollectStrategy()
        task = Task.model_construct(
            id="lenovo-collect",
            task_state="Completed",
            _lenovo_download_url=self._DOWNLOAD,
        )
        path = strategy.download_artifact(client, task, output_path="/tmp/out/")
        self.assertEqual(path, "/tmp/out/lenovo_dump.tar.gz")
        self.assertEqual(recorder.last["path"], self._DOWNLOAD)
        self.assertEqual(recorder.last["raw_body"], {})
        client.close()

    def test_find_existing_task_always_none(self) -> None:
        """Lenovo BMC produces a transient bundle; never reuse a prior task."""
        client = _make_client()
        strategy = LenovoLogCollectStrategy()
        # Even a populated TaskService must not fool the strategy.
        client.get_tasks = lambda: [  # type: ignore[assignment]
            Task.model_construct(
                id="1",
                odata_id="/redfish/v1/TaskService/Tasks/1",
                task_state="Completed",
                name="log collect",
            )
        ]
        self.assertIsNone(
            strategy.find_existing_task(client, self._LOGSVCS, manager_id="1")
        )
        client.close()


# ---------------------------------------------------------------------------
# smoothcompute DiagnosticService.CollectBlackBox / ExportBlackBox
# ---------------------------------------------------------------------------


class TestSmoothcomputeStrategy(VendorRestoreMixin):
    """
    Verify smoothcompute uses the OEM DiagnosticService actions and reuses
    the standard TaskService wait flow.
    """

    _LOGSVCS = "/redfish/v1/Managers/1/LogServices"
    _MANAGER = "/redfish/v1/Managers/1"
    _DIAG = f"{_MANAGER}/DiagnosticService"
    _COLLECT = f"{_DIAG}/Actions/DiagnosticService.CollectBlackBox"
    _EXPORT = f"{_DIAG}/Actions/DiagnosticService.ExportBlackBox"

    def _stub_diag_service(self, client) -> None:
        """Stub the DiagnosticService resource so both actions are visible."""
        def fake_get_raw(path):
            if path == self._DIAG:
                return {
                    "@odata.id": self._DIAG,
                    "Actions": {
                        "#DiagnosticService.CollectBlackInfo": {"target": self._COLLECT},
                        "#DiagnosticService.DownloadBlackInfo": {"target": self._EXPORT},
                    },
                }
            if path == "/redfish/v1/Managers":
                return {"Members": [{"@odata.id": self._MANAGER}]}
            raise AssertionError(f"unexpected get_raw: {path}")

        _install_get_dispatch(client, fake_get_raw)
        client._get_managers_collection_odata_id = (  # type: ignore[assignment]
            lambda: "/redfish/v1/Managers"
        )

    def test_collect_posts_diagnostic_action_with_empty_body(self) -> None:
        client = _make_client()
        _stub_manager(client)
        self._stub_diag_service(client)
        _force_vendor("smoothcompute")

        recorder = _CallRecorder()
        client._http_client.post = (  # type: ignore[assignment]
            lambda path, mc, body=None, raw_body=None: (
                recorder.record(path=path, raw_body=raw_body)
                or Task.model_construct(
                    id="CollectBlackBox",
                    odata_id="/redfish/v1/TaskService/Tasks/1",
                    task_state="Running",
                )
            )
        )

        task = client.collect_diagnostic_data()
        self.assertEqual(recorder.last["path"], self._COLLECT)
        self.assertEqual(recorder.last["raw_body"], {})
        # Task with a human-friendly Id ("CollectBlackBox") but a numeric
        # @odata.id — the base wait_until_ready should prefer the URL tail.
        self.assertEqual(task.id, "CollectBlackBox")
        client.close()

    def test_download_uses_export_action(self) -> None:
        client = _make_client()
        self._stub_diag_service(client)
        _force_vendor("smoothcompute")

        client.get_manager = lambda manager_id=None: Manager.model_construct(  # type: ignore[assignment]
            id="Self", odata_id=self._MANAGER
        )

        recorder = _CallRecorder()
        client._http_client.download_via_post = (  # type: ignore[assignment]
            lambda path, output_path=None, raw_body=None: (
                recorder.record(path=path, output_path=output_path)
                or "/tmp/out/6415_X2_SN_ts.zip.gz"
            )
        )

        task = Task.model_construct(
            id="CollectBlackBox",
            odata_id="/redfish/v1/TaskService/Tasks/1",
            task_state="Completed",
        )
        path = client.download_diagnostic_data(task, output_path="/tmp/out/")
        self.assertEqual(path, "/tmp/out/6415_X2_SN_ts.zip.gz")
        self.assertEqual(recorder.last["path"], self._EXPORT)
        client.close()


# ---------------------------------------------------------------------------
# xFusion Manager.Dump + Manager.GeneralDownload
# ---------------------------------------------------------------------------


class TestXFusionStrategy(VendorRestoreMixin):
    """xFusion uses Manager.Dump + Manager.GeneralDownload for the dump."""

    _MANAGER = "/redfish/v1/Managers/1"
    _DUMP = f"{_MANAGER}/Actions/Oem/xFusion/Manager.Dump"
    _DOWNLOAD = f"{_MANAGER}/Actions/Oem/xFusion/Manager.GeneralDownload"
    _TASK = "/redfish/v1/TaskService/Tasks/1"

    def test_end_to_end_uses_xfusion_dump_actions(self) -> None:
        client = _make_client()
        manager = Manager.model_validate({
            "@odata.id": self._MANAGER,
            "Id": "1",
            "Actions": {"Oem": {"xFusion": {
                "#Manager.Dump": {"target": self._DUMP},
                "#Manager.GeneralDownload": {"target": self._DOWNLOAD},
            }}},
            "LogServices": {"@odata.id": f"{self._MANAGER}/LogServices"},
        })
        client._managers.get = lambda manager_id="1": manager  # type: ignore[assignment]

        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_id, poll_interval=5, timeout=1800: Task.model_construct(
                id=task_id,
                odata_id=self._TASK,
                task_state="Completed",
                task_status="OK",
            )
        )
        _force_vendor("xfusion")

        recorder = _CallRecorder()

        def post(path, model_class, body=None, raw_body=None):
            recorder.record(kind="collect", path=path, body=raw_body)
            return Task.model_construct(id="1", odata_id=self._TASK)

        def download_via_post(path, output_path=None, raw_body=None):
            recorder.record(kind="download", path=path, body=raw_body)
            return os.path.abspath(output_path)

        client._http_client.post = post  # type: ignore[assignment]
        client._http_client.download_via_post = download_via_post  # type: ignore[assignment]

        path = client.collect_and_download_diagnostic_data(
            "/tmp/xf-dump.tar.gz", reuse_existing=False
        )

        self.assertEqual(path, os.path.abspath("/tmp/xf-dump.tar.gz"))
        self.assertEqual(recorder.calls[0]["path"], self._DUMP)
        content = recorder.calls[0]["body"]["Content"]
        self.assertEqual(recorder.calls[0]["body"]["Type"], "URI")
        self.assertTrue(content.startswith("/tmp/web/"))
        self.assertEqual(recorder.calls[1]["path"], self._DOWNLOAD)
        self.assertEqual(
            recorder.calls[1]["body"], {"TransferProtocol": "HTTPS", "Path": content}
        )
        client.close()

    def test_wait_until_ready_polls_task_uri_and_keeps_content(self) -> None:
        strategy = XFusionLogCollectStrategy()
        task = Task.model_construct(id="1", odata_id=self._TASK)
        task._xfusion_content = "/tmp/web/xf_sdk_test.tar.gz"

        client = _make_client()
        captured = {}

        def fake_wait(task_ref, poll_interval, timeout):
            captured["task_ref"] = task_ref
            return Task.model_construct(
                id="1", task_state="Completed", task_status="OK",
            )

        client.wait_for_task = fake_wait  # type: ignore[assignment]

        finished = strategy.wait_until_ready(client, task, poll_interval=1, timeout=5)
        # Must poll the Task URI, not the id resolved through the collection.
        self.assertEqual(captured["task_ref"], self._TASK)
        self.assertEqual(
            getattr(finished, "_xfusion_content", None),
            "/tmp/web/xf_sdk_test.tar.gz",
        )
        client.close()

    def test_wait_until_ready_raises_on_failed_state(self) -> None:
        strategy = XFusionLogCollectStrategy()
        task = Task.model_construct(id="1", odata_id=self._TASK)

        client = _make_client()
        client.wait_for_task = (  # type: ignore[assignment]
            lambda task_ref, poll_interval, timeout: Task.model_construct(
                id="1",
                task_state="Exception",
                task_status="Warning",
                messages=[],
            )
        )

        with self.assertRaises(LogCollectFailedError):
            strategy.wait_until_ready(client, task, poll_interval=1, timeout=5)
        client.close()


# ---------------------------------------------------------------------------
# Base.wait_until_ready: task_id resolution from @odata.id
# ---------------------------------------------------------------------------


class TestWaitUntilReadyTaskIdResolution(VendorRestoreMixin):
    """
    smoothcompute-style BMCs put a human-friendly name into ``Task.Id`` and
    the real TaskService key in ``@odata.id``. wait_until_ready must poll the
    Task resource URI from that link, never blindly use ``task.id``.
    """

    def test_prefers_task_uri_over_bare_id(self) -> None:
        strategy = GenericLogCollectStrategy()

        # Mimic a smoothcompute trigger response.
        task = Task.model_construct(
            id="CollectBlackBox",
            odata_id="/redfish/v1/TaskService/Tasks/1",
        )

        client = _make_client()
        captured = {}

        def fake_wait(task_id, poll_interval, timeout):
            captured["task_id"] = task_id
            return Task.model_construct(
                id=task_id, task_state="Completed", task_status="OK",
            )

        client.wait_for_task = fake_wait  # type: ignore[assignment]

        strategy.wait_until_ready(client, task, poll_interval=1, timeout=10)
        # Must poll the Task resource URI directly: no Tasks-collection round
        # trip and no reliance on the human-friendly Id.
        self.assertEqual(captured["task_id"], "/redfish/v1/TaskService/Tasks/1")
        client.close()

    def test_falls_back_to_tail_when_task_uri_not_found(self) -> None:
        strategy = GenericLogCollectStrategy()
        task = Task.model_construct(
            id="CollectBlackBox",
            odata_id="/redfish/v1/TaskService/Tasks/1",
        )

        client = _make_client()
        seen = []

        def fake_wait(task_ref, poll_interval, timeout):
            seen.append(task_ref)
            if task_ref.startswith("/"):
                raise RedfishNotFoundError(task_ref)
            return Task.model_construct(
                id=task_ref, task_state="Completed", task_status="OK",
            )

        client.wait_for_task = fake_wait  # type: ignore[assignment]

        finished = strategy.wait_until_ready(
            client, task, poll_interval=1, timeout=10
        )
        self.assertEqual(
            seen, ["/redfish/v1/TaskService/Tasks/1", "1"]
        )
        self.assertEqual(finished.task_state, "Completed")
        client.close()

    def test_falls_back_to_task_id_when_no_odata_id(self) -> None:
        strategy = GenericLogCollectStrategy()
        task = Task.model_construct(id="42", odata_id=None)

        client = _make_client()
        captured = {}

        def fake_wait(task_id, poll_interval, timeout):
            captured["task_id"] = task_id
            return Task.model_construct(
                id=task_id, task_state="Completed", task_status="OK",
            )

        client.wait_for_task = fake_wait  # type: ignore[assignment]

        strategy.wait_until_ready(client, task, poll_interval=1, timeout=10)
        self.assertEqual(captured["task_id"], "42")
        client.close()


# ---------------------------------------------------------------------------
# Task model: normalise non-list Messages
# ---------------------------------------------------------------------------


class TestTaskMessagesNormalisation(unittest.TestCase):
    def test_single_message_dict_wrapped_as_list(self) -> None:
        # smoothcompute returns Messages as a single object, not a list.
        raw = {
            "Id": "1",
            "TaskState": "Completed",
            "Messages": {
                "@odata.type": "/redfish/v1/$metadata#Message.v1_1_1.Message",
                "MessageId": "TaskEvent.1.0.0.TaskCompletedOK",
                "Message": "The task is complete.",
            },
        }
        task = Task.model_validate(raw)
        self.assertIsInstance(task.messages, list)
        self.assertEqual(len(task.messages), 1)
        self.assertEqual(
            task.messages[0].message_id, "TaskEvent.1.0.0.TaskCompletedOK"
        )

    def test_list_messages_unchanged(self) -> None:
        raw = {
            "Id": "1",
            "TaskState": "Completed",
            "Messages": [
                {"MessageId": "A"},
                {"MessageId": "B"},
            ],
        }
        task = Task.model_validate(raw)
        self.assertEqual(len(task.messages), 2)


# ---------------------------------------------------------------------------
# ZTE Dump / Dump/Progress / ExportLogs OEM flow
# ---------------------------------------------------------------------------


class TestZteStrategy(VendorRestoreMixin):
    """
    Verify ZTE uses the OEM Dump action + bespoke progress endpoint +
    ExportLogs for the artifact.
    """

    _LOGSVCS = "/redfish/v1/Managers/Self/LogServices"
    _DUMP = f"{_LOGSVCS}/Actions/LogServices.Dump"
    _PROGRESS = f"{_DUMP}/Progress"
    _EXPORT = f"{_LOGSVCS}/Actions/LogServices.ExportLogs"
    _MANAGER = "/redfish/v1/Managers/Self"

    def _stub_manager(self, client) -> None:
        """Stub a ZTE-style Manager (id='Self') with a LogServices link."""
        manager = Manager.model_construct(
            id="Self",
            odata_id=self._MANAGER,
            log_services=Link(**{"@odata.id": self._LOGSVCS}),
        )
        client._managers.get = lambda manager_id="Self": manager  # type: ignore[assignment]

    def _stub_get_raw(self, client, *, progress_state="STATE_COMPLETED",
                     tar_path="/tmp/logs/xxx.tar.gz"):
        """Stub the ZTE LogServices collection and Dump/Progress."""
        def fake(path):
            if path == self._LOGSVCS:
                return {
                    "@odata.id": self._LOGSVCS,
                    "Actions": {"Oem": {
                        "#LogServices.Dump": {"target": self._DUMP},
                        "#LogServices.ExportLogs": {"target": self._EXPORT},
                    }},
                }
            if path == self._PROGRESS:
                return {
                    "State": progress_state,
                    "Percentage": "100" if "COMPLETED" in progress_state else "50",
                    "TarPath": tar_path,
                    "Type": "AllLogs",
                    "Message": "",
                }
            raise AssertionError(f"unexpected get_raw path: {path}")

        _install_get_dispatch(client, fake)

    def test_trigger_posts_dump_with_default_type(self) -> None:
        client = _make_client()
        self._stub_manager(client)
        self._stub_get_raw(client)
        _force_vendor("zte")

        recorder = _CallRecorder()

        def fake_post(path, mc, body=None, raw_body=None):
            recorder.record(path=path, raw_body=raw_body)
            # Dump returns a plain success message, not a Task; the strategy
            # ignores the parsed body.
            return mc.model_construct()

        client._http_client.post = fake_post  # type: ignore[assignment]

        task = client.collect_diagnostic_data(manager_id="Self")
        self.assertEqual(recorder.last["path"], self._DUMP)
        self.assertEqual(recorder.last["raw_body"], {"Type": "AllLogs"})
        # Synthetic task should carry progress URL context.
        self.assertEqual(getattr(task, "_zte_progress_url"), self._PROGRESS)
        self.assertEqual(
            getattr(task, "_zte_log_services_odata_id"), self._LOGSVCS
        )
        self.assertEqual(
            getattr(task, "_zte_previous_tar_path"),
            "/tmp/logs/xxx.tar.gz",
        )
        client.close()

    def test_wait_until_ready_polls_progress_endpoint(self) -> None:
        client = _make_client()
        self._stub_get_raw(client, progress_state="STATE_COMPLETED",
                          tar_path="/tmp/logs/ok.tar.gz")
        strategy = ZteLogCollectStrategy()

        task = Task.model_construct(
            id="zte-dump",
            _zte_progress_url=self._PROGRESS,
            _zte_manager_id="Self",
        )
        finished = strategy.wait_until_ready(client, task, poll_interval=1, timeout=5)
        self.assertEqual(finished.task_state, "Completed")
        self.assertEqual(getattr(finished, "_zte_tar_path"), "/tmp/logs/ok.tar.gz")
        self.assertEqual(getattr(finished, "_zte_type"), "AllLogs")
        client.close()

    def test_fresh_trigger_ignores_stale_success_first_poll(self) -> None:
        client = _make_client()
        responses = [
            {
                "State": "STATE_SUCCESSED",
                "Percentage": "100",
                "TarPath": "/var/bmcdata/stale.tar.gz",
                "Type": "AllLogs",
            },
            {
                "State": "STATE_SUCCESSED",
                "Percentage": "100",
                "TarPath": "/var/bmcdata/stale.tar.gz",
                "Type": "AllLogs",
            },
            {
                "State": "STATE_SUCCESSED",
                "Percentage": "100",
                "TarPath": "/var/bmcdata/fresh.tar.gz",
                "Type": "AllLogs",
            },
        ]
        _install_get_dispatch(client, lambda path: responses.pop(0))
        task = Task.model_construct(
            id="zte-dump",
            _zte_progress_url=self._PROGRESS,
            _zte_manager_id="Self",
            _zte_fresh_trigger=True,
            _zte_previous_tar_path="/var/bmcdata/stale.tar.gz",
        )

        with patch(
            "redfish_sdk.managers.oem_extractors.zte.time.sleep"
        ):
            finished = ZteLogCollectStrategy().wait_until_ready(
                client, task, poll_interval=1, timeout=5
            )

        self.assertEqual(
            getattr(finished, "_zte_tar_path"),
            "/var/bmcdata/fresh.tar.gz",
        )
        self.assertEqual(responses, [])
        client.close()

    def test_wait_until_ready_raises_on_failed_state(self) -> None:
        client = _make_client()
        # First poll already terminal-failed after one non-zero elapsed cycle.
        self._stub_get_raw(client, progress_state="STATE_FAILED")
        strategy = ZteLogCollectStrategy()

        task = Task.model_construct(
            id="zte-dump", _zte_progress_url=self._PROGRESS
        )
        # iteration 0 treats STATE_FAILED as stale; the second read (at
        # elapsed=1s) is terminal and raises.
        with self.assertRaises(RedfishException) as ctx:
            strategy.wait_until_ready(client, task, poll_interval=1, timeout=3)
        self.assertIn("ZTE diagnostic collection", str(ctx.exception))
        client.close()

    def test_download_uses_export_logs_with_progress_values(self) -> None:
        client = _make_client()
        self._stub_get_raw(client)
        _force_vendor("zte")

        recorder = _CallRecorder()
        client._http_client.download_via_post = (  # type: ignore[assignment]
            lambda path, output_path=None, raw_body=None: (
                recorder.record(path=path, raw_body=raw_body,
                                output_path=output_path)
                or "/tmp/out/ok.tar.gz"
            )
        )

        # Task carrying the resolved TarPath from a completed wait.
        task = Task.model_construct(
            id="zte-dump",
            _zte_progress_url=self._PROGRESS,
            _zte_log_services_odata_id=self._LOGSVCS,
            _zte_tar_path="/tmp/logs/ok.tar.gz",
            _zte_type="AllLogs",
        )
        path = client.download_diagnostic_data(task, output_path="/tmp/out/")
        self.assertEqual(path, "/tmp/out/ok.tar.gz")
        self.assertEqual(recorder.last["path"], self._EXPORT)
        self.assertEqual(
            recorder.last["raw_body"],
            {
                "Type": "AllLogs",
                "Content": "/tmp/logs/ok.tar.gz",
            },
        )
        client.close()


# ---------------------------------------------------------------------------
# RedfishHttpClient.download
# ---------------------------------------------------------------------------


class TestHttpDownload(unittest.TestCase):
    def test_bytes_mode_and_relative_uri(self) -> None:
        client = _make_client()
        http = client._http_client
        captured: Dict[str, Any] = {}

        def fake_get(url, stream=False, timeout=None):
            captured["url"] = url
            captured["stream"] = stream
            return _FakeResponse(b"DATA")

        http._session.get = fake_get  # type: ignore[assignment]

        data = http.download("/redfish/v1/download/x.bin")
        self.assertEqual(data, b"DATA")
        self.assertEqual(
            captured["url"], f"https://{http.host}/redfish/v1/download/x.bin"
        )
        self.assertTrue(captured["stream"])
        client.close()

    def test_cross_origin_absolute_uri_uses_credential_free_session(self) -> None:
        client = _make_client()
        http = client._http_client

        http._external_session.get = (  # type: ignore[assignment]
            lambda url, stream=False, timeout=None: _FakeResponse(b"HELLO")
        )

        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "sub", "bundle.bin")
            result = http.download("https://files.example.com/bundle.bin", out)
            self.assertEqual(result, os.path.abspath(out))
            with open(out, "rb") as fh:
                self.assertEqual(fh.read(), b"HELLO")
        client.close()

    def test_non_2xx_raises(self) -> None:
        client = _make_client()
        http = client._http_client

        http._session.get = (  # type: ignore[assignment]
            lambda url, stream=False, timeout=None: _FakeResponse(b"", status=500)
        )

        with self.assertRaises(RedfishException):
            http.download("/redfish/v1/download/x.bin")
        client.close()

    def test_download_via_post_uses_content_disposition_filename(self) -> None:
        client = _make_client()
        http = client._http_client

        resp = _FakeResponse(b"\x1f\x8bDATA")
        resp.headers = {
            "Content-Disposition": 'attachment; filename="dump_ABC_20260902.tar.gz"'
        }
        http._session.post = (  # type: ignore[assignment]
            lambda url, json=None, stream=False, timeout=None: resp
        )

        with tempfile.TemporaryDirectory() as tmp:
            # Pass a directory -> filename taken from Content-Disposition.
            path = http.download_via_post(
                "/redfish/v1/.../DownloadAllLog", output_path=tmp + os.sep
            )
            self.assertEqual(
                os.path.basename(path), "dump_ABC_20260902.tar.gz"
            )
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), b"\x1f\x8bDATA")
        client.close()

    def test_download_via_post_bytes_mode(self) -> None:
        client = _make_client()
        http = client._http_client
        http._session.post = (  # type: ignore[assignment]
            lambda url, json=None, stream=False, timeout=None: _FakeResponse(b"BIN")
        )
        data = http.download_via_post("/x/Download", output_path=None)
        self.assertEqual(data, b"BIN")
        client.close()


# ---------------------------------------------------------------------------
# Model field
# ---------------------------------------------------------------------------


class TestLogEntryModel(unittest.TestCase):
    def test_additional_data_uri_alias(self) -> None:
        entry = LogEntry.model_validate(
            {"Id": "1", "AdditionalDataURI": "/redfish/v1/download/y.tar.gz"}
        )
        self.assertEqual(
            entry.additional_data_uri, "/redfish/v1/download/y.tar.gz"
        )


# ---------------------------------------------------------------------------
# Typed models: LogServicesCollection / DiagnosticService / ZteDumpProgress
# ---------------------------------------------------------------------------


class TestLogCollectModels(unittest.TestCase):
    """
    Contract tests for the models that replaced ``get_raw`` calls inside
    oem_extractors. If any BMC shape drifts, these should fail
    before a real device does.
    """

    def test_log_services_collection_top_level_action(self) -> None:
        # Inspur cs5280h3 layout (verified against a real BMC 10.27.97.153):
        # actions live at the TOP of Actions{}, not under Actions.Oem.
        # Target URL happens to be under /Oem/Public/... but the object key
        # is the OEM-style "#LogService.CollectAllLog" at the root.
        from redfish_sdk.models.log_collect import LogServicesCollection

        col = LogServicesCollection.model_validate({
            "@odata.id": "/x/LogServices",
            "Members": [],
            "Actions": {
                "#LogService.CollectAllLog": {
                    "target": "/x/Actions/Oem/Public/CollectAllLog"
                },
                "#LogService.DownloadAllLog": {
                    "target": "/x/Actions/Oem/Public/DownloadAllLog"
                },
            },
        })
        collect = col.oem_action("#LogService.CollectAllLog")
        self.assertIsNotNone(collect)
        self.assertEqual(collect.target, "/x/Actions/Oem/Public/CollectAllLog")
        download = col.oem_action("#LogService.DownloadAllLog")
        self.assertIsNotNone(download)
        self.assertEqual(download.target, "/x/Actions/Oem/Public/DownloadAllLog")

    def test_log_services_collection_direct_oem_action(self) -> None:
        # ZTE shape: {"Oem": {"#LogServices.Dump": {"target": "..."}}}
        from redfish_sdk.models.log_collect import LogServicesCollection

        col = LogServicesCollection.model_validate({
            "@odata.id": "/x/LogServices",
            "Members": [],
            "Actions": {"Oem": {"#LogServices.Dump": {"target": "/x/dump"}}},
        })
        action = col.oem_action("#LogServices.Dump")
        self.assertIsNotNone(action)
        self.assertEqual(action.target, "/x/dump")
        self.assertIsNone(col.oem_action("#NoSuch"))

    def test_log_services_collection_nested_oem_action(self) -> None:
        # Inspur shape: {"Oem": {"Public": {"#LogService.CollectAllLog": {...}}}}
        from redfish_sdk.models.log_collect import LogServicesCollection

        col = LogServicesCollection.model_validate({
            "@odata.id": "/x/LogServices",
            "Members": [],
            "Actions": {"Oem": {"Public": {
                "#LogService.CollectAllLog": {"target": "/x/collect"},
                "#LogService.DownloadAllLog": {"target": "/x/dl"},
            }}},
        })
        self.assertEqual(
            col.oem_action("#LogService.CollectAllLog").target, "/x/collect"
        )
        self.assertEqual(
            col.oem_action("#LogService.DownloadAllLog").target, "/x/dl"
        )

    def test_diagnostic_service_action_lookup(self) -> None:
        from redfish_sdk.models.log_collect import DiagnosticService

        ds = DiagnosticService.model_validate({
            "@odata.id": "/redfish/v1/Managers/1/DiagnosticService",
            "Id": "Diagnostic",
            "Actions": {
                "#DiagnosticService.CollectBlackBox": {"target": "/x/collect"},
                "#DiagnosticService.ExportBlackBox": {"target": "/x/export"},
            },
        })
        self.assertEqual(
            ds.action("#DiagnosticService.CollectBlackBox").target, "/x/collect"
        )
        self.assertEqual(
            ds.action("#DiagnosticService.ExportBlackBox").target, "/x/export"
        )
        self.assertIsNone(ds.action("#NoSuch"))

    def test_zte_dump_progress_valid_and_placeholder_tar_path(self) -> None:
        from redfish_sdk.models.log_collect import ZteDumpProgress

        real = ZteDumpProgress.model_validate({
            "State": "STATE_COMPLETED",
            "Percentage": "100",
            "TarPath": "/tmp/logs/ok.tar.gz",
            "Type": "AllLogs",
        })
        self.assertTrue(real.is_valid_tar_path())
        self.assertEqual(real.tar_path, "/tmp/logs/ok.tar.gz")
        self.assertEqual(real.type_, "AllLogs")

        idle = ZteDumpProgress.model_validate({
            "State": "STATE_FAILED",
            "TarPath": ".tar.gz",  # BMC's idle placeholder
        })
        self.assertFalse(idle.is_valid_tar_path())

        # snapshot() shape is what LogCollectFailedError.progress_history uses.
        snap = real.snapshot()
        self.assertEqual(snap["state"], "STATE_COMPLETED")
        self.assertEqual(snap["tar_path"], "/tmp/logs/ok.tar.gz")

    def test_task_new_fields(self) -> None:
        # Task now types Payload / Links.CreatedResources / AdditionalDataURI.
        raw = {
            "Id": "1",
            "Name": "Collect Task",
            "TaskState": "Completed",
            "Payload": {
                "HttpOperation": "POST",
                "TargetUri": (
                    "/redfish/v1/Systems/1/LogServices/Log/Actions/"
                    "LogService.CollectDiagnosticData"
                ),
            },
            "Links": {"CreatedResources": [
                {"@odata.id": "/redfish/v1/Systems/1/LogServices/Log/Entries/9"},
            ]},
            "AdditionalDataURI": "/redfish/v1/dl/9.tar.gz",
        }
        task = Task.model_validate(raw)
        self.assertEqual(task.payload.http_operation, "POST")
        self.assertIn("CollectDiagnosticData", task.payload.target_uri)
        self.assertEqual(len(task.links.created_resources), 1)
        self.assertEqual(
            task.links.created_resources[0].odata_id,
            "/redfish/v1/Systems/1/LogServices/Log/Entries/9",
        )
        self.assertEqual(task.additional_data_uri, "/redfish/v1/dl/9.tar.gz")


# ---------------------------------------------------------------------------
# VendorDetector: smoothcompute recognition
# ---------------------------------------------------------------------------


class TestVendorDetectSmoothcompute(unittest.TestCase):
    """The Vendor / Manufacturer keyword table must recognise smoothcompute."""

    def test_smoothcompute_in_keyword_table(self) -> None:
        from redfish_sdk.managers.oem_extractors.vendor_detect import (
            _VENDOR_KEYWORDS,
        )
        self.assertIn("smoothcompute", _VENDOR_KEYWORDS)
        self.assertIn("smoothcompute", _VENDOR_KEYWORDS["smoothcompute"])


if __name__ == "__main__":
    unittest.main()
