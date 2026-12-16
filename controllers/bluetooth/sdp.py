"""Bounded SDP lookup through Windows Winsock or Linux BlueZ (no BT packages).

A lightweight child process isolates blocking native SDP calls so cancellation
kills and reaps the actual query, including WSALookupServiceBegin. Works both
from source and when frozen with PyInstaller.
"""
import ctypes
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
from uuid import UUID
import xml.etree.ElementTree as ET


class ConnectionCancelled(OSError):
    pass


SERVICE_UUIDS = (
    "0000fd2d-0000-1000-8000-00805f9b34fb",
    "00001101-0000-1000-8000-008584d01810",
    "00001101-0000-1000-8000-00805f9b34fb",
)

# Winsock Bluetooth SDP constants
_AF_BTH = 32
_BTHPROTO_RFCOMM = 3
_NS_BTH = 16
_LUP_RETURN_ADDR = 0x0100
_LUP_FLUSHCACHE = 0x1000
_WSA_NO_MORE_ERRORS = frozenset({10102, 10108, 10110})  # WSAENOMORE, WSASERVICE_NOT_FOUND, WSA_E_NO_MORE
_WSAEFAULT = 10014


# SOCKADDR_BTH uses pack(1); WSAQUERYSETW and CSADDR_INFO use native alignment.
class _SOCKADDR_BTH(ctypes.Structure):
    _pack_ = 1
    _fields_ = [
        ("addressFamily", ctypes.c_uint16),
        ("btAddr", ctypes.c_uint64),
        ("serviceClassId", ctypes.c_ubyte * 16),
        ("port", ctypes.c_uint32),
    ]


class _SOCKET_ADDRESS(ctypes.Structure):
    _fields_ = [
        ("lpSockaddr", ctypes.c_void_p),
        ("iSockaddrLength", ctypes.c_int),
    ]


class _CSADDR_INFO(ctypes.Structure):
    _fields_ = [
        ("LocalAddr", _SOCKET_ADDRESS),
        ("RemoteAddr", _SOCKET_ADDRESS),
        ("iSocketType", ctypes.c_int),
        ("iProtocol", ctypes.c_int),
    ]


class _WSAQUERYSETW(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("lpszServiceInstanceName", ctypes.c_wchar_p),
        ("lpServiceClassId", ctypes.c_void_p),
        ("lpVersion", ctypes.c_void_p),
        ("lpszComment", ctypes.c_wchar_p),
        ("dwNameSpace", ctypes.c_uint32),
        ("lpNSProviderId", ctypes.c_void_p),
        ("lpszContext", ctypes.c_wchar_p),
        ("dwNumberOfProtocols", ctypes.c_uint32),
        ("lpafpProtocols", ctypes.c_void_p),
        ("lpszQueryString", ctypes.c_wchar_p),
        ("dwNumberOfCsAddrs", ctypes.c_uint32),
        ("lpcsaBuffer", ctypes.POINTER(_CSADDR_INFO)),
        ("dwOutputFlags", ctypes.c_uint32),
        ("lpBlob", ctypes.c_void_p),
    ]


def resolve_windows_sdp_native(address: str, service_uuid: str, *, flush_cache: bool = True) -> int | None:
    """Resolve an RFCOMM channel directly via Windows ws2_32.dll (no PowerShell/csc)."""
    if sys.platform != "win32" or not hasattr(ctypes, "WinDLL"):
        raise OSError("Windows Winsock SDP is only available on Windows")
    if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address):
        raise ValueError("Invalid Bluetooth address")
    guid_bytes = UUID(service_uuid).bytes_le

    ws2 = ctypes.WinDLL("ws2_32", use_last_error=True)
    ws2.WSAStartup.argtypes = [ctypes.c_uint16, ctypes.c_void_p]
    ws2.WSAStartup.restype = ctypes.c_int
    ws2.WSACleanup.argtypes = []
    ws2.WSACleanup.restype = ctypes.c_int
    ws2.WSAGetLastError.argtypes = []
    ws2.WSAGetLastError.restype = ctypes.c_int
    ws2.WSAAddressToStringW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    ws2.WSAAddressToStringW.restype = ctypes.c_int
    ws2.WSALookupServiceBeginW.argtypes = [
        ctypes.POINTER(_WSAQUERYSETW),
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    ws2.WSALookupServiceBeginW.restype = ctypes.c_int
    ws2.WSALookupServiceNextW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    ws2.WSALookupServiceNextW.restype = ctypes.c_int
    ws2.WSALookupServiceEnd.argtypes = [ctypes.c_void_p]
    ws2.WSALookupServiceEnd.restype = ctypes.c_int

    def _win_err(code: int) -> OSError:
        win_error = getattr(ctypes, "WinError", None)
        return win_error(code) if win_error is not None else OSError(f"Winsock error {code}")

    wsa_data = ctypes.create_string_buffer(512)
    err = ws2.WSAStartup(0x0202, wsa_data)
    if err != 0:
        raise _win_err(err)

    handle = ctypes.c_void_p(0)
    try:
        bt_addr = int(address.replace(":", ""), 16)
        peer = _SOCKADDR_BTH(addressFamily=_AF_BTH, btAddr=bt_addr)
        context_buf = ctypes.create_unicode_buffer(128)
        context_len = ctypes.c_uint32(128)
        if ws2.WSAAddressToStringW(
            ctypes.byref(peer),
            ctypes.sizeof(peer),
            None,
            context_buf,
            ctypes.byref(context_len),
        ) != 0:
            raise _win_err(ws2.WSAGetLastError())

        guid_buf = (ctypes.c_ubyte * 16).from_buffer_copy(guid_bytes)
        query = _WSAQUERYSETW()
        query.dwSize = ctypes.sizeof(_WSAQUERYSETW)
        query.lpServiceClassId = ctypes.addressof(guid_buf)
        query.dwNameSpace = _NS_BTH
        query.lpszContext = context_buf.value

        begin_flags = _LUP_FLUSHCACHE if flush_cache else 0
        if ws2.WSALookupServiceBeginW(ctypes.byref(query), begin_flags, ctypes.byref(handle)) != 0:
            code = ws2.WSAGetLastError()
            if code in _WSA_NO_MORE_ERRORS:
                return None
            raise _win_err(code)

        capacity = 4096
        bth_size = ctypes.sizeof(_SOCKADDR_BTH)
        while True:
            buf = ctypes.create_string_buffer(capacity)
            size = ctypes.c_uint32(capacity)
            if ws2.WSALookupServiceNextW(handle, _LUP_RETURN_ADDR, ctypes.byref(size), buf) != 0:
                code = ws2.WSAGetLastError()
                if code == _WSAEFAULT and size.value > capacity and size.value <= 1048576:
                    capacity = size.value
                    continue
                if code in _WSA_NO_MORE_ERRORS:
                    return None
                raise _win_err(code)

            result = _WSAQUERYSETW.from_buffer(buf)
            for idx in range(result.dwNumberOfCsAddrs):
                cs = result.lpcsaBuffer[idx]
                # Windows providers may report the endpoint in RemoteAddr or LocalAddr.
                for addr in (cs.RemoteAddr, cs.LocalAddr):
                    if not addr.lpSockaddr or addr.iSockaddrLength < bth_size:
                        continue
                    endpoint = _SOCKADDR_BTH.from_address(addr.lpSockaddr)
                    if (
                        endpoint.addressFamily == _AF_BTH
                        and endpoint.btAddr == bt_addr
                        and 1 <= endpoint.port <= 30
                        and cs.iProtocol == _BTHPROTO_RFCOMM
                    ):
                        return int(endpoint.port)
    finally:
        if handle.value:
            ws2.WSALookupServiceEnd(handle)
        ws2.WSACleanup()


def _windows_sdp_worker_command(address: str, service_uuid: str) -> list[str]:
    """Build a fast, CWD-independent child process command for Windows Winsock SDP."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--sdp-resolve", address, service_uuid]
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        sibling = exe.with_name("python.exe")
        if sibling.is_file():
            exe = sibling
    return [str(exe), str(Path(__file__).resolve()), address, service_uuid]


def run_sdp_cli(address: str, service_uuid: str) -> int:
    """Entrypoint invoked by the isolated Windows SDP helper subprocess."""
    try:
        channel = resolve_windows_sdp_native(address, service_uuid, flush_cache=True)
        sys.stdout.write(f"{channel or 0}\n")
        sys.stdout.flush()
        return 0
    except Exception as exc:
        sys.stderr.write(f"{exc}\n")
        sys.stderr.flush()
        return 1


class PlatformBackend:
    @property
    def resolution_source(self):
        return "linux_sdp" if sys.platform.startswith("linux") else "windows_sdp"

    def resolve_rfcomm_channel(self, address, service_uuid, timeout, cancel):
        if sys.platform != "win32" and not sys.platform.startswith("linux"):
            return None
        if not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address):
            raise ValueError("Invalid Bluetooth address")
        service_uuid = str(UUID(service_uuid))
        if sys.platform.startswith("linux"):
            return self._resolve_linux_channel(address, service_uuid, timeout, cancel)
        deadline = time.monotonic() + timeout
        cmd = _windows_sdp_worker_command(address, service_uuid)
        with subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000,
        ) as process:
            try:
                while True:
                    if cancel.is_set():
                        raise ConnectionCancelled("SDP lookup cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("SDP lookup timed out")
                    try:
                        output, error = process.communicate(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if process.returncode:
                    raise OSError("Windows SDP query failed: " + error.decode(errors="replace").strip())
                channel = int(output.strip())
                if channel == 0:
                    return None
                if not 1 <= channel <= 30:
                    raise OSError("Invalid SDP RFCOMM channel")
                return channel
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()

    def _resolve_linux_channel(self, address, service_uuid, timeout, cancel):
        deadline = time.monotonic() + timeout
        if cancel.is_set():
            raise ConnectionCancelled("SDP lookup cancelled")
        if timeout <= 0:
            raise TimeoutError("SDP lookup timed out")
        # Search Bluetooth-base UUIDs directly, including services that are not
        # in the public browse group. sdptool search cannot accept an arbitrary
        # vendor 128-bit UUID, so browse this peer for those and match locally.
        # No RFCOMM channels are probed and no other Bluetooth peers are scanned.
        if service_uuid[8:] == "-0000-1000-8000-00805f9b34fb":
            command = ["sdptool", "search", "--bdaddr", address, "--xml",
                       f"0x{int(service_uuid[:8], 16):x}"]
        else:
            command = ["sdptool", "browse", "--xml", address]
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
        except FileNotFoundError as error:
            raise OSError("Linux SDP discovery requires BlueZ's sdptool") from error
        with process:
            try:
                while True:
                    if cancel.is_set():
                        raise ConnectionCancelled("SDP lookup cancelled")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Linux SDP lookup timed out")
                    try:
                        output, error = process.communicate(timeout=min(0.05, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if cancel.is_set():
                    raise ConnectionCancelled("SDP lookup cancelled")
                if time.monotonic() >= deadline:
                    raise TimeoutError("Linux SDP lookup timed out")
                if process.returncode:
                    raise OSError("Linux SDP query failed: " + error.decode(errors="replace").strip())
                # Some sdptool versions report failed browse requests on stderr
                # while returning zero. Do not present those as empty catalogs.
                if error.strip():
                    raise OSError("Linux SDP query reported: " + error.decode(errors="replace").strip())
                return _linux_record_channel(output, service_uuid)
            finally:
                if process.poll() is None:
                    process.kill()
                process.communicate()

    def create_rfcomm_socket(self):
        if not hasattr(socket, "AF_BLUETOOTH") or not hasattr(socket, "BTPROTO_RFCOMM"):
            raise OSError(
                "This Python build lacks AF_BLUETOOTH/RFCOMM socket support. "
                "Install official Python 3.10+ for Windows from python.org."
            )
        return socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)


def _sdp_uuid(value):
    """Expand only standard short UUIDs; preserve vendor-specific 128-bit IDs."""
    if re.fullmatch(r"(?:0x)?[0-9a-fA-F]{1,8}", value):
        short = int(value, 16)
        return str(UUID(f"{short:08x}-0000-1000-8000-00805f9b34fb"))
    return str(UUID(value))


def _linux_record_channel(output, service_uuid):
    """Read RFCOMM only from the exact service's own ProtocolDescriptorList."""
    # BlueZ emits separate XML documents, with optional human-readable headers.
    # Parse each record independently, so channels cannot cross record bounds.
    records = re.findall(rb"<record\b[^>]*>.*?</record\s*>", output, re.DOTALL)
    if output.count(b"<record") != len(records):
        raise OSError("Incomplete Linux SDP XML records")
    channels = set()
    for raw in records:
        try:
            record = ET.fromstring(raw)
            attributes = {int(attr.attrib["id"], 0): attr for attr in record.findall("attribute")}
            services = []
            for attribute_id in (0x0001, 0x0003):  # ServiceClassIDList, ServiceID
                attr = attributes.get(attribute_id)
                if attr is not None:
                    services.extend(_sdp_uuid(node.attrib["value"]) for node in attr.iter("uuid"))
            if service_uuid not in services:
                continue
            protocols = attributes.get(0x0004)
            if protocols is None:
                continue
            for descriptor in protocols.findall("./sequence/sequence"):
                fields = list(descriptor)
                if not fields or fields[0].tag != "uuid":
                    continue
                if _sdp_uuid(fields[0].attrib["value"]) != "00000003-0000-1000-8000-00805f9b34fb":
                    continue
                if len(fields) != 2 or fields[1].tag != "uint8":
                    raise ValueError("Invalid RFCOMM descriptor")
                channel = int(fields[1].attrib["value"], 0)
                if not 1 <= channel <= 30:
                    raise ValueError("Invalid RFCOMM channel")
                channels.add(channel)
        except (ET.ParseError, KeyError, ValueError) as error:
            raise OSError("Invalid Linux SDP service record") from error
    if len(channels) > 1:
        raise OSError("Ambiguous RFCOMM channels for the requested service UUID")
    return next(iter(channels), None)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.stderr.write("Usage: sdp.py <MAC> <SERVICE_UUID>\n")
        sys.exit(2)
    sys.exit(run_sdp_cli(sys.argv[1], sys.argv[2]))
