"""
Offline tests for smoothcompute OEM DiagnosticService discovery.

Pure-stdlib (``unittest``) — no BMC is contacted. Run with::

    python -m unittest tests.test_smoothcompute_oem_diag -v

Covers:
  - the standalone ``{manager}/DiagnosticService`` sub-resource layout
    (verified on a real 6415 X2 BMC) still resolves unchanged;
  - the inline ``Manager.Oem.<vendor>.DiagnosticService`` layout used by
    rebranded SKUs whose sub-resource URI answers 404;
  - embedded blocks that only advertise a link;
  - relative action targets;
  - vendor detection of the rebranded manufacturer string.
"""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from typing import Any, Dict, List

from redfish_sdk.exceptions import RedfishNotFoundError
from redfish_sdk.managers.oem_extractors import SmoothcomputeLogCollectStrategy
from redfish_sdk.managers.oem_extractors.vendor_detect import (
    _VENDOR_KEYWORDS,
    VendorDetector,
)

_MANAGER = "/redfish/v1/Managers/1"
_LOGSVCS = f"{_MANAGER}/LogServices"
_DIAG = f"{_MANAGER}/DiagnosticService"
_COLLECT = f"{_DIAG}/Actions/DiagnosticService.CollectBlackBox"
_EXPORT = f"{_DIAG}/Actions/DiagnosticService.ExportBlackBox"
_COLLECT_ACTION = "#DiagnosticService.CollectBlackInfo"
_DOWNLOAD_ACTION = "#DiagnosticService.DownloadBlackInfo"


def _actions(collect: str = _COLLECT, export: str = _EXPORT) -> Dict[str, Any]:
    return {
        _COLLECT_ACTION: {"target": collect},
        _DOWNLOAD_ACTION: {"target": export},
    }


class _FakeHttpClient:
    """Minimal ``_http_client`` stand-in: URL -> payload, 404 otherwise."""

    def __init__(self, routes: Dict[str, Any]) -> None:
        self.routes = routes
        self.calls: List[str] = []

    def get(self, path: str, model_class):
        self.calls.append(path)
        if path not in self.routes:
            raise RedfishNotFoundError(path)
        return model_class.model_validate(self.routes[path])


class _FakeClient:
    def __init__(self, routes: Dict[str, Any]) -> None:
        self._http_client = _FakeHttpClient(routes)


class TestDiagnosticServiceDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.strategy = SmoothcomputeLogCollectStrategy()

    def _collect(self, routes: Dict[str, Any]) -> Any:
        client = _FakeClient(routes)
        return self.strategy.discover_collect_target(client, _LOGSVCS, None)

    def test_subresource_layout_resolves(self) -> None:
        routes = {_DIAG: {"@odata.id": _DIAG, "Actions": _actions()}}
        self.assertEqual(self._collect(routes), _COLLECT)

    def test_subresource_relative_target_is_absolutised(self) -> None:
        routes = {
            _DIAG: {
                "@odata.id": _DIAG,
                "Actions": _actions(
                    collect="Actions/DiagnosticService.CollectBlackBox",
                ),
            }
        }
        self.assertEqual(self._collect(routes), _COLLECT)

    def test_embedded_oem_block_used_when_subresource_404(self) -> None:
        routes = {
            _MANAGER: {
                "@odata.id": _MANAGER,
                "Id": "1",
                "LogServices": {"@odata.id": _LOGSVCS},
                "Oem": {
                    "BMC": {
                        "BMCVersion": "0.80.2",
                        "DiagnosticService": {
                            "@odata.id": f"{_MANAGER}/Oem/BMC/DiagnosticService",
                            "Actions": _actions(),
                        },
                    }
                },
            }
        }
        client = _FakeClient(routes)
        self.assertEqual(
            self.strategy.discover_collect_target(client, _LOGSVCS, None),
            _COLLECT,
        )
        # Sub-resource is probed first, then the Manager OEM block.
        self.assertEqual(client._http_client.calls, [_DIAG, _MANAGER])

    def test_embedded_download_action_resolves(self) -> None:
        routes = {
            _MANAGER: {
                "@odata.id": _MANAGER,
                "Id": "1",
                "Oem": {"BMC": {"DiagnosticService": {"Actions": _actions()}}},
            }
        }
        client = _FakeClient(routes)
        target = self.strategy._diag_action_target_via_manager(
            client, _MANAGER, _DOWNLOAD_ACTION
        )
        self.assertEqual(target, _EXPORT)

    def test_embedded_link_is_followed(self) -> None:
        link = f"{_MANAGER}/Oem/BMC/DiagnosticService"
        routes = {
            _MANAGER: {
                "@odata.id": _MANAGER,
                "Id": "1",
                "Oem": {"BMC": {"DiagnosticService": {"@odata.id": link}}},
            },
            link: {"@odata.id": link, "Actions": _actions()},
        }
        self.assertEqual(self._collect(routes), _COLLECT)

    def test_returns_none_when_absent_everywhere(self) -> None:
        routes = {
            _MANAGER: {
                "@odata.id": _MANAGER,
                "Id": "1",
                "Oem": {"BMC": {"BMCVersion": "0.80.2"}},
            }
        }
        self.assertIsNone(self._collect(routes))

    def test_subresource_without_requested_action_falls_back(self) -> None:
        routes = {
            _DIAG: {"@odata.id": _DIAG, "Actions": {"#Other.Action": {"target": "/x"}}},
            _MANAGER: {
                "@odata.id": _MANAGER,
                "Id": "1",
                "Oem": {"BMC": {"DiagnosticService": {"Actions": _actions()}}},
            },
        }
        self.assertEqual(self._collect(routes), _COLLECT)


class TestVendorDetection(unittest.TestCase):
    def setUp(self) -> None:
        VendorDetector.clear_cache()

    @staticmethod
    def _client(manufacturer: str):
        system = SimpleNamespace(manufacturer=manufacturer, oem=None)
        return SimpleNamespace(get_system=lambda: system)

    def test_keyword_table_lists_rebranded_string(self) -> None:
        self.assertIn("ylx", _VENDOR_KEYWORDS["smoothcompute"])

    def test_detects_smoothcompute(self) -> None:
        self.assertEqual(
            VendorDetector.detect(self._client("smoothcompute")), "smoothcompute"
        )

    def test_detects_rebranded_manufacturer(self) -> None:
        self.assertEqual(
            VendorDetector.detect(self._client("YLX")), "smoothcompute"
        )

    def test_unknown_manufacturer_stays_generic(self) -> None:
        self.assertEqual(
            VendorDetector.detect(self._client("Acme Robotics")), "generic"
        )


if __name__ == "__main__":
    unittest.main()