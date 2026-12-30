"""Offline regression tests for Log model extensions and RedfishClient.download_log."""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Tuple

import pytest

from redfish_sdk import Log, RedfishClient, RedfishValidationError
from redfish_sdk.managers._log_helpers import (
    DOWNLOAD_ACTION,
    build_download_body,
    resolve_log_action_target,
)
from redfish_sdk.models.logs import LogActions, find_action_target

MOCK_HOST = os.environ.get("BMC_IP", "mock-bmc-host")
MOCK_USER = os.environ.get("BMC_USER", "mock-user")
MOCK_PASSWORD = os.environ.get("BMC_PASSWORD", "mock-password")


def _make_client() -> RedfishClient:
    return RedfishClient(
        host=MOCK_HOST,
        username=MOCK_USER,
        password=MOCK_PASSWORD,
        verify_ssl=False,
    )


class TestLogModelExtensions:
    def test_parses_log_entry_type_oem_and_actions(self):
        raw = {
            "@odata.id": "/redfish/v1/Systems/1/LogServices/SOL",
            "Id": "SOL",
            "Name": "SOL Log Service",
            "LogEntryType": "OEM",
            "ServiceEnabled": True,
            "Oem": {"VendorX": {"SerialSource": "HostUART0"}},
            "Actions": {
                "#LogService.ClearLog": {
                    "target": "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.ClearLog"
                },
                "#LogService.CollectDiagnosticData": {
                    "target": "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.CollectDiagnosticData"
                },
                "#LogService.DownloadLog": {
                    "target": "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.DownloadLog"
                },
            },
        }
        log = Log.model_validate(raw)
        assert log.log_entry_type == "OEM"
        assert log.oem == {"VendorX": {"SerialSource": "HostUART0"}}
        assert log.actions is not None
        assert log.actions.clear_log is not None
        assert log.actions.collect_diagnostic_data is not None
        assert log.actions.download_log is not None
        assert (
            log.actions.action_target(DOWNLOAD_ACTION)
            == "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.DownloadLog"
        )

    def test_find_action_target_supports_standard_and_oem_layouts(self):
        std_target = "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.DownloadLog"
        direct_oem_target = "/redfish/v1/Managers/1/LogServices/SOL/Actions/Oem/DownloadLog"
        vendor_oem_target = "/redfish/v1/Managers/1/LogServices/SOL/Actions/Oem/VendorX.DownloadLog"

        assert (
            find_action_target(
                LogActions.model_validate({DOWNLOAD_ACTION: {"target": std_target}}),
                DOWNLOAD_ACTION,
            )
            == std_target
        )
        assert (
            find_action_target(
                LogActions.model_validate({"Oem": {DOWNLOAD_ACTION: {"target": direct_oem_target}}}),
                DOWNLOAD_ACTION,
            )
            == direct_oem_target
        )
        assert (
            find_action_target(
                LogActions.model_validate(
                    {"Oem": {"VendorX": {DOWNLOAD_ACTION: {"target": vendor_oem_target}}}}
                ),
                DOWNLOAD_ACTION,
            )
            == vendor_oem_target
        )
        # Standard layout takes precedence over OEM layouts.
        assert (
            find_action_target(
                {
                    DOWNLOAD_ACTION: {"target": std_target},
                    "Oem": {DOWNLOAD_ACTION: {"target": direct_oem_target}},
                },
                DOWNLOAD_ACTION,
            )
            == std_target
        )

    def test_find_action_target_rejects_missing_or_blank_targets(self):
        assert find_action_target(None, DOWNLOAD_ACTION) is None
        assert find_action_target("not-a-mapping", DOWNLOAD_ACTION) is None
        assert find_action_target({DOWNLOAD_ACTION: {"target": "   "}}, DOWNLOAD_ACTION) is None
        assert find_action_target({"Oem": {"VendorX": {}}}, DOWNLOAD_ACTION) is None

        log = Log.model_validate({"@odata.id": "/redfish/v1/Managers/1/LogServices/SOL", "Id": "SOL"})
        assert resolve_log_action_target(log) is None


class TestBuildDownloadBody:
    def test_empty_body_streams_over_https(self):
        assert build_download_body() == {}

    def test_content_defaults_type_to_uri(self):
        assert build_download_body(content="/tmp/sol.log") == {
            "Content": "/tmp/sol.log",
            "Type": "URI",
        }

    def test_custom_export_type(self):
        assert build_download_body(content="/tmp/sol.log", export_type="Local") == {
            "Content": "/tmp/sol.log",
            "Type": "Local",
        }

    def test_export_type_without_content_raises(self):
        with pytest.raises(RedfishValidationError, match="export_type requires content"):
            build_download_body(export_type="URI")

    def test_blank_content_raises(self):
        with pytest.raises(RedfishValidationError, match="non-empty"):
            build_download_body(content="   ")


class TestClientDownloadLog:
    def test_download_from_log_instance_streams_without_refetch(self, monkeypatch):
        client = _make_client()
        target = "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.DownloadLog"
        log = Log.model_validate(
            {
                "@odata.id": "/redfish/v1/Systems/1/LogServices/SOL",
                "Id": "SOL",
                "Actions": {DOWNLOAD_ACTION: {"target": target}},
            }
        )

        get_calls: List[str] = []
        post_calls: List[Tuple[str, Optional[str], Optional[Dict[str, Any]]]] = []

        def fake_get(uri: str, model_cls: Any):
            get_calls.append(uri)
            return log

        def fake_download(path: str, output_path: Optional[str] = None, raw_body: Optional[Dict[str, Any]] = None):
            post_calls.append((path, output_path, raw_body))
            return b"serial log bytes"

        monkeypatch.setattr(client._http_client, "get", fake_get)
        monkeypatch.setattr(client._http_client, "download_via_post", fake_download)

        result = client.download_log(log)
        assert result == b"serial log bytes"
        assert get_calls == []
        assert post_calls == [(target, None, {})]

    def test_download_refetches_when_collection_member_omits_actions(self, monkeypatch):
        client = _make_client()
        odata_id = "/redfish/v1/Managers/1/LogServices/SOL"
        oem_target = f"{odata_id}/Actions/Oem/VendorX.DownloadLog"
        summary_log = Log.model_validate({"@odata.id": odata_id, "Id": "SOL"})
        full_log = Log.model_validate(
            {
                "@odata.id": odata_id,
                "Id": "SOL",
                "Actions": {"Oem": {"VendorX": {DOWNLOAD_ACTION: {"target": oem_target}}}},
            }
        )

        get_calls: List[str] = []
        post_calls: List[Tuple[str, Optional[str], Optional[Dict[str, Any]]]] = []

        def fake_get(uri: str, model_cls: Any):
            get_calls.append(uri)
            return full_log

        def fake_download(path: str, output_path: Optional[str] = None, raw_body: Optional[Dict[str, Any]] = None):
            post_calls.append((path, output_path, raw_body))
            return "/tmp/sol_download.log"

        monkeypatch.setattr(client._http_client, "get", fake_get)
        monkeypatch.setattr(client._http_client, "download_via_post", fake_download)

        result = client.download_log(summary_log, output_path="/tmp/sol_download.log")
        assert result == "/tmp/sol_download.log"
        assert get_calls == [odata_id]
        assert post_calls == [(oem_target, "/tmp/sol_download.log", {})]

    def test_download_accepts_odata_id_uri_for_system_or_manager(self, monkeypatch):
        client = _make_client()
        odata_id = "/redfish/v1/Managers/1/LogServices/SOL"
        target = f"{odata_id}/Actions/LogService.DownloadLog"
        full_log = Log.model_validate(
            {
                "@odata.id": odata_id,
                "Id": "SOL",
                "Actions": {DOWNLOAD_ACTION: {"target": target}},
            }
        )

        get_calls: List[str] = []
        post_calls: List[Tuple[str, Optional[str], Optional[Dict[str, Any]]]] = []

        def fake_get(uri: str, model_cls: Any):
            get_calls.append(uri)
            return full_log

        def fake_download(path: str, output_path: Optional[str] = None, raw_body: Optional[Dict[str, Any]] = None):
            post_calls.append((path, output_path, raw_body))
            return b"ok"

        monkeypatch.setattr(client._http_client, "get", fake_get)
        monkeypatch.setattr(client._http_client, "download_via_post", fake_download)

        assert client.download_log(odata_id) == b"ok"
        assert get_calls == [odata_id]
        assert post_calls == [(target, None, {})]

    def test_download_missing_action_on_uri_does_not_refetch_twice(self, monkeypatch):
        client = _make_client()
        odata_id = "/redfish/v1/Systems/1/LogServices/SOL"
        log_without_action = Log.model_validate({"@odata.id": odata_id, "Id": "SOL"})

        get_calls: List[str] = []
        monkeypatch.setattr(
            client._http_client,
            "get",
            lambda uri, model_cls: (get_calls.append(uri) or log_without_action),
        )

        with pytest.raises(RedfishValidationError, match=DOWNLOAD_ACTION):
            client.download_log(odata_id)
        assert get_calls == [odata_id]

    def test_download_rejects_invalid_log_argument(self):
        client = _make_client()
        with pytest.raises(RedfishValidationError):
            client.download_log("   ")
        with pytest.raises(RedfishValidationError):
            client.download_log(None)  # type: ignore[arg-type]

    def test_download_rejects_bare_log_id_without_requesting(self, monkeypatch):
        """A bare ``Id`` cannot be resolved without the parent scope."""
        client = _make_client()
        get_calls: List[str] = []
        monkeypatch.setattr(
            client._http_client,
            "get",
            lambda uri, model_cls: (get_calls.append(uri) or Log.model_validate({})),
        )

        with pytest.raises(RedfishValidationError, match="@odata.id"):
            client.download_log("SOL")
        assert get_calls == []

    def test_download_redacts_credentials_in_logs_but_preserves_request_body(
        self, monkeypatch, caplog
    ):
        client = _make_client()
        target = "/redfish/v1/Systems/1/LogServices/SOL/Actions/LogService.DownloadLog"
        log = Log.model_validate(
            {
                "@odata.id": "/redfish/v1/Systems/1/LogServices/SOL",
                "Id": "SOL",
                "Actions": {DOWNLOAD_ACTION: {"target": target}},
            }
        )
        remote_uri = "sftp://upload-user:super-secret-pass@10.0.0.5/logs/sol.log"
        captured_bodies: List[Optional[Dict[str, Any]]] = []

        def fake_download(path: str, output_path: Optional[str] = None, raw_body: Optional[Dict[str, Any]] = None):
            captured_bodies.append(raw_body)
            return b""

        monkeypatch.setattr(client._http_client, "download_via_post", fake_download)

        with caplog.at_level(logging.INFO, logger="redfish_sdk.managers._log_helpers"):
            client.download_log(log, content=remote_uri)

        assert captured_bodies == [{"Content": remote_uri, "Type": "URI"}]
        assert "super-secret-pass" not in caplog.text
        assert "upload-user" not in caplog.text
        assert "<redacted>@10.0.0.5/logs/sol.log" in caplog.text
