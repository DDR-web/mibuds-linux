"""Native Windows Bluetooth Classic discovery, direct pairing, Re-pair, and audio connect.

Uses ``bthprops.cpl`` (zero subprocesses, zero third-party packages) for:
- Paired, connected, and active BR/EDR inquiry discovery (``BluetoothFindFirstDevice``)
- Single-device live state lookup (``BluetoothGetDeviceInfo``)
- Direct Just-Works SSP pairing (``BluetoothRegisterForAuthenticationEx`` + ``BluetoothAuthenticateDeviceEx``)
- Service activation (``BluetoothSetServiceState`` for A2DP/HFP/AVRCP/SPP)
- 1-click pairing removal for Re-pair (``BluetoothRemoveDevice``)

Plus pure-ctypes Windows COM ``IKsControl`` (``KSPROPSETID_BTAUDIO``) for
zero-admin OS-level Bluetooth audio reconnection, and a filtered PowerShell PnP
fallback for custom Bluetooth drivers.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import re
import subprocess
import sys
import time
from typing import Any, Callable, Optional
from uuid import UUID


@dataclass(frozen=True)
class WindowsBluetoothPeer:
    """Represents a paired, connected, or nearby Windows Bluetooth Classic peer."""

    name: str
    address: str
    connected: bool
    authenticated: bool = True
    remembered: bool = True

    @property
    def paired(self) -> bool:
        return bool(self.authenticated or self.remembered or self.connected)


# ─────────────────────────────────────────────────────────────────────────────
# Win32 Bluetooth API (bthprops.cpl) Structures & Constants
# ─────────────────────────────────────────────────────────────────────────────
class _SystemTime(ctypes.Structure):
    _fields_ = [
        ("year", ctypes.c_uint16),
        ("month", ctypes.c_uint16),
        ("day_of_week", ctypes.c_uint16),
        ("day", ctypes.c_uint16),
        ("hour", ctypes.c_uint16),
        ("minute", ctypes.c_uint16),
        ("second", ctypes.c_uint16),
        ("milliseconds", ctypes.c_uint16),
    ]


class _DeviceInfo(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("Address", ctypes.c_uint64),
        ("ulClassofDevice", wintypes.ULONG),
        ("fConnected", wintypes.BOOL),
        ("fRemembered", wintypes.BOOL),
        ("fAuthenticated", wintypes.BOOL),
        ("stLastSeen", _SystemTime),
        ("stLastUsed", _SystemTime),
        ("szName", wintypes.WCHAR * 248),
    ]


class _SearchParams(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("fReturnAuthenticated", wintypes.BOOL),
        ("fReturnRemembered", wintypes.BOOL),
        ("fReturnUnknown", wintypes.BOOL),
        ("fReturnConnected", wintypes.BOOL),
        ("fIssueInquiry", wintypes.BOOL),
        ("cTimeoutMultiplier", ctypes.c_ubyte),
        ("hRadio", wintypes.HANDLE),
    ]


class _FindRadioParams(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD)]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_uuid(cls, value: str) -> "_GUID":
        u = UUID(value.strip("{}"))
        return cls(
            u.time_low,
            u.time_mid,
            u.time_hi_version,
            (ctypes.c_ubyte * 8)(*u.bytes[8:]),
        )


class _AuthCallbackParams(ctypes.Structure):
    _fields_ = [
        ("deviceInfo", _DeviceInfo),
        ("authenticationMethod", ctypes.c_int32),
        ("ioCapability", ctypes.c_int32),
        ("authenticationRequirements", ctypes.c_int32),
        ("Numeric_Value", wintypes.ULONG),
    ]


class _PinInfo(ctypes.Structure):
    _fields_ = [
        ("pin", ctypes.c_ubyte * 16),
        ("pinLength", ctypes.c_ubyte),
    ]


class _OobDataInfo(ctypes.Structure):
    _fields_ = [
        ("C", ctypes.c_ubyte * 16),
        ("R", ctypes.c_ubyte * 16),
    ]


class _NumericCompInfo(ctypes.Structure):
    _fields_ = [("NumericValue", wintypes.ULONG)]


class _PasskeyInfo(ctypes.Structure):
    _fields_ = [("passkey", wintypes.ULONG)]


class _AuthResponseUnion(ctypes.Union):
    _fields_ = [
        ("pinInfo", _PinInfo),
        ("oobInfo", _OobDataInfo),
        ("numericCompInfo", _NumericCompInfo),
        ("passkeyInfo", _PasskeyInfo),
    ]


class _AuthenticateResponse(ctypes.Structure):
    _fields_ = [
        ("bthAddressRemote", ctypes.c_uint64),
        ("authMethod", ctypes.c_int32),
        ("info", _AuthResponseUnion),
        ("negativeResponse", ctypes.c_ubyte),
    ]


BLUETOOTH_AUTHENTICATION_METHOD_LEGACY = 1
BLUETOOTH_AUTHENTICATION_METHOD_OOB = 2
BLUETOOTH_AUTHENTICATION_METHOD_NUMERIC_COMPARISON = 3
BLUETOOTH_AUTHENTICATION_METHOD_PASSKEY_NOTIFICATION = 4
BLUETOOTH_AUTHENTICATION_METHOD_PASSKEY = 5

MITM_PROTECTION_NOT_REQUIRED = 0x00
BLUETOOTH_SERVICE_DISABLE = 0x00
BLUETOOTH_SERVICE_ENABLE = 0x01

ERROR_SUCCESS = 0
ERROR_NO_MORE_ITEMS = 259
ERROR_NOT_FOUND = 1168

# Standard Classic Bluetooth audio & serial service class UUIDs enabled after pairing
AUDIO_SERVICE_UUIDS = (
    "0000110b-0000-1000-8000-00805f9b34fb",  # Audio Sink (A2DP)
    "0000111e-0000-1000-8000-00805f9b34fb",  # Hands-Free (HFP)
    "0000110e-0000-1000-8000-00805f9b34fb",  # AVRCP Remote Control
    "00001101-0000-1000-8000-00805f9b34fb",  # Serial Port Profile (SPP)
)

_PNP_ENUM_SCRIPT = r"""
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
$bt = Get-PnpDevice -Class Bluetooth | Where-Object { $_.InstanceId -like 'BTHENUM\DEV_*' -and $_.FriendlyName }
$results = foreach ($d in $bt) {
    $addr = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Bluetooth_DeviceAddress' -ErrorAction SilentlyContinue).Data
    if (-not $addr) { continue }
    if ($addr -is [byte[]]) {
        $addrStr = ($addr | ForEach-Object { $_.ToString('X2') }) -join ':'
    } else {
        $addrStr = [string]$addr
    }
    $isConn = (Get-PnpDeviceProperty -InstanceId $d.InstanceId -KeyName 'DEVPKEY_Device_IsConnected' -ErrorAction SilentlyContinue).Data
    [pscustomobject]@{
        Name = [string]$d.FriendlyName
        Address = $addrStr
        Connected = ($isConn -eq $true)
    }
}
if ($results) { $results | ConvertTo-Json -Compress }
"""

_MAC_CLEAN_RE = re.compile(r"^[0-9A-F]{12}$")


def format_mac(addr: str | int) -> str:
    """Normalize an integer or string Bluetooth address to AA:BB:CC:DD:EE:FF."""
    if isinstance(addr, int):
        compact = f"{addr & 0xFFFFFFFFFFFF:012X}"
        if compact == "000000000000":
            return ""
        return ":".join(compact[i:i + 2] for i in range(0, 12, 2))
    cleaned = re.sub(r"[^0-9A-Fa-f]", "", str(addr or "")).upper()
    if not _MAC_CLEAN_RE.match(cleaned) or cleaned == "000000000000":
        return ""
    return ":".join(cleaned[i:i + 2] for i in range(0, 12, 2))


def mac_to_uint64(addr: str | int) -> int:
    """Convert a Bluetooth MAC string or int into a 48-bit Windows BLUETOOTH_ADDRESS integer."""
    formatted = format_mac(addr)
    if not formatted:
        raise ValueError(f"Invalid Bluetooth MAC address: {addr!r}")
    return int(formatted.replace(":", ""), 16)


def _load_bthprops() -> Any:
    """Load Windows bthprops.cpl lazily so non-Windows hosts can still import this module."""
    if not hasattr(ctypes, "WinDLL"):
        raise OSError("Windows Bluetooth API (bthprops.cpl) is only available on Windows")
    api = ctypes.WinDLL("bthprops.cpl", use_last_error=True)

    api.BluetoothFindFirstDevice.argtypes = [
        ctypes.POINTER(_SearchParams),
        ctypes.POINTER(_DeviceInfo),
    ]
    api.BluetoothFindFirstDevice.restype = wintypes.HANDLE
    api.BluetoothFindNextDevice.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DeviceInfo)]
    api.BluetoothFindNextDevice.restype = wintypes.BOOL
    api.BluetoothFindDeviceClose.argtypes = [wintypes.HANDLE]
    api.BluetoothFindDeviceClose.restype = wintypes.BOOL

    api.BluetoothFindFirstRadio.argtypes = [
        ctypes.POINTER(_FindRadioParams),
        ctypes.POINTER(wintypes.HANDLE),
    ]
    api.BluetoothFindFirstRadio.restype = wintypes.HANDLE
    api.BluetoothFindRadioClose.argtypes = [wintypes.HANDLE]
    api.BluetoothFindRadioClose.restype = wintypes.BOOL

    api.BluetoothGetDeviceInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_DeviceInfo)]
    api.BluetoothGetDeviceInfo.restype = wintypes.DWORD

    api.BluetoothRemoveDevice.argtypes = [ctypes.POINTER(ctypes.c_uint64)]
    api.BluetoothRemoveDevice.restype = wintypes.DWORD

    api.BluetoothSetServiceState.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_DeviceInfo),
        ctypes.POINTER(_GUID),
        wintypes.DWORD,
    ]
    api.BluetoothSetServiceState.restype = wintypes.DWORD

    api.BluetoothAuthenticateDeviceEx.argtypes = [
        wintypes.HWND,
        wintypes.HANDLE,
        ctypes.POINTER(_DeviceInfo),
        ctypes.c_void_p,
        ctypes.c_int32,
    ]
    api.BluetoothAuthenticateDeviceEx.restype = wintypes.DWORD

    api.BluetoothRegisterForAuthenticationEx.argtypes = [
        ctypes.POINTER(_DeviceInfo),
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    api.BluetoothRegisterForAuthenticationEx.restype = wintypes.DWORD

    api.BluetoothSendAuthenticationResponseEx.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_AuthenticateResponse),
    ]
    api.BluetoothSendAuthenticationResponseEx.restype = wintypes.DWORD

    api.BluetoothUnregisterAuthentication.argtypes = [wintypes.HANDLE]
    api.BluetoothUnregisterAuthentication.restype = wintypes.BOOL

    return api


def _get_last_win_error() -> int:
    getter = getattr(ctypes, "get_last_error", None)
    return int(getter()) if getter is not None else 0


def _set_last_win_error(code: int) -> None:
    setter = getattr(ctypes, "set_last_error", None)
    if setter is not None:
        setter(code)


def _raise_win_error(code: int, fallback: str) -> None:
    win_error = getattr(ctypes, "WinError", None)
    if code and win_error is not None:
        raise win_error(code)
    raise OSError(f"{fallback} (Win32 error {code})" if code else fallback)


def _open_first_radio(api: Any) -> Optional[wintypes.HANDLE]:
    params = _FindRadioParams(dwSize=ctypes.sizeof(_FindRadioParams))
    h_radio = wintypes.HANDLE()
    h_find = api.BluetoothFindFirstRadio(ctypes.byref(params), ctypes.byref(h_radio))
    if not h_find:
        return None
    try:
        return h_radio if h_radio.value else None
    finally:
        api.BluetoothFindRadioClose(h_find)


def _close_win_handle(handle: Optional[wintypes.HANDLE]) -> None:
    if handle and getattr(handle, "value", handle):
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            kernel32.CloseHandle(handle)
        except Exception:
            pass


def get_bluetooth_devices(
    *,
    connected_only: bool = False,
    include_unknown: bool = False,
    issue_inquiry: bool = False,
    timeout_multiplier: int = 4,
) -> tuple[WindowsBluetoothPeer, ...]:
    """Enumerate Bluetooth Classic peers through Windows ``bthprops.cpl``."""
    api = _load_bthprops()
    first = api.BluetoothFindFirstDevice
    next_device = api.BluetoothFindNextDevice
    close = api.BluetoothFindDeviceClose

    params = _SearchParams()
    params.dwSize = ctypes.sizeof(params)
    params.fReturnConnected = True
    if not connected_only:
        params.fReturnAuthenticated = True
        params.fReturnRemembered = True
    params.fReturnUnknown = bool(include_unknown or issue_inquiry) and not connected_only
    params.fIssueInquiry = bool(issue_inquiry) and not connected_only
    params.cTimeoutMultiplier = max(1, min(10, int(timeout_multiplier))) if params.fIssueInquiry else 0

    info = _DeviceInfo()
    info.dwSize = ctypes.sizeof(info)
    _set_last_win_error(0)
    handle = first(ctypes.byref(params), ctypes.byref(info))
    if not handle:
        error = _get_last_win_error()
        if error == ERROR_NO_MORE_ITEMS:
            return ()
        _raise_win_error(error, "BluetoothFindFirstDevice returned no enumeration handle")

    by_mac: dict[str, WindowsBluetoothPeer] = {}
    try:
        while True:
            address = format_mac(int(info.Address)) if info.Address else ""
            # Win32 BOOL values can be any non-zero bitmask, not strictly 1.
            is_connected = bool(info.fConnected)
            is_auth = bool(info.fAuthenticated)
            is_rem = bool(info.fRemembered)
            name = str(info.szName or "").strip()

            if address and (not connected_only or is_connected):
                prev = by_mac.get(address)
                if prev is None:
                    by_mac[address] = WindowsBluetoothPeer(
                        name=name or address,
                        address=address,
                        connected=is_connected,
                        authenticated=is_auth,
                        remembered=is_rem,
                    )
                else:
                    by_mac[address] = WindowsBluetoothPeer(
                        name=prev.name if prev.name != address else (name or address),
                        address=address,
                        connected=prev.connected or is_connected,
                        authenticated=prev.authenticated or is_auth,
                        remembered=prev.remembered or is_rem,
                    )

            info = _DeviceInfo()
            info.dwSize = ctypes.sizeof(info)
            _set_last_win_error(0)
            if not next_device(handle, ctypes.byref(info)):
                error = _get_last_win_error()
                if error == ERROR_NO_MORE_ITEMS:
                    break
                _raise_win_error(error, "BluetoothFindNextDevice failed")
    finally:
        close(handle)

    return tuple(by_mac.values())


def discover_nearby_devices(
    *,
    discovery_seconds: int = 6,
    stop_predicate: Optional[Callable[[WindowsBluetoothPeer], bool]] = None,
) -> tuple[WindowsBluetoothPeer, ...]:
    """Run fast BR/EDR Bluetooth inquiry in short bursts with early-stop once a match appears."""
    clamped = max(3, min(12, int(discovery_seconds)))
    by_mac: dict[str, WindowsBluetoothPeer] = {}

    def _merge(peers: tuple[WindowsBluetoothPeer, ...]) -> bool:
        matched = False
        for peer in peers:
            prev = by_mac.get(peer.address)
            if prev is None:
                merged = peer
            else:
                merged = WindowsBluetoothPeer(
                    name=prev.name if prev.name != prev.address else peer.name,
                    address=peer.address,
                    connected=prev.connected or peer.connected,
                    authenticated=prev.authenticated or peer.authenticated,
                    remembered=prev.remembered or peer.remembered,
                )
            by_mac[peer.address] = merged
            if stop_predicate is not None and stop_predicate(merged):
                matched = True
        return matched

    # Fast zero-wait pass for cached nearby/paired devices first
    if _merge(get_bluetooth_devices(connected_only=False, include_unknown=True, issue_inquiry=False)):
        return tuple(by_mac.values())

    # Active Classic BR/EDR inquiry in short ~2.5s bursts (cTimeoutMultiplier=2 => 2.56s)
    deadline = time.monotonic() + clamped
    burst_mult = 2 if stop_predicate is not None else max(2, min(6, int(round(clamped / 1.28))))
    while True:
        if _merge(
            get_bluetooth_devices(
                connected_only=False,
                include_unknown=True,
                issue_inquiry=True,
                timeout_multiplier=burst_mult,
            )
        ):
            break
        if stop_predicate is None or time.monotonic() >= deadline:
            break

    return tuple(by_mac.values())


def get_device_info(address: str) -> Optional[WindowsBluetoothPeer]:
    """Read live Paired/Authenticated/Remembered/Connected state for one MAC via BluetoothGetDeviceInfo."""
    addr_int = mac_to_uint64(address)
    api = _load_bthprops()
    h_radio = _open_first_radio(api)
    try:
        info = _DeviceInfo()
        info.dwSize = ctypes.sizeof(info)
        info.Address = addr_int
        rc = int(api.BluetoothGetDeviceInfo(h_radio, ctypes.byref(info)))
        if rc != ERROR_SUCCESS:
            return None
        formatted = format_mac(addr_int)
        name = str(info.szName or "").strip() or formatted
        return WindowsBluetoothPeer(
            name=name,
            address=formatted,
            connected=bool(info.fConnected),
            authenticated=bool(info.fAuthenticated),
            remembered=bool(info.fRemembered),
        )
    finally:
        _close_win_handle(h_radio)


def remove_bluetooth_device(address: str) -> bool:
    """Remove a paired Bluetooth Classic device from Windows (clears stale link keys for Re-pair)."""
    addr_int = mac_to_uint64(address)
    api = _load_bthprops()
    bth_addr = ctypes.c_uint64(addr_int)
    rc = int(api.BluetoothRemoveDevice(ctypes.byref(bth_addr)))
    if rc in (ERROR_SUCCESS, ERROR_NOT_FOUND):
        return True
    _raise_win_error(rc, f"BluetoothRemoveDevice failed for {format_mac(addr_int)}")
    return False


def enable_bluetooth_audio_services(address: str) -> bool:
    """Enable A2DP, HFP, AVRCP, and SPP services on a paired Windows Bluetooth device."""
    addr_int = mac_to_uint64(address)
    api = _load_bthprops()
    h_radio = _open_first_radio(api)
    if not h_radio:
        return False
    try:
        info = _DeviceInfo()
        info.dwSize = ctypes.sizeof(info)
        info.Address = addr_int
        api.BluetoothGetDeviceInfo(h_radio, ctypes.byref(info))
        enabled_any = False
        for svc_uuid in AUDIO_SERVICE_UUIDS:
            guid = _GUID.from_uuid(svc_uuid)
            rc = int(
                api.BluetoothSetServiceState(
                    h_radio,
                    ctypes.byref(info),
                    ctypes.byref(guid),
                    BLUETOOTH_SERVICE_ENABLE,
                )
            )
            if rc == ERROR_SUCCESS:
                enabled_any = True
        return enabled_any
    finally:
        _close_win_handle(h_radio)


def pair_bluetooth_device(address: str, *, enable_services: bool = True) -> None:
    """Directly pair a Classic Bluetooth device using native Windows Just-Works SSP authentication."""
    addr_int = mac_to_uint64(address)
    formatted = format_mac(addr_int)
    api = _load_bthprops()
    h_radio = _open_first_radio(api)
    if not h_radio:
        raise OSError("No active Windows Bluetooth adapter found. Ensure Bluetooth is turned on in Windows Settings.")

    info = _DeviceInfo()
    info.dwSize = ctypes.sizeof(info)
    info.Address = addr_int
    api.BluetoothGetDeviceInfo(h_radio, ctypes.byref(info))

    auth_cb_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        ctypes.c_void_p,
        ctypes.POINTER(_AuthCallbackParams),
    )

    def _on_auth_request(_pv_param: Any, p_params: Any) -> int:
        try:
            params = p_params.contents
            resp = _AuthenticateResponse()
            resp.bthAddressRemote = params.deviceInfo.Address
            resp.authMethod = params.authenticationMethod
            resp.negativeResponse = 0
            if params.authenticationMethod == BLUETOOTH_AUTHENTICATION_METHOD_NUMERIC_COMPARISON:
                resp.info.numericCompInfo.NumericValue = params.Numeric_Value
            elif params.authenticationMethod == BLUETOOTH_AUTHENTICATION_METHOD_PASSKEY:
                resp.info.passkeyInfo.passkey = params.Numeric_Value
            elif params.authenticationMethod == BLUETOOTH_AUTHENTICATION_METHOD_LEGACY:
                pin = b"0000"
                for idx, b in enumerate(pin):
                    resp.info.pinInfo.pin[idx] = b
                resp.info.pinInfo.pinLength = len(pin)
            api.BluetoothSendAuthenticationResponseEx(h_radio, ctypes.byref(resp))
            return 1
        except Exception:
            return 0

    cb_ref = auth_cb_type(_on_auth_request)
    h_reg = wintypes.HANDLE()
    try:
        reg_rc = int(
            api.BluetoothRegisterForAuthenticationEx(
                ctypes.byref(info),
                ctypes.byref(h_reg),
                ctypes.cast(cb_ref, ctypes.c_void_p),
                None,
            )
        )
        if reg_rc != ERROR_SUCCESS:
            _raise_win_error(reg_rc, f"BluetoothRegisterForAuthenticationEx failed for {formatted}")

        auth_rc = int(
            api.BluetoothAuthenticateDeviceEx(
                None,
                h_radio,
                ctypes.byref(info),
                None,
                MITM_PROTECTION_NOT_REQUIRED,
            )
        )
        if auth_rc != ERROR_SUCCESS:
            _raise_win_error(auth_rc, f"Windows Bluetooth pairing failed for {formatted}")

        if enable_services:
            for svc_uuid in AUDIO_SERVICE_UUIDS:
                guid = _GUID.from_uuid(svc_uuid)
                api.BluetoothSetServiceState(
                    h_radio,
                    ctypes.byref(info),
                    ctypes.byref(guid),
                    BLUETOOTH_SERVICE_ENABLE,
                )
    finally:
        if h_reg.value:
            try:
                api.BluetoothUnregisterAuthentication(h_reg)
            except Exception:
                pass
        _close_win_handle(h_radio)


def get_connected_devices() -> tuple[tuple[str, str], ...]:
    """Return ``(name, MAC)`` for connected Classic peers (backwards-compatible helper)."""
    peers = get_bluetooth_devices(connected_only=True)
    return tuple((peer.name, peer.address) for peer in peers if peer.connected)


# ─────────────────────────────────────────────────────────────────────────────
# Windows COM Bluetooth Audio Reconnect (IKsControl KSPROPERTY_ONESHOT_RECONNECT)
# ─────────────────────────────────────────────────────────────────────────────
def connect_bluetooth_audio(address: str, name: str = "") -> bool:
    """Trigger OS-level Windows Bluetooth audio connection for a paired device (no admin needed)."""
    if sys.platform != "win32":
        return False

    mac_hex = re.sub(r"[^0-9A-Fa-f]", "", str(address or "")).upper()
    name_cf = (name or "").strip().casefold()
    if not mac_hex and not name_cf:
        return False

    class _PROPERTYKEY(ctypes.Structure):
        _fields_ = [("fmtid", _GUID), ("pid", wintypes.DWORD)]

    class _PROPVARIANT(ctypes.Structure):
        _fields_ = [
            ("vt", wintypes.WORD),
            ("reserved1", wintypes.WORD),
            ("reserved2", wintypes.WORD),
            ("reserved3", wintypes.WORD),
            ("val", ctypes.c_void_p),
            ("extra", ctypes.c_void_p),
        ]

    class _KSPROPERTY(ctypes.Structure):
        _fields_ = [
            ("Set", _GUID),
            ("Id", wintypes.ULONG),
            ("Flags", wintypes.ULONG),
        ]

    coinit_mta = 0x0
    clsctx_all = 0x17
    stgm_read = 0x0
    state_mask = 0x1 | 0x8  # ACTIVE | UNPLUGGED
    vt_lpwstr = 31
    rpc_e_changed_mode = -2147417850

    clsid_mmdev = _GUID.from_uuid("BCDE0395-E52F-467C-8E3D-C4579291692E")
    iid_mmdev = _GUID.from_uuid("A95664D2-9614-4F35-A746-DE8DB63617E6")
    iid_topo = _GUID.from_uuid("2A07407E-6497-4A18-9787-32F79BD0D98F")
    iid_ipart = _GUID.from_uuid("AE2DE0E4-5BCA-4F2D-AA46-5D13F8FDB3A9")
    iid_ks = _GUID.from_uuid("28F54685-06FD-11D2-B27A-00A0C9223196")
    kspropset_btaudio = _GUID.from_uuid("7FA06C40-B8F6-4C7E-8556-E8C33A12E54D")
    pkey_friendly = _PROPERTYKEY(_GUID.from_uuid("A45C254E-DF1C-4EFD-8020-67D146A850E0"), 14)
    pkey_instance = _PROPERTYKEY(_GUID.from_uuid("78C34FC8-104A-4ACA-9EA4-524D52996E57"), 256)

    ole32 = ctypes.OleDLL("ole32")
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    ole32.CoTaskMemFree.restype = None
    ole32.PropVariantClear.argtypes = [ctypes.POINTER(_PROPVARIANT)]
    ole32.PropVariantClear.restype = ctypes.c_long

    def _vfn(obj_ptr: ctypes.c_void_p, index: int, restype: Any, *argtypes: Any) -> Any:
        vtable = ctypes.cast(obj_ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtable[index])

    def _rel(ptr: Optional[ctypes.c_void_p]) -> None:
        if ptr and ptr.value:
            try:
                _vfn(ptr, 2, wintypes.ULONG)(ptr)
            except Exception:
                pass

    def _read_prop(store: ctypes.c_void_p, key: _PROPERTYKEY) -> str:
        pv = _PROPVARIANT()
        try:
            get_val = _vfn(store, 5, ctypes.c_long, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))
            if get_val(store, ctypes.byref(key), ctypes.byref(pv)) < 0:
                return ""
            if pv.vt == vt_lpwstr and pv.val:
                return ctypes.wstring_at(pv.val)
            return ""
        finally:
            ole32.PropVariantClear(ctypes.byref(pv))

    def _matches(dev_ptr: ctypes.c_void_p) -> bool:
        store = ctypes.c_void_p()
        try:
            open_props = _vfn(dev_ptr, 4, ctypes.c_long, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
            if open_props(dev_ptr, stgm_read, ctypes.byref(store)) < 0 or not store.value:
                return False
            inst = _read_prop(store, pkey_instance).upper()
            friendly = _read_prop(store, pkey_friendly)
            if mac_hex and mac_hex in re.sub(r"[^0-9A-F]", "", inst):
                return True
            if name_cf and name_cf in friendly.casefold():
                return True
            return False
        finally:
            _rel(store)

    def _oneshot_reconnect(enum_ptr: ctypes.c_void_p, ep_ptr: ctypes.c_void_p) -> bool:
        topo = ctypes.c_void_p()
        conn = ctypes.c_void_p()
        peer_conn = ctypes.c_void_p()
        part = ctypes.c_void_p()
        peer_topo = ctypes.c_void_p()
        filter_dev = ctypes.c_void_p()
        ks = ctypes.c_void_p()
        dev_id = ctypes.c_void_p()
        try:
            act = _vfn(ep_ptr, 3, ctypes.c_long, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
            if act(ep_ptr, ctypes.byref(iid_topo), clsctx_all, None, ctypes.byref(topo)) < 0 or not topo.value:
                return False
            if _vfn(topo, 4, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(topo, 0, ctypes.byref(conn)) < 0 or not conn.value:
                return False
            if _vfn(conn, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(conn, ctypes.byref(peer_conn)) < 0 or not peer_conn.value:
                return False
            if _vfn(peer_conn, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(peer_conn, ctypes.byref(iid_ipart), ctypes.byref(part)) < 0 or not part.value:
                return False
            if _vfn(part, 12, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(part, ctypes.byref(peer_topo)) < 0 or not peer_topo.value:
                return False
            if _vfn(peer_topo, 8, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(peer_topo, ctypes.byref(dev_id)) < 0 or not dev_id.value:
                return False
            dev_id_str = ctypes.wstring_at(dev_id.value)
            if _vfn(enum_ptr, 5, ctypes.c_long, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))(enum_ptr, dev_id_str, ctypes.byref(filter_dev)) < 0 or not filter_dev.value:
                return False
            act_ks = _vfn(filter_dev, 3, ctypes.c_long, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
            if act_ks(filter_dev, ctypes.byref(iid_ks), clsctx_all, None, ctypes.byref(ks)) < 0 or not ks.value:
                return False
            ks_prop = _vfn(ks, 3, ctypes.c_long, ctypes.POINTER(_KSPROPERTY), wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG))
            for flags in (0x00000001, 0x00000002):
                prop = _KSPROPERTY(kspropset_btaudio, 0, flags)  # KSPROPERTY_ONESHOT_RECONNECT = 0
                ret_bytes = wintypes.ULONG(0)
                if ks_prop(ks, ctypes.byref(prop), ctypes.sizeof(prop), None, 0, ctypes.byref(ret_bytes)) >= 0:
                    return True
            return False
        except Exception:
            return False
        finally:
            if dev_id.value:
                ole32.CoTaskMemFree(dev_id)
            for ptr in (ks, filter_dev, peer_topo, part, peer_conn, conn, topo):
                _rel(ptr)

    should_uninit = False
    try:
        hr = ole32.CoInitializeEx(None, coinit_mta)
        should_uninit = hr >= 0
        if hr < 0 and hr != rpc_e_changed_mode:
            return False
        enum_ptr = ctypes.c_void_p()
        if ole32.CoCreateInstance(ctypes.byref(clsid_mmdev), None, clsctx_all, ctypes.byref(iid_mmdev), ctypes.byref(enum_ptr)) < 0 or not enum_ptr.value:
            return False
        try:
            succeeded = False
            for flow in (0, 1):  # eRender, eCapture
                coll = ctypes.c_void_p()
                try:
                    enum_fn = _vfn(enum_ptr, 3, ctypes.c_long, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))
                    if enum_fn(enum_ptr, flow, state_mask, ctypes.byref(coll)) < 0 or not coll.value:
                        continue
                    count = wintypes.UINT(0)
                    if _vfn(coll, 3, ctypes.c_long, ctypes.POINTER(wintypes.UINT))(coll, ctypes.byref(count)) < 0:
                        continue
                    item_fn = _vfn(coll, 4, ctypes.c_long, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))
                    for idx in range(count.value):
                        ep = ctypes.c_void_p()
                        if item_fn(coll, idx, ctypes.byref(ep)) >= 0 and ep.value:
                            try:
                                if _matches(ep) and _oneshot_reconnect(enum_ptr, ep):
                                    succeeded = True
                            finally:
                                _rel(ep)
                finally:
                    _rel(coll)
            return succeeded
        finally:
            _rel(enum_ptr)
    except Exception:
        return False
    finally:
        if should_uninit:
            ole32.CoUninitialize()


def parse_pnp_json(output: str) -> tuple[WindowsBluetoothPeer, ...]:
    """Parse JSON returned by the PowerShell PnP Bluetooth enumeration script."""
    cleaned = (output or "").strip()
    if not cleaned:
        return ()
    data = json.loads(cleaned)
    items = data if isinstance(data, list) else [data]

    by_mac: dict[str, WindowsBluetoothPeer] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        address = format_mac(item.get("Address", ""))
        if not address:
            continue
        name = str(item.get("Name") or "").strip() or address
        connected = bool(item.get("Connected", False))
        prev = by_mac.get(address)
        if prev is None:
            by_mac[address] = WindowsBluetoothPeer(name=name, address=address, connected=connected)
        else:
            # Prefer a cleaner friendly name (avoiding Avrcp/Hands-Free suffix if a base name exists)
            chosen_name = prev.name
            if len(name) < len(prev.name) and name != address:
                chosen_name = name
            by_mac[address] = WindowsBluetoothPeer(
                name=chosen_name,
                address=address,
                connected=prev.connected or connected,
            )
    return tuple(by_mac.values())


def list_pnp_bluetooth_devices(timeout: float = 8.0) -> tuple[WindowsBluetoothPeer, ...]:
    """Query Windows PnP Bluetooth devices via PowerShell (fallback for custom BT drivers)."""
    kwargs: dict[str, Any] = {
        "text": True,
        "encoding": "utf-8",
        "errors": "ignore",
        "timeout": timeout,
        "stderr": subprocess.PIPE,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    output = subprocess.check_output(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PNP_ENUM_SCRIPT],
        **kwargs,
    )
    return parse_pnp_json(output)


def list_all_devices(
    *,
    allow_pnp_fallback: bool = True,
    active_discovery: bool = False,
    discovery_seconds: int = 6,
    stop_predicate: Optional[Callable[[WindowsBluetoothPeer], bool]] = None,
) -> list[WindowsBluetoothPeer]:
    """Return paired, connected, and optionally nearby Windows Bluetooth Classic devices."""
    native_error: Exception | None = None
    by_mac: dict[str, WindowsBluetoothPeer] = {}

    try:
        if active_discovery:
            peers = discover_nearby_devices(
                discovery_seconds=discovery_seconds,
                stop_predicate=stop_predicate,
            )
        else:
            peers = get_bluetooth_devices(connected_only=False)
        for peer in peers:
            by_mac[peer.address] = peer
    except OSError as exc:
        native_error = exc

    needs_pnp = allow_pnp_fallback and not active_discovery and (
        native_error is not None
        or not any(peer.connected for peer in by_mac.values())
    )
    if needs_pnp:
        try:
            for peer in list_pnp_bluetooth_devices():
                prev = by_mac.get(peer.address)
                if prev is None:
                    by_mac[peer.address] = peer
                else:
                    by_mac[peer.address] = WindowsBluetoothPeer(
                        name=prev.name if prev.name != prev.address else peer.name,
                        address=peer.address,
                        connected=prev.connected or peer.connected,
                        authenticated=prev.authenticated or peer.authenticated,
                        remembered=prev.remembered or peer.remembered,
                    )
        except Exception:
            if native_error is not None and not by_mac:
                raise native_error

    return list(by_mac.values())
