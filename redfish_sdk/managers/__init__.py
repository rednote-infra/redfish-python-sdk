from .account import AccountServiceManager
from .chassis import ChassisManager
from .event import EventServiceManager
from .managers import ManagersManager
from .oem_extractors._legacy import install_legacy_strategy_aliases as _install_legacy_strategy_aliases
from .registries import RegistriesManager
from .session import SessionServiceManager
from .systems import SystemsManager
from .task import TaskServiceManager
from .update import UpdateServiceManager

__all__ = [
    "SystemsManager",
    "ChassisManager",
    "ManagersManager",
    "AccountServiceManager",
    "SessionServiceManager",
    "EventServiceManager",
    "UpdateServiceManager",
    "RegistriesManager",
    "TaskServiceManager",
]

_install_legacy_strategy_aliases(__name__)
