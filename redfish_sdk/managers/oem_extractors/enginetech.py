"""Enginetech OEM firewall resource placement."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .base import FIREWALL_RESOURCE, BaseOemExtractor, manager_oem_resource_uri

if TYPE_CHECKING:
    from ...models.managers import Manager

ENGINETECH_OEM_KEY = "Enginetech"
ENGINETECH_OEM_VENDOR = ENGINETECH_OEM_KEY.lower()


class EnginetechOemExtractor(BaseOemExtractor):
    """Retain default telemetry while supporting Enginetech's firewall child."""

    def get_firewall_fallback_uri(self, manager: Manager) -> Optional[str]:
        """Return a firewall path only when the Manager identifies this OEM layout."""
        return manager_oem_resource_uri(manager, ENGINETECH_OEM_KEY, FIREWALL_RESOURCE)
