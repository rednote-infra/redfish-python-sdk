"""Vendor extractors supply firewall paths without executing HTTP requests."""

from http import HTTPStatus

import pytest

from redfish_sdk import RedfishClient
from redfish_sdk.exceptions import RedfishException, RedfishNotFoundError
from redfish_sdk.managers.oem_extractors import GenericOemExtractor, OemExtractorRegistry
from redfish_sdk.models.managers import Manager


@pytest.mark.parametrize("vendor", ["ami", "enginetech"])
def test_vendor_extractor_builds_path_from_manager_uri(vendor):
    key = "Ami" if vendor == "ami" else "Enginetech"
    manager = Manager.model_validate({"@odata.id": "/custom/managers/Self/", "Oem": {key: {}}})
    extractor = OemExtractorRegistry.get(vendor)
    assert extractor.get_firewall_fallback_uri(manager) == f"/custom/managers/Self/Oem/{key}/Firewall"
    assert extractor.get_firewall_fallback_uri(Manager.model_validate({"@odata.id": "/manager"})) is None
    assert extractor.get_firewall_fallback_uri(Manager.model_validate({"Oem": {key: {}}})) is None


def test_generic_extractor_has_no_guessed_firewall_path():
    assert GenericOemExtractor().get_firewall_fallback_uri(Manager.model_validate({"@odata.id": "/manager"})) is None


def test_ami_extractor_vnc_fallback_paths():
    manager = Manager.model_validate({
        "@odata.id": "/custom/managers/Self/", "Oem": {"Ami": {}},
    })
    extractor = OemExtractorRegistry.get("ami")
    assert extractor.get_vnc_fallback_uris(manager) == [
        "/custom/managers/Self/Oem/Ami/VncService",
        "/custom/managers/Self/Oem/Ami/RfbService",
    ]
    bare = Manager.model_validate({"@odata.id": "/manager"})
    assert extractor.get_vnc_fallback_uris(bare) == []


def test_generic_extractor_has_no_vnc_fallback_paths():
    assert GenericOemExtractor().get_vnc_fallback_uris(
        Manager.model_validate({"@odata.id": "/manager"})
    ) == []


def test_registry_collects_vnc_fallback_paths_without_duplicates(monkeypatch):
    monkeypatch.setattr(OemExtractorRegistry, "_extractors", dict(OemExtractorRegistry._extractors))
    OemExtractorRegistry.register("ami-alias", OemExtractorRegistry.get("ami"))
    manager = Manager.model_validate({"@odata.id": "/manager", "Oem": {"Ami": {}}})
    uris = OemExtractorRegistry.get_vnc_fallback_uris(manager)
    assert uris == ["/manager/Oem/Ami/VncService", "/manager/Oem/Ami/RfbService"]


def test_registry_vnc_fallback_tolerates_legacy_extractors(monkeypatch):
    monkeypatch.setattr(OemExtractorRegistry, "_extractors", dict(OemExtractorRegistry._extractors))
    OemExtractorRegistry.register("legacy", object())  # no get_vnc_fallback_uris hook
    manager = Manager.model_validate({"@odata.id": "/manager"})
    assert OemExtractorRegistry.get_vnc_fallback_uris(manager) == []


def test_registry_preserves_matching_vendor_order():
    manager = Manager.model_validate({"@odata.id": "/manager", "Oem": {"Enginetech": {}, "Ami": {}}})
    assert OemExtractorRegistry.get_firewall_fallback_uris(manager) == [
        "/manager/Oem/Ami/Firewall", "/manager/Oem/Enginetech/Firewall",
    ]


def test_registry_preserves_legacy_extensions_and_deduplicates_aliases(monkeypatch):
    monkeypatch.setattr(OemExtractorRegistry, "_extractors", dict(OemExtractorRegistry._extractors))
    OemExtractorRegistry.register("legacy", object())
    OemExtractorRegistry.register("ami-alias", OemExtractorRegistry.get("ami"))
    manager = Manager.model_validate({"@odata.id": "/manager", "Oem": {"Ami": {}}})
    assert OemExtractorRegistry.get_firewall_fallback_uris(manager) == ["/manager/Oem/Ami/Firewall"]


def test_manager_uses_registered_firewall_strategy(monkeypatch):
    class ExampleExtractor(GenericOemExtractor):
        def get_firewall_fallback_uri(self, manager):
            return "/custom/diagnostics/firewall"

    monkeypatch.setattr(OemExtractorRegistry, "_extractors", dict(OemExtractorRegistry._extractors))
    OemExtractorRegistry.register("example", ExampleExtractor())
    manager = Manager.model_validate({"@odata.id": "/manager", "Id": "Self"})
    with RedfishClient(host="mock-bmc", username="user", password="password", verify_ssl=False) as client:
        monkeypatch.setattr(client._managers, "get", lambda manager_id=None: manager)
        requests = []

        def get(path, model):
            requests.append(path)
            assert path == "/custom/diagnostics/firewall"
            return model.model_validate({"@odata.id": path})

        monkeypatch.setattr(client._http_client, "get", get)
        assert client.get_firewall().odata_id == "/custom/diagnostics/firewall"
        assert requests


@pytest.mark.parametrize("status", [HTTPStatus.NOT_FOUND, HTTPStatus.UNAUTHORIZED, HTTPStatus.INTERNAL_SERVER_ERROR])
def test_matching_vendor_probe_continues_only_on_not_found(monkeypatch, status):
    manager = Manager.model_validate({"@odata.id": "/manager", "Oem": {"Ami": {}, "Enginetech": {}}})
    with RedfishClient(host="mock-bmc", username="user", password="password", verify_ssl=False) as client:
        monkeypatch.setattr(client._managers, "get", lambda manager_id=None: manager)
        requests = []
        error = RedfishNotFoundError("/manager/Oem/Ami/Firewall") if status == HTTPStatus.NOT_FOUND else RedfishException(status, "Original failure")

        def get(path, model):
            requests.append(path)
            if path == "/manager/Oem/Ami/Firewall":
                raise error
            assert path == "/manager/Oem/Enginetech/Firewall"
            return model.model_validate({"@odata.id": path})

        monkeypatch.setattr(client._http_client, "get", get)
        if status == HTTPStatus.NOT_FOUND:
            assert client.get_firewall().odata_id == "/manager/Oem/Enginetech/Firewall"
        else:
            with pytest.raises(RedfishException) as caught:
                client.get_firewall()
            assert caught.value is error
            assert requests == ["/manager/Oem/Ami/Firewall"]
