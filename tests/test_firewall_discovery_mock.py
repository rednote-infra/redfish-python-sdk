"""Named OEM links preserve public firewall and VNC discovery behavior."""

from collections import Counter
from unittest.mock import Mock

import pytest

from redfish_sdk import FirewallCollectionKind, RedfishClient
from redfish_sdk.exceptions import RedfishException, RedfishNotFoundError
from redfish_sdk.models.managers import FirewallRules, Manager


@pytest.fixture
def oem_client(monkeypatch):
    with RedfishClient(host="mock-bmc", username="user", password="password", verify_ssl=False) as client:
        routes = {}
        requests = []
        manager = Manager.model_validate({"Id": "Self", "@odata.id": "/managers/Self"})
        monkeypatch.setattr(client._managers, "get", lambda manager_id=None: manager)

        def get(path, model):
            requests.append(path)
            if path not in routes:
                raise RedfishNotFoundError(path)
            payload = routes[path]
            if isinstance(payload, Exception):
                raise payload
            return model.model_validate(payload)

        def get_raw(path):
            requests.append(path)
            if path not in routes:
                raise AssertionError(f"Unexpected GET {path}")
            return routes[path]

        monkeypatch.setattr(client._http_client, "get", get)
        monkeypatch.setattr(client._http_client, "get_raw", get_raw)
        yield client, manager, routes, requests


@pytest.mark.parametrize("vendor", [None, "Ami", "Enginetech", "xFusion"])
@pytest.mark.parametrize("uri", ["/custom/firewall/7", "/custom/Firewall/", "/custom/Firewall?view=rules"])
def test_firewall_follows_named_link_unchanged(oem_client, vendor, uri):
    client, manager, routes, requests = oem_client
    block = {"Firewall": {"@odata.id": uri}}
    manager.oem = Manager.model_validate({"Oem": block if vendor is None else {vendor: block}}).oem
    routes[uri] = {"@odata.id": uri, "Name": "Firewall"}

    assert client.get_firewall().odata_id == uri
    assert isinstance(client.get_firewall_rules(), FirewallRules)
    assert requests == [uri, uri]


def test_vnc_keeps_property_lookup_with_multiple_vendor_blocks(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {}, "xFusion": {"VncService": {"@odata.id": "/custom/console/1"}},
    }}).oem
    routes["/custom/console/1"] = {"@odata.id": "/custom/console/1", "SessionMode": "Shared"}

    assert client.get_vnc_service().session_mode == "Shared"
    assert requests == ["/custom/console/1"]


def test_vnc_falls_back_to_ami_path_without_named_link(oem_client):
    """Regression: AMI BMCs advertise Oem.Ami but no VncService link."""
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {}, "Ami": {"ProductName": "MegaRAC"},
    }}).oem
    routes["/managers/Self/Oem/Ami/VncService"] = {
        "@odata.id": "/managers/Self/Oem/Ami/VncService",
        "SessionMode": "Share",
        "Timeout": 600,
    }

    vnc = client.get_vnc_service()
    assert vnc.session_mode == "Share"
    assert vnc.timeout == 600
    assert requests == ["/managers/Self/Oem/Ami/VncService"]


def test_vnc_ami_fallback_skips_not_found_and_tries_rfb_service(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"Ami": {}}}).oem
    routes["/managers/Self/Oem/Ami/RfbService"] = {
        "@odata.id": "/managers/Self/Oem/Ami/RfbService",
        "SessionMode": "Private",
    }

    assert client.get_vnc_service().session_mode == "Private"
    assert requests == [
        "/managers/Self/Oem/Ami/VncService",
        "/managers/Self/Oem/Ami/RfbService",
    ]


@pytest.mark.parametrize("status", [401, 403, 500])
def test_vnc_ami_fallback_propagates_non_not_found_error(oem_client, status):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"Ami": {}}}).oem
    error = RedfishException(status, "Original VNC failure")
    routes["/managers/Self/Oem/Ami/VncService"] = error

    with pytest.raises(RedfishException) as caught:
        client.get_vnc_service()
    assert caught.value is error
    assert requests == ["/managers/Self/Oem/Ami/VncService"]


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_advertised_vnc_failure_does_not_probe_ami_paths(oem_client, status):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {"VncService": {"@odata.id": "/custom/advertised/vnc"}}, "Ami": {},
    }}).oem
    error = RedfishNotFoundError("/custom/advertised/vnc", message="Original VNC failure") if status == 404 else RedfishException(status, "Original VNC failure")
    routes["/custom/advertised/vnc"] = error

    with pytest.raises(RedfishException) as caught:
        client.get_vnc_service()
    assert caught.value is error
    assert requests == ["/custom/advertised/vnc"]


def test_missing_vnc_without_ami_metadata_does_not_probe_paths(oem_client):
    client, _, _, requests = oem_client
    with pytest.raises(RedfishNotFoundError):
        client.get_vnc_service()
    assert requests == []


def test_advertised_legacy_firewall_link_precedes_security_service(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"Public": {
        "FirewallRules": {"@odata.id": "/legacy/rules"},
        "SecurityService": {"@odata.id": "/unused/security"},
    }}}).oem
    routes["/legacy/rules"] = {"@odata.id": "/legacy/rules", "Members": []}
    assert client.get_firewall_rules().members == []
    assert requests == ["/legacy/rules"]


@pytest.mark.parametrize("nested", [False, True])
def test_security_service_firewall_link_layouts(oem_client, nested):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {"SecurityService": {"@odata.id": "/custom/security"}},
    }}).oem
    link = {"FirewallRules": {"@odata.id": "/custom/rules"}}
    routes["/custom/security"] = {"Links": link} if nested else link
    routes["/custom/rules"] = {"@odata.id": "/custom/rules", "ActiveStrategy": "Drop", "Rules": []}

    assert client.get_firewall().active_strategy == "Drop"
    assert requests == ["/custom/security", "/custom/rules"]


def test_security_service_keeps_nested_link_precedence(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {"SecurityService": {"@odata.id": "/custom/security"}},
    }}).oem
    routes["/custom/security"] = {
        "FirewallRules": {"@odata.id": "/new/rules"},
        "Links": {"FirewallRules": {"@odata.id": "/legacy/rules"}},
    }
    routes["/legacy/rules"] = {"@odata.id": "/legacy/rules"}

    assert client.get_firewall_rules().odata_id == "/legacy/rules"
    assert requests == ["/custom/security", "/legacy/rules"]


def test_security_service_without_firewall_keeps_ami_compatibility(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {"SecurityService": {"@odata.id": "/custom/security"}}, "Ami": {},
    }}).oem
    uri = "/managers/Self/Oem/Ami/Firewall"
    routes.update({"/custom/security": {}, uri: {"@odata.id": uri}})

    assert client.get_firewall().odata_id == uri
    assert requests[0] == "/custom/security"
    assert set(requests) == {"/custom/security", uri}


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_advertised_security_errors_are_not_replaced(oem_client, status):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {
        "Public": {"SecurityService": {"@odata.id": "/custom/security"}}, "Ami": {},
    }}).oem
    error = RedfishException(status, "Original downstream message")
    routes["/custom/security"] = error

    with pytest.raises(RedfishException) as caught:
        client.get_firewall()
    assert caught.value is error
    assert caught.value.message == "Original downstream message"
    assert requests == ["/custom/security"]


def test_collection_members_are_fetched_once_and_keep_pagination(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"Firewall": {"@odata.id": "/firewall"}}}).oem
    routes.update({
        "/firewall": {"@odata.id": "/firewall", "IPRules": {"@odata.id": "/custom/ip-rules"}},
        "/custom/ip-rules": {
            "@odata.id": "/custom/ip-rules", "Members": [{"@odata.id": "/rules/a"}],
            "Members@odata.nextLink": "/custom/ip-rules?page=2",
        },
        "/custom/ip-rules?page=2": {"Members": [{"@odata.id": "/rules/b"}]},
        "/rules/a": {"Id": "a", "@odata.id": "/rules/a", "IPAddress1": "192.0.2.1"},
        "/rules/b": {"Id": "b", "@odata.id": "/rules/b", "IPAddress1": "192.0.2.2"},
    })

    result = client.get_firewall_ip_rules()
    assert [rule.id for rule in result] == ["a", "b"]
    assert result.is_partial is False
    assert all(count == 1 for count in Counter(requests).values())


def test_missing_firewall_does_not_probe_unrelated_vendor_paths(oem_client):
    client, manager, _, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"xFusion": {}}}).oem
    with pytest.raises(RedfishNotFoundError):
        client.get_firewall()
    assert requests == []


@pytest.mark.parametrize("strict", [False, True])
def test_firewall_members_preserve_shared_collection_error_policy(oem_client, strict):
    client, manager, routes, _ = oem_client
    client.strict_collection_errors = strict
    manager.oem = Manager.model_validate({"Oem": {"Firewall": {"@odata.id": "/firewall"}}}).oem
    error = RedfishException(500, "Original member failure")
    routes.update({
        "/firewall": {"IPRules": {"@odata.id": "/index"}},
        "/index": {"Members": [{"@odata.id": "/missing/member"}]},
        "/missing/member": error,
    })
    if strict:
        with pytest.raises(RedfishException) as caught:
            client.get_firewall_ip_rules()
        assert caught.value is error
    else:
        result = client.get_firewall_ip_rules()
        assert result == []
        assert result.is_partial
        assert result.failures[0].error is error


def test_collection_kind_accepts_named_enum(oem_client):
    client, manager, routes, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"Firewall": {"@odata.id": "/firewall"}}}).oem
    routes.update({
        "/firewall": {"IPRules": {"@odata.id": "/index"}},
        "/index": {"Members": [], "Members@odata.count": 0},
    })
    assert client.get_firewall_rule_collection(kind=FirewallCollectionKind.IP_RULES).members_count == 0
    assert requests == ["/firewall", "/index"]


def test_public_collection_getters_delegate_to_manager(oem_client, monkeypatch):
    client, _, _, _ = oem_client
    for name in ("firewall_ip_rules", "firewall_port_rules", "firewall_config_entries"):
        operation = Mock(return_value=[])
        monkeypatch.setattr(client._managers, name, operation, raising=False)
        assert getattr(client, "get_" + name)("Self") == []
        operation.assert_called_once_with("Self")


@pytest.mark.parametrize(
    ("service_key", "method_name", "uri", "payload"),
    [
        ("SnmpService", "get_snmp_service", "/custom/snmp", {"@odata.id": "/custom/snmp", "SnmpV2CEnable": True}),
        ("SyslogService", "get_syslog_service", "/custom/syslog", {"@odata.id": "/custom/syslog", "ServiceEnabled": True}),
    ],
)
@pytest.mark.parametrize("scope", ["top", "Public", "Ami"])
def test_named_service_links_accept_plain_string_uris(oem_client, scope, service_key, method_name, uri, payload):
    client, manager, routes, requests = oem_client
    oem = {service_key: uri} if scope == "top" else {scope: {service_key: uri}}
    manager.oem = Manager.model_validate({"Oem": oem}).oem
    routes[uri] = payload

    service = getattr(client, method_name)()

    assert service.odata_id == uri
    assert requests == [uri]


def test_named_service_link_ignores_blank_scalar_uri(oem_client):
    client, manager, _, requests = oem_client
    manager.oem = Manager.model_validate({"Oem": {"SnmpService": "   "}}).oem
    with pytest.raises(RedfishNotFoundError):
        client.get_snmp_service()
    assert requests == []
