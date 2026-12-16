"""Managers own common I/O while OEM policies supply request differences."""

from unittest.mock import Mock

import pytest

from redfish_sdk import RedfishClient
from redfish_sdk.managers.managers import ManagersManager
from redfish_sdk.managers.oem_extractors import BaseUpdateStrategy, GenericLogCollectStrategy, GenericUpdateStrategy
from redfish_sdk.managers.oem_extractors.enginetech import EnginetechUpdateStrategy
from redfish_sdk.managers.oem_extractors.h3c import H3cUpdateStrategy
from redfish_sdk.managers.oem_extractors.inspur import InspurUpdateStrategy
from redfish_sdk.managers.oem_extractors.lenovo import LenovoUpdateStrategy
from redfish_sdk.managers.oem_extractors.nettrix import NettrixUpdateStrategy
from redfish_sdk.managers.oem_extractors.xfusion import XFusionUpdateStrategy
from redfish_sdk.managers.oem_extractors.zte import ZteUpdateStrategy
from redfish_sdk.managers.update import UpdateServiceManager
from redfish_sdk.models.common import RedfishResponse
from redfish_sdk.models.task import Task
from redfish_sdk.oem import OemCategory


@pytest.fixture
def client(monkeypatch):
    with RedfishClient("mock-bmc", "user", "password", verify_ssl=False) as sdk:
        monkeypatch.setattr(sdk._http_client, "_request", Mock(side_effect=AssertionError("Unexpected transport request")))
        yield sdk


@pytest.mark.parametrize("strategy, protocol, options, expected", [
    (GenericUpdateStrategy, "HTTP", {}, {"TransferProtocol": "HTTP"}),
    (EnginetechUpdateStrategy, "HTTP", {"targets": ["/firmware/bmc"]}, {"Targets": ["/firmware/bmc"]}),
    (H3cUpdateStrategy, "HTTP", {"preserve_config": False}, {"Oem": {"Public": {"Preserve": "Restore"}}}),
    (InspurUpdateStrategy, "HTTPS", {"pfr_type": False}, {"Oem": {"Public": {"PFRType": False}}}),
    (LenovoUpdateStrategy, "HTTPS", {"targets": ["/firmware/bmc"]}, {"Targets": ["/firmware/bmc"]}),
    (NettrixUpdateStrategy, "HTTPS", {"preserve_config": False}, {"SaveConfig": False}),
    (XFusionUpdateStrategy, "HTTPS", {"active_mode": "ResetBMC"}, {"ActiveMode": "ResetBMC"}),
    (ZteUpdateStrategy, "HTTPS", {"preserve_config": False}, {"Oem": {"Public": {"PreserveConf": False}}}),
])
def test_update_body_policies_are_pure_and_keep_defaults(strategy, protocol, options, expected):
    body = strategy().build_body("https://example.test/fw.bin", **options)
    assert body["ImageURI"] == "https://example.test/fw.bin"
    if strategy is H3cUpdateStrategy:
        assert "TransferProtocol" not in body
    else:
        assert body["TransferProtocol"] == protocol
    for name, value in expected.items():
        assert body[name] == value


def test_standard_update_execution_is_owned_by_manager(client, monkeypatch):
    response = RedfishResponse()
    execute = Mock(return_value=response)
    monkeypatch.setattr(UpdateServiceManager, "_execute_simple_update", execute, raising=False)
    strategy = NettrixUpdateStrategy()
    assert strategy.execute(client, "https://example.test/fw.bin", preserve_config=False) is response
    execute.assert_called_once_with(strategy, "https://example.test/fw.bin", "HTTPS", None, preserve_config=False)


def test_existing_complete_update_provider_needs_no_new_body_hook(client):
    response = RedfishResponse()

    class LegacyUpdate(BaseUpdateStrategy):
        def execute(self, client, image_uri, transfer_protocol="HTTP", targets=None, **kwargs):
            return response

    client.oem_providers.register(OemCategory.UPDATE, "legacy-example", LegacyUpdate())
    assert client.simple_update("https://example.test/fw.bin", vendor="legacy-example") is response


@pytest.mark.parametrize("method, manager_method, args", [
    ("trigger", "_trigger_diagnostic_data", ("/logs",)),
    ("wait_until_ready", "_wait_for_diagnostic_data", (Task.model_construct(id="1"),)),
    ("download_artifact", "_download_diagnostic_artifact", (Task.model_construct(id="1"),)),
    ("extract_download_uri", "_diagnostic_download_uri", (Task.model_construct(id="1"),)),
])
def test_default_diagnostic_execution_is_owned_by_manager(client, monkeypatch, method, manager_method, args):
    expected = object()
    execute = Mock(return_value=expected)
    monkeypatch.setattr(ManagersManager, manager_method, execute, raising=False)
    assert getattr(GenericLogCollectStrategy(), method)(client, *args) is expected
    execute.assert_called_once()
