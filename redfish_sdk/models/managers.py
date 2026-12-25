"""
Manager (BMC) resource models.

"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    RootModel,
    field_validator,
)

from .actions import ActionDescriptor, ActionMap
from .common import Entity, Link, Status
from .oem import Oem


class CommandShell(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    connect_types_supported: Optional[List[str]] = Field(None, alias="ConnectTypesSupported")
    max_concurrent_sessions: Optional[int] = Field(None, alias="MaxConcurrentSessions")
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")


class GraphicalConsole(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    connect_types_supported: Optional[List[str]] = Field(None, alias="ConnectTypesSupported")
    max_concurrent_sessions: Optional[int] = Field(None, alias="MaxConcurrentSessions")
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")


class SerialConsole(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    connect_types_supported: Optional[List[str]] = Field(None, alias="ConnectTypesSupported")
    max_concurrent_sessions: Optional[int] = Field(None, alias="MaxConcurrentSessions")
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")


class ManagerResetAction(ActionDescriptor):
    reset_type_allowable_values: Optional[List[str]] = Field(None, alias="ResetType@Redfish.AllowableValues")


class ManagerActions(ActionMap):
    manager_reset: Optional[ManagerResetAction] = Field(None, alias="#Manager.Reset")
    oem: Optional[Dict[str, Any]] = Field(None, alias="Oem")

    @field_validator("manager_reset", mode="before")
    @classmethod
    def valid_descriptor(cls, value: Any) -> Any:
        return value if isinstance(value, (dict, ManagerResetAction)) else None


class ManagerResetRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    reset_type: str = Field(..., alias="ResetType")


class Manager(Entity):
    """
    Represents a BMC (Baseboard Management Controller) manager.
    Endpoint: /redfish/v1/Managers/{managerId}

    """
    date_time: Optional[str] = Field(None, alias="DateTime")
    date_time_local_offset: Optional[str] = Field(None, alias="DateTimeLocalOffset")
    command_shell: Optional[CommandShell] = Field(None, alias="CommandShell")
    graphical_console: Optional[GraphicalConsole] = Field(None, alias="GraphicalConsole")
    serial_console: Optional[SerialConsole] = Field(None, alias="SerialConsole")
    dedicated_network_ports: Optional[Link] = Field(None, alias="DedicatedNetworkPorts")
    ethernet_interfaces: Optional[Link] = Field(None, alias="EthernetInterfaces")
    firmware_version: Optional[str] = Field(None, alias="FirmwareVersion")
    host_interfaces: Optional[Link] = Field(None, alias="HostInterfaces")
    log_services: Optional[Link] = Field(None, alias="LogServices")
    manager_type: Optional[str] = Field(None, alias="ManagerType")
    model: Optional[str] = Field(None, alias="Model")
    network_protocol: Optional[Link] = Field(None, alias="NetworkProtocol")
    power_state: Optional[str] = Field(None, alias="PowerState")
    security_policy: Optional[Link] = Field(None, alias="SecurityPolicy")
    serial_interfaces: Optional[Link] = Field(None, alias="SerialInterfaces")
    virtual_media: Optional[Link] = Field(None, alias="VirtualMedia")
    service_entry_point_uuid: Optional[str] = Field(None, alias="ServiceEntryPointUUID")
    status: Optional[Status] = Field(None, alias="Status")
    uuid: Optional[str] = Field(None, alias="UUID")
    oem: Optional[Oem] = Field(None, alias="Oem")
    # Redfish Actions block (e.g. #Manager.Reset, #Manager.ResetToDefaults,
    # OEM downloads such as #Manager.GeneralDownload).
    actions: Optional[ManagerActions] = Field(None, alias="Actions")


# ---------------------------------------------------------------------------
# NetworkProtocol
# ---------------------------------------------------------------------------

class ProtocolConfig(BaseModel):
    """Generic protocol configuration (SSH, HTTPS, IPMI, etc.)."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    port: Optional[int] = Field(None, alias="Port")
    protocol_enabled: Optional[bool] = Field(None, alias="ProtocolEnabled")


class SerialInterface(Entity):
    """Optional Manager serial port, including AMI IPMI-SOL configuration."""

    interface_enabled: Optional[bool] = Field(None, alias="InterfaceEnabled")
    bit_rate: Optional[str] = Field(None, alias="BitRate")
    data_bits: Optional[str] = Field(None, alias="DataBits")
    stop_bits: Optional[str] = Field(None, alias="StopBits")
    parity: Optional[str] = Field(None, alias="Parity")
    flow_control: Optional[str] = Field(None, alias="FlowControl")
    connector_type: Optional[str] = Field(None, alias="ConnectorType")
    pin_out: Optional[str] = Field(None, alias="PinOut")
    signal_type: Optional[str] = Field(None, alias="SignalType")
    actions: Optional[Dict[str, Any]] = Field(None, alias="Actions")
    oem: Optional[Dict[str, Any]] = Field(None, alias="Oem")


class SerialInterfacePatch(Entity):
    """Only explicitly supplied serial configuration fields are sent."""

    odata_etag: Optional[str] = Field(None, alias="@odata.etag", exclude=True)
    interface_enabled: Optional[bool] = Field(None, alias="InterfaceEnabled")
    bit_rate: Optional[str] = Field(None, alias="BitRate")
    data_bits: Optional[str] = Field(None, alias="DataBits")
    stop_bits: Optional[str] = Field(None, alias="StopBits")
    parity: Optional[str] = Field(None, alias="Parity")
    flow_control: Optional[str] = Field(None, alias="FlowControl")


class HTTPSProtocol(ProtocolConfig):
    """DMTF-standard HTTPS protocol configuration."""
    certificates: Optional[Link] = Field(None, alias="Certificates")


class NTPProtocol(ProtocolConfig):
    """DMTF-standard NTP protocol configuration."""
    ntp_servers: Optional[List[Optional[str]]] = Field(
        None, alias="NTPServers"
    )
    network_supplied_servers: Optional[List[str]] = Field(
        None, alias="NetworkSuppliedServers"
    )
    ntp_state: Optional[str] = Field(None, alias="NTPState")
    unreachable_servers: Optional[List[str]] = Field(
        None, alias="UnreachableServers"
    )
    not_synchronized_servers: Optional[List[str]] = Field(
        None, alias="NotSynchronizedServers"
    )


class SNMPCommunity(BaseModel):
    """SNMP community entry.

    DMTF ``ManagerNetworkProtocol.v1_5_0+`` requires ``CommunityStrings``
    to be an array of objects (see SNMPCommunity in the official schema);
    plain-string arrays from some vendors are normalized by a validator.

    """
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    name: Optional[str] = Field(None, alias="Name")
    community_string: Optional[str] = Field(
        None, alias="CommunityString", repr=False
    )
    access_mode: Optional[str] = Field(None, alias="AccessMode")
    restrict_community_to_ipv4_address_range: Optional[bool] = Field(
        None, alias="RestrictCommunityToIPv4AddressRange"
    )
    ipv4_address_range_lower: Optional[str] = Field(
        None, alias="IPv4AddressRangeLower"
    )
    ipv4_address_range_upper: Optional[str] = Field(
        None, alias="IPv4AddressRangeUpper"
    )


class SNMPProtocol(ProtocolConfig):
    """DMTF-standard SNMP protocol configuration."""
    authentication_protocol: Optional[str] = Field(None, alias="AuthenticationProtocol")
    community_strings: Optional[List[Optional[SNMPCommunity]]] = Field(
        None, alias="CommunityStrings"
    )
    enable_snmp_v1: Optional[bool] = Field(None, alias="EnableSNMPv1")
    enable_snmp_v2c: Optional[bool] = Field(None, alias="EnableSNMPv2c")
    enable_snmp_v3: Optional[bool] = Field(None, alias="EnableSNMPv3")
    encryption_protocol: Optional[str] = Field(None, alias="EncryptionProtocol")
    trap_port: Optional[int] = Field(None, alias="TrapPort")

    @field_validator("community_strings", mode="before")
    @classmethod
    def _normalize_community_strings(cls, value: Any) -> Any:
        """Normalize vendor variations of ``CommunityStrings``.

        Per DMTF ``ManagerNetworkProtocol.v1_5_0+``, each element shall be an
        ``SNMPCommunity`` object, e.g.::

            "CommunityStrings": [
                {"Name": null, "AccessMode": "Limited",
                 "CommunityString": "public"}
            ]

        Some vendors return a plain string array instead, and arrays may
        contain ``null`` entries (Redfish allows patching an element to
        ``null`` to remove it).  Normalize each string element into
        ``{"CommunityString": <str>}`` so both forms parse into
        ``SNMPCommunity`` models; dicts and ``null`` entries pass through
        unchanged (``null`` maps to ``None`` via ``Optional[SNMPCommunity]``).
        """
        if isinstance(value, list):
            return [
                {"CommunityString": item} if isinstance(item, str) else item
                for item in value
            ]
        return value


class NetworkProtocol(Entity):
    """
    Network protocol configuration for a manager (BMC).
    Endpoint: /redfish/v1/Managers/{managerId}/NetworkProtocol

    """
    fqdn: Optional[str] = Field(None, alias="FQDN")
    host_name: Optional[str] = Field(None, alias="HostName")
    http: Optional[ProtocolConfig] = Field(None, alias="HTTP")
    https: Optional[HTTPSProtocol] = Field(None, alias="HTTPS")
    ipmi: Optional[ProtocolConfig] = Field(None, alias="IPMI")
    ntp: Optional[NTPProtocol] = Field(None, alias="NTP")
    ssh: Optional[ProtocolConfig] = Field(None, alias="SSH")
    snmp: Optional[SNMPProtocol] = Field(None, alias="SNMP")
    virtual_media: Optional[ProtocolConfig] = Field(None, alias="VirtualMedia")
    kvmip: Optional[ProtocolConfig] = Field(None, alias="KVMIP")
    rfb: Optional[ProtocolConfig] = Field(None, alias="RFB")
    status: Optional[Status] = Field(None, alias="Status")


# ---------------------------------------------------------------------------
# EthernetInterface
# ---------------------------------------------------------------------------

class IPv4Address(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    address: Optional[str] = Field(None, alias="Address")
    address_origin: Optional[str] = Field(None, alias="AddressOrigin")
    gateway: Optional[str] = Field(None, alias="Gateway")
    subnet_mask: Optional[str] = Field(None, alias="SubnetMask")


class IPv6Address(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    address: Optional[str] = Field(None, alias="Address")
    address_origin: Optional[str] = Field(None, alias="AddressOrigin")
    address_state: Optional[str] = Field(None, alias="AddressState")
    prefix_length: Optional[int] = Field(None, alias="PrefixLength")


class Vlan(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    vlan_id: Optional[int] = Field(None, alias="VLANId")
    vlan_enable: Optional[bool] = Field(None, alias="VLANEnable")


class EthernetInterface(Entity):
    """
    Represents a BMC Ethernet interface.
    Endpoint: /redfish/v1/Managers/{managerId}/EthernetInterfaces/{id}

    """
    auto_neg: Optional[bool] = Field(None, alias="AutoNeg")
    fqdn: Optional[str] = Field(None, alias="FQDN")
    full_duplex: Optional[bool] = Field(None, alias="FullDuplex")
    host_name: Optional[str] = Field(None, alias="HostName")
    ipv4_addresses: Optional[List[IPv4Address]] = Field(None, alias="IPv4Addresses")
    ipv6_addresses: Optional[List[IPv6Address]] = Field(None, alias="IPv6Addresses")
    ipv6_default_gateway: Optional[str] = Field(None, alias="IPv6DefaultGateway")
    interface_enabled: Optional[bool] = Field(None, alias="InterfaceEnabled")
    link_status: Optional[str] = Field(None, alias="LinkStatus")
    mac_address: Optional[str] = Field(None, alias="MACAddress")
    mtu_size: Optional[int] = Field(None, alias="MTUSize")
    name_servers: Optional[List[str]] = Field(None, alias="NameServers")
    permanent_mac_address: Optional[str] = Field(None, alias="PermanentMACAddress")
    speed_mbps: Optional[int] = Field(None, alias="SpeedMbps")
    vlan: Optional[Vlan] = Field(None, alias="VLAN")
    status: Optional[Status] = Field(None, alias="Status")


# ---------------------------------------------------------------------------
# HostInterface
# ---------------------------------------------------------------------------

class CredentialBootstrapping(BaseModel):
    """Credential bootstrap settings advertised by a host interface."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    enabled: Optional[bool] = Field(None, alias="Enabled")
    enable_after_reset: Optional[bool] = Field(None, alias="EnableAfterReset")
    role_id: Optional[str] = Field(None, alias="RoleId")
    expiration_window_enabled: Optional[bool] = Field(
        None, alias="ExpirationWindowEnabled"
    )
    expiration_window_minutes: Optional[int] = Field(
        None, alias="ExpirationWindowMinutes"
    )


class HostInterface(Entity):
    """
    Represents a host interface for BMC-to-host communication.
    Endpoint: /redfish/v1/Managers/{managerId}/HostInterfaces/{id}
    """
    host_interface_type: Optional[str] = Field(None, alias="HostInterfaceType")
    interface_enabled: Optional[bool] = Field(None, alias="InterfaceEnabled")
    credential_bootstrapping: Optional[CredentialBootstrapping] = Field(
        None, alias="CredentialBootstrapping"
    )
    network_protocol: Optional[Link] = Field(None, alias="NetworkProtocol")
    status: Optional[Status] = Field(None, alias="Status")


# ---------------------------------------------------------------------------
# KvmService (OEM extension, dynamically discovered via Manager OEM links)
# ---------------------------------------------------------------------------

class KvmService(Entity):
    """
    KVM service configuration for a manager (BMC).

    This is an OEM extension resource whose URI is dynamically discovered
    from the Manager's ``Oem.{vendor}.KVM`` link.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/KvmService``

    For standard console availability, use ``Manager.GraphicalConsole``.

    """
    kvm_url: Optional[str] = Field(None, alias="KvmUrl")
    maximum_number_of_sessions: Optional[int] = Field(
        None, alias="MaximumNumberOfSessions",
    )
    number_of_activated_sessions: Optional[int] = Field(
        None, alias="NumberOfActivatedSessions",
    )
    session_timeout_minutes: Optional[int] = Field(
        None, alias="SessionTimeoutMinutes",
    )
    encryption_enabled: Optional[bool] = Field(None, alias="EncryptionEnabled")
    activated_sessions_type: Optional[str] = Field(
        None, alias="ActivatedSessionsType",
    )


# ---------------------------------------------------------------------------
# NtpService (OEM extension)
# ---------------------------------------------------------------------------

class NtpService(Entity):
    """
    NTP service configuration for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.NtpService``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/NtpService``

    Prefer the DMTF-standard ``ManagerNetworkProtocol.NTP`` section.

    """
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")
    ntp_server_type: Optional[str] = Field(None, alias="NtpServerType")
    primary_ntp_server: Optional[str] = Field(None, alias="PrimaryNtpServer")
    secondary_ntp_server: Optional[str] = Field(None, alias="SecondaryNtpServer")
    third_ntp_server: Optional[str] = Field(None, alias="ThirdNtpServer")
    fourth_ntp_server: Optional[str] = Field(None, alias="FourthNtpServer")
    fifth_ntp_server: Optional[str] = Field(None, alias="FifthNtpServer")
    sixth_ntp_server: Optional[str] = Field(None, alias="SixthNtpServer")
    polling_interval: Optional[int] = Field(None, alias="PollingInterval")
    max_variety: Optional[int] = Field(None, alias="MaxVariety")


# ---------------------------------------------------------------------------
# SyslogService (OEM extension)
# ---------------------------------------------------------------------------

class SyslogServer(BaseModel):
    """Individual syslog server configuration entry.

    Vendors are inconsistent about scalar types here: AMI MegaRAC reports
    ``Enabled`` as a JSON boolean (true/false) while others send the string
    ``"true"``/``"false"``; ``Port`` may arrive as ``""`` when unconfigured and
    ``MemberId`` as either a number or a numeric string. Accept all of these
    shapes so one odd field cannot take down parsing of the whole service.
    """
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    @field_validator("member_id", "port", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    member_id: Optional[int] = Field(None, alias="MemberId")
    enabled: Optional[bool] = Field(None, alias="Enabled")
    logtype: Optional[Union[str, List[str]]] = Field(
        None, validation_alias=AliasChoices("LogType", "Logtype")
    )
    address: Optional[str] = Field(None, alias="Address")
    port: Optional[int] = Field(None, alias="Port")

    @field_validator("enabled", mode="before")
    @classmethod
    def _parse_enabled(cls, value: Any) -> Any:
        """Accept the string spellings some BMCs emit instead of a boolean."""
        coerced = _coerce_bool(value)
        return coerced if coerced is None or isinstance(coerced, bool) else None


def _coerce_bool(v):
    """Best-effort bool coercion for OEM fields that mix bool and enum strings."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "yes", "on", "1", "enabled", "enable"):
            return True
        if s in ("false", "no", "off", "0", "disabled", "disable", ""):
            return False
    return v


class SyslogService(Entity):
    """
    Syslog service configuration for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.SyslogService``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/SyslogService``

    DMTF Redfish has no generic Manager syslog-configuration resource.

    """
    @field_validator("service_enabled", mode="before")
    @classmethod
    def _coerce_service_enabled(cls, v):
        return _coerce_bool(v)

    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")
    service_syslog_tag: Optional[str] = Field(None, alias="ServiceSyslogTag")
    service_syslog_enable: Optional[str] = Field(None, alias="ServiceSyslogEnable")
    alarm_severity: Optional[str] = Field(None, alias="AlarmSeverity")
    transmission_protocol: Optional[str] = Field(None, alias="TransmissionProtocol")
    syslog_servers: Optional[List[SyslogServer]] = Field(None, alias="SyslogServers")


# ---------------------------------------------------------------------------
# SnmpService (OEM extension)
# ---------------------------------------------------------------------------

class TrapServer(BaseModel):
    """Individual SNMP trap server entry."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    id: Optional[Union[int, str]] = Field(
        None, validation_alias=AliasChoices("Id", "MemberId"),
    )
    member_id: Optional[Union[int, str]] = Field(None, alias="MemberId")
    enabled: Optional[bool] = Field(None, alias="Enabled")
    destination: Optional[str] = Field(
        None, validation_alias=AliasChoices("Destination", "TrapServerAddress"),
    )
    destination_address: Optional[str] = Field(None, alias="TrapServerAddress")
    port: Optional[int] = Field(
        None, validation_alias=AliasChoices("Port", "TrapServerPort"),
    )
    destination_port: Optional[int] = Field(None, alias="TrapServerPort")
    bob_enabled: Optional[bool] = Field(None, alias="BobEnabled")
    message_delimiter: Optional[str] = Field(None, alias="MessageDelimiter")


class SnmpTrapNotification(BaseModel):
    """SNMP trap notification configuration."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")
    trap_version: Optional[str] = Field(None, alias="TrapVersion")
    event_level_limit: Optional[str] = Field(None, alias="EventLevelLimit")
    community: Optional[str] = Field(None, alias="Community", repr=False)
    host_id: Optional[str] = Field(None, alias="HostID")
    user_name: Optional[str] = Field(None, alias="UserName")
    auth_protocol: Optional[str] = Field(None, alias="AuthProtocol")
    auth_password: Optional[str] = Field(None, alias="AuthPassword", repr=False)
    priv_protocol: Optional[str] = Field(None, alias="PrivProtocol")
    priv_password: Optional[str] = Field(None, alias="PrivPassword", repr=False)
    engine_id: Optional[str] = Field(None, alias="EngineID")
    device_type: Optional[int] = Field(None, alias="DeviceType")
    trap_server: Optional[List[TrapServer]] = Field(None, alias="TrapServer")


class SnmpService(Entity):
    """
    SNMP service configuration for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.SnmpService``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/SnmpService``

    Prefer the DMTF-standard ``ManagerNetworkProtocol.SNMP`` section.

    """
    snmp_v1_enable: Optional[bool] = Field(
        None, validation_alias=AliasChoices("SnmpV1Enable", "SnmpV1Enabled"),
    )
    snmp_v2c_enable: Optional[bool] = Field(
        None, validation_alias=AliasChoices("SnmpV2CEnable", "SnmpV2CEnabled"),
    )
    snmp_v3_enable: Optional[bool] = Field(
        None, validation_alias=AliasChoices("SnmpV3Enable", "SnmpV3Enabled"),
    )
    long_password_enabled: Optional[bool] = Field(None, alias="LongPasswordEnabled")
    rw_community_enabled: Optional[bool] = Field(None, alias="RWCommunityEnabled")
    read_only_community: Optional[str] = Field(
        None, alias="ReadOnlyCommunity", repr=False
    )
    read_write_community: Optional[str] = Field(
        None, alias="ReadWriteCommunity", repr=False
    )
    snmp_v3_auth_protocol: Optional[str] = Field(None, alias="SnmpV3AuthProtocol")
    snmp_v3_auth_password: Optional[str] = Field(
        None, alias="SnmpV3AuthPassword", repr=False
    )
    snmp_v3_priv_protocol: Optional[str] = Field(None, alias="SnmpV3PrivProtocol")
    snmp_v3_priv_password: Optional[str] = Field(
        None, alias="SnmpV3PrivPassword", repr=False
    )
    snmp_v3_auth_user_name: Optional[str] = Field(None, alias="SnmpV3AuthUserName")
    snmp_trap_notification: Optional[SnmpTrapNotification] = Field(
        None, alias="SnmpTrapNotification",
    )


# ---------------------------------------------------------------------------
# LldpService (OEM extension)
# ---------------------------------------------------------------------------

class LldpService(Entity):
    """
    LLDP service configuration for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.LldpService``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/LldpService``

    DMTF Redfish has no generic Manager LLDP service resource.

    """
    lldp_enabled: Optional[bool] = Field(None, alias="LldpEnabled")
    work_mode: Optional[str] = Field(None, alias="WorkMode")


# ---------------------------------------------------------------------------
# DnsService (OEM extension — not all BMC vendors support this)
# ---------------------------------------------------------------------------

class DnsService(Entity):
    """
    DNS service configuration for a manager (BMC).

    OEM extension resource. Not all BMC vendors support this endpoint.
    Typical endpoint: ``/redfish/v1/Managers/{managerId}/DnsService``

    Prefer ``EthernetInterface.NameServers`` and
    ``ManagerNetworkProtocol.HostName`` for standard network data.

    """
    service_enabled: Optional[bool] = Field(None, alias="ServiceEnabled")
    host_name: Optional[str] = Field(None, alias="HostName")
    domain_name: Optional[str] = Field(None, alias="DomainName")
    dns_servers: Optional[List[str]] = Field(None, alias="DnsServers")


# ---------------------------------------------------------------------------
# VncService (OEM extension)
# ---------------------------------------------------------------------------

class VncService(Entity):
    """
    VNC/RFB service configuration for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.RfbService``.  Typical endpoints:
    ``/redfish/v1/Managers/{managerId}/VncService`` (generic) and
    ``/redfish/v1/Managers/{managerId}/Oem/Ami/VncService`` (AMI MegaRAC).

    Note: The OEM key is ``RfbService`` but the resource URI is ``VncService``
    on most vendors; AMI publishes both the key and the URI as ``VncService``.

    Prefer the DMTF-standard ``ManagerNetworkProtocol.RFB`` section.

    """
    rfb_non_secure: Optional[bool] = Field(None, alias="RfbNonSecure")
    rfb_over_ssh: Optional[bool] = Field(None, alias="RfbOverSsh")
    rfb_over_stunnel: Optional[bool] = Field(None, alias="RfbOverStunnel")
    protocol_enabled: Optional[bool] = Field(None, alias="ProtocolEnabled")
    max_allow_session: Optional[int] = Field(None, alias="MaxAllowSession")
    non_secure_access_port: Optional[int] = Field(None, alias="NonSecureAccessPort")
    secure_access_port: Optional[int] = Field(None, alias="SecureAccessPort")
    timeout: Optional[int] = Field(None, alias="Timeout")
    session_mode: Optional[str] = Field(None, alias="SessionMode")

    # ---- xFusion / Huawei style VncService fields ---------------------
    # These are what /redfish/v1/Managers/{id}/VncService actually returns;
    # the DMTF RFB names above only appear on vendor implementations that
    # follow the standard RFB schema.
    ssl_encryption_enabled: Optional[bool] = Field(
        None, alias="SSLEncryptionEnabled")
    password_validity_days: Optional[int] = Field(
        None, alias="PasswordValidityDays")
    keyboard_layout: Optional[str] = Field(None, alias="KeyboardLayout")
    maximum_number_of_sessions: Optional[int] = Field(
        None, alias="MaximumNumberOfSessions")
    number_of_activated_sessions: Optional[int] = Field(
        None, alias="NumberOfActivatedSessions")
    session_timeout_minutes: Optional[int] = Field(
        None, alias="SessionTimeoutMinutes")
    session_mode: Optional[str] = Field(None, alias="SessionMode")
    current_active_session: Optional[int] = Field(None, alias="CurrentActiveSession")


# ---------------------------------------------------------------------------
# SecurityService + HttpsCert (OEM extension)
# ---------------------------------------------------------------------------

class SecurityServiceLinks(BaseModel):
    """Links within SecurityService resource."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    https_cert: Optional[Link] = Field(None, alias="HttpsCert")
    firewall_rules: Optional[Link] = Field(None, alias="FirewallRules")


class SecurityService(Entity):
    """
    Security service for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.SecurityService``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/SecurityService``

    Prefer ``ManagerNetworkProtocol.HTTPS.Certificates`` for standard HTTPS
    certificate discovery.

    """
    links: Optional[SecurityServiceLinks] = Field(None, alias="Links")
    firewall_rules: Optional[Link] = Field(None, alias="FirewallRules")


class ServerCert(BaseModel):
    """X.509 server certificate details."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    subject: Optional[str] = Field(None, alias="Subject")
    issuer: Optional[str] = Field(None, alias="Issuer")
    valid_not_before: Optional[str] = Field(None, alias="ValidNotBefore")
    valid_not_after: Optional[str] = Field(None, alias="ValidNotAfter")
    serial_number: Optional[str] = Field(None, alias="SerialNumber")
    signature_algorithm: Optional[str] = Field(None, alias="SignatureAlgorithm")
    key_usage: Optional[str] = Field(None, alias="KeyUsage")
    public_key_length_bits: Optional[int] = Field(None, alias="PublicKeyLengthBits")


class X509CertificateInformation(BaseModel):
    """X.509 certificate information wrapper."""
    model_config = ConfigDict(populate_by_name=True, extra="allow")
    server_cert: Optional[ServerCert] = Field(None, alias="ServerCert")


class HttpsCert(Entity):
    """
    HTTPS certificate information for a manager (BMC).

    Discovered via ``SecurityService.Links.HttpsCert``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/SecurityService/HttpsCert``

    This is an OEM fallback; use ``ManagerNetworkProtocol.HTTPS.Certificates``
    when it is exposed.

    """
    x509_certificate_information: Optional[X509CertificateInformation] = Field(
        None, alias="X509CertificateInformation",
    )


# ---------------------------------------------------------------------------
# FirewallRules (OEM extension — Collection resource)
# ---------------------------------------------------------------------------

class FirewallRules(Entity):
    """
    Firewall rules collection for a manager (BMC).

    OEM extension resource dynamically discovered from
    ``Oem.{vendor}.FirewallRules``.  Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/FirewallRules``

    This is a Collection resource; members can be accessed individually
    via their ``@odata.id``.

    DMTF Redfish has no generic Manager firewall-rules resource.

    """
    members_count: Optional[int] = Field(None, alias="Members@odata.count")
    members: Optional[List[Link]] = Field(None, alias="Members")


# ---------------------------------------------------------------------------
# VirtualMedia (standard Redfish resource)
# ---------------------------------------------------------------------------


class VirtualMediaHTTPHeaders(RootModel[Dict[str, str]]):
    """HTTP headers sent by the BMC when retrieving a remote media image."""

    @field_validator("root")
    @classmethod
    def valid_header_names(cls, value: Dict[str, str]) -> Dict[str, str]:
        for name in value:
            if not name or ":" in name or any(character.isspace() for character in name):
                raise ValueError(f"Invalid HTTP header name: {name!r}")
        return value


class VirtualMediaInsertMediaAction(ActionDescriptor):
    transfer_method_allowable_values: Optional[List[str]] = Field(
        None, alias="TransferMethod@Redfish.AllowableValues"
    )
    transfer_protocol_type_allowable_values: Optional[List[str]] = Field(
        None, alias="TransferProtocolType@Redfish.AllowableValues"
    )
    inserted_allowable_values: Optional[List[bool]] = Field(
        None, alias="Inserted@Redfish.AllowableValues"
    )
    write_protected_allowable_values: Optional[List[bool]] = Field(
        None, alias="WriteProtected@Redfish.AllowableValues"
    )


class VirtualMediaActions(ActionMap):
    insert_media: Optional[VirtualMediaInsertMediaAction] = Field(
        None, alias="#VirtualMedia.InsertMedia"
    )
    eject_media: Optional[ActionDescriptor] = Field(
        None, alias="#VirtualMedia.EjectMedia"
    )
    oem: Optional[Dict[str, Any]] = Field(None, alias="Oem")

    @field_validator("insert_media", "eject_media", mode="before")
    @classmethod
    def valid_descriptor(cls, value: Any) -> Any:
        return value if isinstance(value, (dict, ActionDescriptor)) else None


class VirtualMediaInsertMediaRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    image: str = Field(alias="Image")
    inserted: Optional[bool] = Field(None, alias="Inserted")
    write_protected: Optional[bool] = Field(None, alias="WriteProtected")
    username: Optional[str] = Field(None, alias="UserName", repr=False)
    password: Optional[str] = Field(None, alias="Password", repr=False)
    transfer_method: Optional[str] = Field(None, alias="TransferMethod")
    transfer_protocol_type: Optional[str] = Field(
        None, alias="TransferProtocolType"
    )
    http_headers: Optional[VirtualMediaHTTPHeaders] = Field(
        None, alias="HTTPHeaders", repr=False
    )


class VirtualMediaEjectMediaRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")


class VirtualMedia(Entity):
    """
    Virtual media resource for a manager (BMC).

    Standard Redfish resource. Typical endpoint:
    ``/redfish/v1/Managers/{managerId}/VirtualMedia/{mediaId}``

    """
    media_types: Optional[List[str]] = Field(None, alias="MediaTypes")
    image: Optional[str] = Field(None, alias="Image")
    image_name: Optional[str] = Field(None, alias="ImageName")
    connected_via: Optional[str] = Field(None, alias="ConnectedVia")
    inserted: Optional[bool] = Field(None, alias="Inserted")
    write_protected: Optional[bool] = Field(None, alias="WriteProtected")
    username: Optional[str] = Field(None, alias="UserName", repr=False)
    password: Optional[str] = Field(None, alias="Password", repr=False)
    transfer_method: Optional[str] = Field(None, alias="TransferMethod")
    transfer_protocol_type: Optional[str] = Field(None, alias="TransferProtocolType")
    verify_certificate: Optional[bool] = Field(None, alias="VerifyCertificate")
    http_headers: Optional[VirtualMediaHTTPHeaders] = Field(
        None, alias="HTTPHeaders", repr=False
    )
    eject_policy: Optional[str] = Field(None, alias="EjectPolicy")
    eject_timeout: Optional[str] = Field(None, alias="EjectTimeout")
    certificates: Optional[Link] = Field(None, alias="Certificates")
    client_certificates: Optional[Link] = Field(None, alias="ClientCertificates")
    status: Optional[Status] = Field(None, alias="Status")
    oem: Optional[Dict[str, Any]] = Field(None, alias="Oem")
    actions: Optional[VirtualMediaActions] = Field(None, alias="Actions")


# ---------------------------------------------------------------------------
# SOLSourceControlInfo (OEM extension — not all BMC vendors support this)
# ---------------------------------------------------------------------------

class SolSourceControlInfo(Entity):
    """
    SOL (Serial Over LAN) source control information for a manager (BMC).

    OEM extension resource. Not all BMC vendors support this endpoint.
    Typical endpoint: ``/redfish/v1/Managers/{managerId}/SOLSourceControlInfo``

    """
    pass
