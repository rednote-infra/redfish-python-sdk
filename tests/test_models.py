"""
Unit tests for the Redfish SDK models.
Tests data model creation, field mapping, and OEM vendor alias resolution.
"""
import pytest

from redfish_sdk.models.account import Account, AccountService, ExternalAccountProvider
from redfish_sdk.models.chassis import Chassis, PCIeDevice, Power
from redfish_sdk.models.common import Collection, Entity, Link
from redfish_sdk.models.drive import Drive
from redfish_sdk.models.managers import (
    HostInterface,
    HTTPSProtocol,
    NetworkProtocol,
    NTPProtocol,
    SNMPCommunity,
    SNMPProtocol,
)
from redfish_sdk.models.oem import Oem
from redfish_sdk.models.registry import Registry
from redfish_sdk.models.session import Session
from redfish_sdk.models.systems import Memory, Processor, System
from redfish_sdk.models.thermal import Fan
from redfish_sdk.models.update import UpdateService

# NOTE: Vendor-specific Fan/Drive OEM readings (SpeedRatio, drive temperature,
# DriveID, ...) are exercised in ``tests/test_oem_extractors.py``. The tests
# in this file cover only the model layer (field aliasing, extra-key
# preservation, top-level DMTF fields), which stays vendor-agnostic.


class TestLink:
    def test_basic_link(self):
        link = Link(**{"@odata.id": "/redfish/v1/Systems"})
        assert link.odata_id == "/redfish/v1/Systems"

    def test_link_extra_fields_ignored(self):
        link = Link(**{"@odata.id": "/redfish/v1/Systems", "extra": "value"})
        assert link.odata_id == "/redfish/v1/Systems"


class TestEntity:
    def test_entity_fields(self):
        entity = Entity(**{
            "@odata.id": "/redfish/v1/Systems/1",
            "@odata.type": "#ComputerSystem.v1_0_0.ComputerSystem",
            "Id": "1",
            "Name": "Server",
            "Description": "A test server",
            "@odata.etag": "W/\"abc123\"",
        })
        assert entity.odata_id == "/redfish/v1/Systems/1"
        assert entity.id == "1"
        assert entity.name == "Server"
        assert entity.odata_etag == "W/\"abc123\""


class TestSystem:
    def test_system_basic_fields(self):
        data = {
            "@odata.id": "/redfish/v1/Systems/1",
            "Id": "1",
            "Name": "Server",
            "Manufacturer": "Dell",
            "Model": "PowerEdge R740",
            "SerialNumber": "SN123456",
            "BiosVersion": "2.14.1",
            "PowerState": "On",
            "UUID": "12345678-1234-1234-1234-123456789abc",
        }
        system = System(**data)
        assert system.manufacturer == "Dell"
        assert system.model == "PowerEdge R740"
        assert system.serial_number == "SN123456"
        assert system.power_state == "On"

    def test_system_boot_section(self):
        data = {
            "@odata.id": "/redfish/v1/Systems/1",
            "Boot": {
                "BootSourceOverrideTarget": "Pxe",
                "BootSourceOverrideEnabled": "Once",
                "BootSourceOverrideMode": "UEFI",
                "BootSourceOverrideTarget@Redfish.AllowableValues": ["Pxe", "Hdd", "Cd"],
            }
        }
        system = System(**data)
        assert system.boot is not None
        assert system.boot.boot_source_override_target == "Pxe"
        assert "Hdd" in system.boot.allowable_values


class TestProcessor:
    def test_processor_fields(self):
        data = {
            "@odata.id": "/redfish/v1/Systems/1/Processors/CPU0",
            "Id": "CPU0",
            "Name": "Processor 0",
            "Model": "Intel(R) Xeon(R) Gold 6250",
            "Manufacturer": "Intel Corporation",
            "MaxSpeedMHz": 4200,
            "TotalCores": 8,
            "TotalThreads": 16,
            "Socket": "CPU0",
            "ProcessorType": "CPU",
        }
        cpu = Processor(**data)
        assert cpu.model == "Intel(R) Xeon(R) Gold 6250"
        assert cpu.total_cores == 8
        assert cpu.total_threads == 16


class TestMemory:
    def test_memory_fields(self):
        data = {
            "@odata.id": "/redfish/v1/Systems/1/Memory/DIMM0",
            "Id": "DIMM0",
            "Manufacturer": "Samsung",
            "CapacityMiB": 32768,
            "OperatingSpeedMhz": 3200,
            "MemoryDeviceType": "DDR4",
            "SerialNumber": "MEM123",
            "PartNumber": "M393A4K40CB2-CTD",
        }
        mem = Memory(**data)
        assert mem.manufacturer == "Samsung"
        assert mem.capacity_mib == 32768
        assert mem.operating_speed_mhz == 3200


class TestOem:
    def test_oem_with_public_key(self):
        """Huawei xFusion / iBMC OEM format."""
        data = {
            "Public": {
                "ProductName": "2288H V5",
                "BMCVersion": "3.26.8.B260",
            }
        }
        oem = Oem.model_validate(data)
        assert oem.bmc is not None
        assert oem.bmc.product_name == "2288H V5"
        assert oem.bmc.bmc_version == "3.26.8.B260"

    def test_oem_with_bmc_key(self):
        """Alternative OEM key (some vendors use 'BMC')."""
        data = {
            "BMC": {
                "ProductName": "Server Model X",
            }
        }
        oem = Oem.model_validate(data)
        assert oem.bmc is not None
        assert oem.bmc.product_name == "Server Model X"

    def test_oem_with_lenovo_key(self):
        """Lenovo OEM format."""
        data = {
            "Lenovo": {
                "SystemBoardSerialNumber": "LEN123",
            }
        }
        oem = Oem.model_validate(data)
        assert oem.bmc is not None
        assert oem.bmc.system_board_serial_number == "LEN123"

    def test_oem_empty(self):
        oem = Oem.model_validate({})
        assert oem.bmc is None


class TestPCIeDeviceOem:
    def test_device_bdf_remains_an_oem_only_field(self):
        device = PCIeDevice.model_validate(
            {
                "PCIeFunctions": {"@odata.id": "/redfish/v1/Chassis/1/PCIeDevices/1/PCIeFunctions"},
                "Oem": {"Public": {"DeviceBDF": "0000:41:00.0"}},
            }
        )

        assert device.pcie_functions.odata_id.endswith("/PCIeFunctions")
        assert device.oem.gpu_oem_public.device_bdf == "0000:41:00.0"
        assert not hasattr(device, "device_bdf")


class TestUpdateService:
    def test_standard_multipart_http_push_uri_alias(self):
        service = UpdateService.model_validate(
            {"MultipartHttpPushUri": "/redfish/v1/UpdateService/upload"}
        )

        assert service.multi_part_http_push_uri == "/redfish/v1/UpdateService/upload"

    def test_legacy_multipart_http_push_uri_alias(self):
        service = UpdateService.model_validate(
            {"MultiPartHttpPushUri": "/redfish/v1/UpdateService/legacy-upload"}
        )

        assert service.multi_part_http_push_uri == "/redfish/v1/UpdateService/legacy-upload"


class TestRegistry:
    def test_standard_and_legacy_registry_aliases(self):
        standard = Registry.model_validate({"Registry": "Base.1.0"})
        legacy = Registry.model_validate({"RegistryPrefix": "Base.1.0"})

        assert standard.registry_prefix == "Base.1.0"
        assert legacy.registry_prefix == "Base.1.0"


class TestNetworkProtocol:
    def test_standard_protocol_sections(self):
        protocol = NetworkProtocol.model_validate(
            {
                "HTTPS": {
                    "ProtocolEnabled": True,
                    "Port": 443,
                    "Certificates": {"@odata.id": "/redfish/v1/CertificateService/Certificates"},
                },
                "NTP": {
                    "ProtocolEnabled": True,
                    "NTPServers": ["ntp.example.com"],
                    "NetworkSuppliedServers": ["192.0.2.1"],
                },
                "SNMP": {
                    "ProtocolEnabled": True,
                    "CommunityStrings": ["public"],
                    "EnableSNMPv1": False,
                    "EnableSNMPv2c": True,
                    "EnableSNMPv3": True,
                    "TrapPort": 162,
                },
                "RFB": {"ProtocolEnabled": True, "Port": 5900},
            }
        )

        assert isinstance(protocol.https, HTTPSProtocol)
        assert protocol.https.certificates.odata_id == "/redfish/v1/CertificateService/Certificates"
        assert isinstance(protocol.ntp, NTPProtocol)
        assert protocol.ntp.ntp_servers == ["ntp.example.com"]
        assert protocol.ntp.network_supplied_servers == ["192.0.2.1"]
        assert isinstance(protocol.snmp, SNMPProtocol)
        assert protocol.snmp.community_strings == [
            SNMPCommunity(community_string="public")
        ]
        assert protocol.snmp.enable_snmp_v2c is True
        assert protocol.snmp.trap_port == 162
        assert protocol.rfb.protocol_enabled is True
        assert protocol.rfb.port == 5900

    @pytest.mark.parametrize(
        "servers",
        [
            ["ntp.example.com", None, None],
            [None, None],
        ],
    )
    def test_ntp_servers_with_null_entries(self, servers):
        """``NTPServers`` arrays may contain ``null`` entries."""
        protocol = NetworkProtocol.model_validate(
            {"NTP": {"NTPServers": servers}}
        )

        assert protocol.ntp is not None
        assert protocol.ntp.ntp_servers == servers

    def test_snmp_community_strings_with_null_entries(self):
        """``CommunityStrings`` arrays may contain ``null`` entries."""
        protocol = NetworkProtocol.model_validate(
            {
                "SNMP": {
                    "CommunityStrings": [
                        None,
                        "public",
                        {"Name": "private", "AccessMode": "ReadWrite",
                         "CommunityString": "private"},
                    ],
                },
            }
        )

        assert protocol.snmp.community_strings == [
            None,
            SNMPCommunity(community_string="public"),
            SNMPCommunity(name="private", access_mode="ReadWrite",
                          community_string="private"),
        ]


class TestRedfish2026ModelFields:
    def test_ntp_synchronization_diagnostics(self):
        protocol = NetworkProtocol.model_validate(
            {
                "NTP": {
                    "NTPState": "NotSynchronized",
                    "UnreachableServers": ["ntp1.example.com"],
                    "NotSynchronizedServers": ["ntp2.example.com"],
                }
            }
        )

        assert protocol.ntp.ntp_state == "NotSynchronized"
        assert protocol.ntp.unreachable_servers == ["ntp1.example.com"]
        assert protocol.ntp.not_synchronized_servers == ["ntp2.example.com"]

    def test_inventory_production_dates_and_processor_security_version(self):
        chassis = Chassis.model_validate(
            {"Id": "1", "ProductionDate": "2026-09-01T12:00:00Z"}
        )
        system = System.model_validate(
            {"Id": "1", "ProductionDate": "2026-09-02T12:00:00Z"}
        )
        processor = Processor.model_validate({"HardwareSecurityVersion": "3.2"})

        assert chassis.production_date == "2026-09-01T12:00:00Z"
        assert system.production_date == "2026-09-02T12:00:00Z"
        assert processor.hardware_security_version == "3.2"

    def test_session_authentication_source(self):
        session = Session.model_validate(
            {
                "UserName": "operator",
                "UserAuthenticationSource": "https://directory.example.com",
            }
        )

        assert session.user_authentication_source == "https://directory.example.com"

    def test_host_interface_credential_expiration(self):
        interface = HostInterface.model_validate(
            {
                "CredentialBootstrapping": {
                    "Enabled": True,
                    "EnableAfterReset": False,
                    "RoleId": "Operator",
                    "ExpirationWindowEnabled": True,
                    "ExpirationWindowMinutes": 30,
                    "OemWindowPolicy": "Preserved",
                }
            }
        )

        bootstrapping = interface.credential_bootstrapping
        assert bootstrapping.enabled is True
        assert bootstrapping.enable_after_reset is False
        assert bootstrapping.role_id == "Operator"
        assert bootstrapping.expiration_window_enabled is True
        assert bootstrapping.expiration_window_minutes == 30
        assert bootstrapping.model_extra["OemWindowPolicy"] == "Preserved"

    def test_account_service_authentication_configured_state(self):
        service = AccountService.model_validate(
            {
                "ActiveDirectory": {
                    "PasswordSet": True,
                    "Authentication": {
                        "AuthenticationType": "UsernameAndPassword",
                        "Password": None,
                        "PasswordSet": True,
                        "TokenSet": False,
                        "KerberosKeytabSet": True,
                        "VendorState": "Preserved",
                    },
                }
            }
        )
        standalone = ExternalAccountProvider.model_validate(
            {
                "Authentication": {
                    "PasswordSet": False,
                    "TokenSet": True,
                    "KerberosKeytabSet": False,
                }
            }
        )

        assert service.active_directory.password_set is True
        authentication = service.active_directory.authentication
        assert authentication.password_set is True
        assert authentication.token_set is False
        assert authentication.kerberos_keytab_set is True
        assert authentication.model_extra["Password"] is None
        assert authentication.model_extra["AuthenticationType"] == "UsernameAndPassword"
        assert authentication.model_extra["VendorState"] == "Preserved"
        assert standalone.authentication.token_set is True

    @pytest.mark.parametrize(
        ("model", "payload"),
        [
            (Chassis, {"Id": "1"}),
            (System, {"Id": "1"}),
            (Processor, {}),
            (Session, {}),
            (HostInterface, {}),
            (AccountService, {}),
        ],
    )
    def test_new_fields_remain_optional(self, model, payload):
        assert model.model_validate(payload) is not None


class TestFanModel:
    """Model-layer contract for Fan: OEM sub-tree is captured verbatim."""

    def test_fan_preserves_oem_subtree(self):
        """Vendor-specific Oem sub-keys are kept in ``oem.model_extra`` for
        the extractor package to read; no vendor-specific typed fields are
        added to the model itself."""
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Thermal#/Fans/0",
            "MemberId": "0",
            "Name": "Fan1",
            "Reading": 8000,
            "Oem": {"xFusion": {"SpeedRatio": 80}},
        }
        fan = Fan.model_validate(data)
        assert fan.name == "Fan1"
        assert fan.reading == 8000
        assert fan.oem is not None
        # Non-``Public`` vendor keys live in Oem.model_extra unchanged.
        assert (fan.oem.model_extra or {}).get("xFusion") == {"SpeedRatio": 80}

    def test_fan_without_oem(self):
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Thermal#/Fans/2",
            "MemberId": "2",
            "Name": "Fan3",
            "Reading": 6500,
        }
        fan = Fan.model_validate(data)
        assert fan.oem is None


class TestDriveModel:
    """Model-layer contract for Drive: top-level DMTF fields and raw OEM."""

    def test_drive_top_level_disk_temperature_celsius(self):
        """Nettrix exposes drive temperature at the top level."""
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Drives/3",
            "Id": "3",
            "Name": "Drive3",
            "DiskTemperatureCelsius": 29,
        }
        drive = Drive.model_validate(data)
        assert drive.disk_temperature_celsius == 29.0
        assert drive.oem is None

    def test_drive_preserves_oem_subtree(self):
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Drives/0",
            "Id": "0",
            "Name": "Drive0",
            "Oem": {"xFusion": {"TemperatureCelsius": "35", "DriveID": 3}},
        }
        drive = Drive.model_validate(data)
        assert drive.oem is not None
        assert (drive.oem.model_extra or {}).get("xFusion") == {
            "TemperatureCelsius": "35",
            "DriveID": 3,
        }

    def test_drive_without_oem_and_without_disk_temperature(self):
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Drives/5",
            "Id": "5",
            "Name": "Drive5",
            "CapacityBytes": 1024 * 1024 * 1024,
        }
        drive = Drive.model_validate(data)
        assert drive.oem is None
        assert drive.disk_temperature_celsius is None
        assert drive.capacity_bytes == 1024 * 1024 * 1024


class TestPower:
    def test_power_supply_fields(self):
        data = {
            "@odata.id": "/redfish/v1/Chassis/1/Power",
            "PowerSupplies": [
                {
                    "MemberId": "0",
                    "Name": "Power Supply 1",
                    "Manufacturer": "Delta",
                    "Model": "DPS-800AB-22 A",
                    "SerialNumber": "PSU123",
                    "PowerCapacityWatts": 800,
                    "PowerInputWatts": 700,
                    "PowerOutputWatts": 650,
                    "Status": {"State": "Enabled", "Health": "OK"},
                }
            ],
        }
        power = Power(**data)
        assert len(power.power_supplies) == 1
        psu = power.power_supplies[0]
        assert psu.manufacturer == "Delta"
        assert psu.power_capacity_watts == 800


class TestCollection:
    def test_collection_generic(self):
        col = Collection.model_construct(
            odata_id="/redfish/v1/Systems",
            members=[
                System.model_construct(odata_id="/redfish/v1/Systems/1", id="1"),
            ],
            members_count=1,
        )
        assert len(col.members) == 1
        assert col.members[0].id == "1"


class TestAccount:
    def test_account_fields(self):
        data = {
            "@odata.id": "/redfish/v1/AccountService/Accounts/Admin",
            "Id": "Admin",
            "UserName": "Admin",
            "RoleId": "Administrator",
            "Enabled": True,
            "Locked": False,
        }
        account = Account(**data)
        assert account.user_name == "Admin"
        assert account.role_id == "Administrator"
        assert account.enabled is True


class TestSession:
    def test_session_fields(self):
        data = {
            "@odata.id": "/redfish/v1/SessionService/Sessions/1",
            "Id": "1",
            "UserName": "Admin",
            "SessionType": "Redfish",
        }
        session = Session(**data)
        assert session.user_name == "Admin"
        assert session.x_auth_token is None  # Set separately from header


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
