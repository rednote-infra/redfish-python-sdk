"""NtpService discovery accepts the standalone Managers/{id}/NtpService resource."""

import pytest

from redfish_sdk import RedfishClient
from redfish_sdk.exceptions import RedfishException, RedfishNotFoundError
from redfish_sdk.models.managers import Manager, NtpService

MANAGER_URI = "/redfish/v1/Managers/1"
NTP_URI = f"{MANAGER_URI}/NtpService"
NTP_PAYLOAD = {
    "@odata.id": NTP_URI,
    "@odata.type": "#NtpService.v1_0_0.NtpService",
    "ServiceEnabled": True,
    "PreferredNtpServer": "ntp.ntsc.ac.cn",
    "Port": 123,
}


@pytest.fixture
def ntp_client(monkeypatch):
    with RedfishClient(host="mock-bmc", username="user", password="password", verify_ssl=False) as client:
        routes = {}
        requests = []
        manager = Manager.model_validate({"Id": "1", "@odata.id": MANAGER_URI})
        monkeypatch.setattr(client._managers, "get", lambda manager_id=None: manager)

        def get(path, model):
            requests.append(path)
            if path not in routes:
                raise RedfishNotFoundError(path)
            payload = routes[path]
            if isinstance(payload, Exception):
                raise payload
            return model.model_validate(payload)

        monkeypatch.setattr(client._http_client, "get", get)
        yield client, manager, routes, requests


def test_ntp_service_prefers_oem_link(ntp_client):
    client, manager, routes, requests = ntp_client
    oem_uri = "/custom/ntp/1"
    manager.oem = Manager.model_validate(
        {"Oem": {"Public": {"NtpService": {"@odata.id": oem_uri}}}}
    ).oem
    routes[oem_uri] = {"@odata.id": oem_uri, "ServiceEnabled": True}

    service = client.get_ntp_service()

    assert service.odata_id == oem_uri
    assert requests == [oem_uri]


@pytest.mark.parametrize(
    "oem_block",
    [
        None,
        {"SnmpService": {"@odata.id": "/redfish/v1/Managers/1/SnmpService"}},
        {"Public": {"H5Viewer": {"@odata.id": "/redfish/v1/H5Viewer"}}},
    ],
)
def test_ntp_service_falls_back_to_standard_resource(ntp_client, oem_block):
    client, manager, routes, requests = ntp_client
    if oem_block is not None:
        manager.oem = Manager.model_validate({"Oem": oem_block}).oem
    routes[NTP_URI] = NTP_PAYLOAD

    service = client.get_ntp_service()

    assert isinstance(service, NtpService)
    assert service.odata_id == NTP_URI
    assert service.service_enabled is True
    assert getattr(service, "PreferredNtpServer", None) == "ntp.ntsc.ac.cn"
    assert requests == [NTP_URI]


def test_ntp_service_falls_back_when_oem_link_returns_404(ntp_client):
    client, manager, routes, requests = ntp_client
    oem_uri = "/custom/ntp/missing"
    manager.oem = Manager.model_validate(
        {"Oem": {"NtpService": {"@odata.id": oem_uri}}}
    ).oem
    routes[NTP_URI] = NTP_PAYLOAD

    service = client.get_ntp_service()

    assert service.odata_id == NTP_URI
    assert requests == [oem_uri, NTP_URI]


def test_ntp_service_raises_when_neither_oem_link_nor_standard_resource_exists(ntp_client):
    client, _, _, requests = ntp_client

    with pytest.raises(RedfishNotFoundError) as excinfo:
        client.get_ntp_service()

    assert str(excinfo.value).endswith(NTP_URI)
    assert requests == [NTP_URI]


def test_ntp_service_propagates_non_404_errors_from_standard_resource(ntp_client):
    client, _, routes, requests = ntp_client
    routes[NTP_URI] = RedfishException(500, "boom")

    with pytest.raises(RedfishException):
        client.get_ntp_service()

    assert requests == [NTP_URI]
