"""Windows HID transport, using only ctypes (no hidapi or pip packages).

Windows exposes every top-level HID collection as its own device, so the
0xFFA0 configuration collection has its own path. Differences from hidraw:

* A write must be exactly OutputReportByteLength bytes, report id first.
  This controller declares no report ids, so that byte is 0x00.
* A read always has the report id prepended, even when it is 0. hidraw does
  not do that, so it is removed here to keep the rest of the code identical.

Only fixed-width types are used, so the structures have the same layout on
any host and can be exercised by the tests on Linux.
"""

from __future__ import annotations

import ctypes
from ctypes import (POINTER, Structure, byref, c_int32, c_size_t, c_uint8,
                    c_uint16, c_uint32, c_void_p, c_wchar_p, sizeof)

DIGCF_PRESENT, DIGCF_DEVICEINTERFACE = 0x02, 0x10
GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
FILE_SHARE_READ, FILE_SHARE_WRITE = 0x01, 0x02
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE = c_void_p(-1).value
HIDP_STATUS_SUCCESS = 0x00110000
WAIT_OBJECT_0, WAIT_TIMEOUT = 0, 258
ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION = 5, 32
ERROR_IO_PENDING = 997
WRITE_TIMEOUT_MS = 1000


class GUID(Structure):
    _fields_ = [("a", c_uint32), ("b", c_uint16), ("c", c_uint16),
                ("d", c_uint8 * 8)]


class SP_DEVICE_INTERFACE_DATA(Structure):
    _fields_ = [("cbSize", c_uint32), ("guid", GUID), ("Flags", c_uint32),
                ("Reserved", c_size_t)]


class HIDD_ATTRIBUTES(Structure):
    _fields_ = [("Size", c_uint32), ("VendorID", c_uint16),
                ("ProductID", c_uint16), ("VersionNumber", c_uint16)]


class HIDP_CAPS(Structure):
    _fields_ = [("Usage", c_uint16), ("UsagePage", c_uint16),
                ("InputReportByteLength", c_uint16),
                ("OutputReportByteLength", c_uint16),
                ("FeatureReportByteLength", c_uint16),
                ("Reserved", c_uint16 * 17), ("Counts", c_uint16 * 10)]


class OVERLAPPED(Structure):
    _fields_ = [("Internal", c_size_t), ("InternalHigh", c_size_t),
                ("Offset", c_uint32), ("OffsetHigh", c_uint32),
                ("hEvent", c_void_p)]


def _load():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    setup = ctypes.WinDLL("setupapi", use_last_error=True)
    hid = ctypes.WinDLL("hid", use_last_error=True)

    def sig(dll, name, res, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = res, args

    H, D, B = c_void_p, c_uint32, c_int32
    PD, PO = POINTER(D), POINTER(OVERLAPPED)
    sig(k32, "CreateFileW", H, c_wchar_p, D, D, c_void_p, D, D, H)
    sig(k32, "CreateEventW", H, c_void_p, B, B, c_wchar_p)
    sig(k32, "ResetEvent", B, H)
    sig(k32, "CloseHandle", B, H)
    sig(k32, "ReadFile", B, H, c_void_p, D, PD, PO)
    sig(k32, "WriteFile", B, H, c_void_p, D, PD, PO)
    sig(k32, "WaitForSingleObject", D, H, D)
    sig(k32, "GetOverlappedResult", B, H, PO, PD, B)
    sig(k32, "CancelIoEx", B, H, PO)

    PI = POINTER(SP_DEVICE_INTERFACE_DATA)
    sig(setup, "SetupDiGetClassDevsW", H, POINTER(GUID), c_wchar_p, H, D)
    sig(setup, "SetupDiEnumDeviceInterfaces", B, H, c_void_p,
        POINTER(GUID), D, PI)
    sig(setup, "SetupDiGetDeviceInterfaceDetailW", B, H, PI, c_void_p, D,
        PD, c_void_p)
    sig(setup, "SetupDiDestroyDeviceInfoList", B, H)

    # The HidD_* functions return a one-byte BOOLEAN, not a BOOL.
    sig(hid, "HidD_GetHidGuid", None, POINTER(GUID))
    sig(hid, "HidD_GetAttributes", c_uint8, H, POINTER(HIDD_ATTRIBUTES))
    sig(hid, "HidD_GetProductString", c_uint8, H, c_void_p, D)
    sig(hid, "HidD_GetPreparsedData", c_uint8, H, POINTER(c_void_p))
    sig(hid, "HidD_FreePreparsedData", c_uint8, c_void_p)
    sig(hid, "HidP_GetCaps", c_int32, c_void_p, POINTER(HIDP_CAPS))
    return k32, setup, hid


_dlls = None


def _api():
    global _dlls
    if _dlls is None:
        _dlls = _load()
    return _dlls


def _error(code: int | None = None) -> OSError:
    code = ctypes.get_last_error() if code is None else code
    if code in (ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION):
        return PermissionError(code, "access denied")
    return OSError(code, ctypes.FormatError(code).strip())


def _paths() -> list[str]:
    _k32, setup, hid = _api()
    guid = GUID()
    hid.HidD_GetHidGuid(byref(guid))
    devs = setup.SetupDiGetClassDevsW(byref(guid), None, None,
                                      DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if devs == INVALID_HANDLE:
        raise _error()
    out = []
    try:
        index = 0
        while True:
            data = SP_DEVICE_INTERFACE_DATA()
            data.cbSize = sizeof(data)
            if not setup.SetupDiEnumDeviceInterfaces(
                    devs, None, byref(guid), index, byref(data)):
                return out
            index += 1
            need = c_uint32()
            setup.SetupDiGetDeviceInterfaceDetailW(
                devs, byref(data), None, 0, byref(need), None)
            if need.value < 8:
                continue
            buf = ctypes.create_string_buffer(need.value)
            # cbSize is the size of the fixed part only: 8 on 64-bit, 6 on 32.
            c_uint32.from_buffer(buf).value = 8 if sizeof(c_void_p) == 8 else 6
            if setup.SetupDiGetDeviceInterfaceDetailW(
                    devs, byref(data), buf, need.value, None, None):
                raw = buf.raw[4:]
                out.append(raw.decode("utf-16-le", "replace").split("\0")[0])
    finally:
        setup.SetupDiDestroyDeviceInfoList(devs)


def _caps(handle) -> HIDP_CAPS | None:
    _k32, _setup, hid = _api()
    pre = c_void_p()
    if not hid.HidD_GetPreparsedData(handle, byref(pre)):
        return None
    try:
        caps = HIDP_CAPS()
        if hid.HidP_GetCaps(pre, byref(caps)) != HIDP_STATUS_SUCCESS:
            return None
        return caps
    finally:
        hid.HidD_FreePreparsedData(pre)


def enumerate_hid():
    """Yield (path, vid, pid, usage_page, name) for every HID collection."""
    k32, _setup, hid = _api()
    for path in _paths():
        # Asking for no access lets us identify devices we could not open.
        handle = k32.CreateFileW(path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                 None, OPEN_EXISTING, 0, None)
        if handle == INVALID_HANDLE:
            continue
        try:
            attrs = HIDD_ATTRIBUTES()
            attrs.Size = sizeof(attrs)
            if not hid.HidD_GetAttributes(handle, byref(attrs)):
                continue
            caps = _caps(handle)
            text = ctypes.create_string_buffer(254)
            ok = hid.HidD_GetProductString(handle, text, len(text))
            name = (text.raw.decode("utf-16-le", "replace").split("\0")[0]
                    if ok else "")
            yield (path, attrs.VendorID, attrs.ProductID,
                   caps.UsagePage if caps else None, name)
        finally:
            k32.CloseHandle(handle)


class WindowsTransport:
    def __init__(self, path: str):
        self._handle = self._read_event = self._write_event = None
        self._pending = False
        k32 = _api()[0]
        handle = k32.CreateFileW(
            path, GENERIC_READ | GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED, None)
        if handle == INVALID_HANDLE:
            raise _error()
        self._handle = handle
        try:
            caps = _caps(handle)
            if caps is None or not (caps.InputReportByteLength
                                    and caps.OutputReportByteLength):
                raise OSError("this HID interface has no input/output reports")
            self.out_len = caps.OutputReportByteLength
            self._buf = ctypes.create_string_buffer(caps.InputReportByteLength)
            self._read_event = k32.CreateEventW(None, 1, 0, None)
            self._write_event = k32.CreateEventW(None, 1, 0, None)
            if not self._read_event or not self._write_event:
                raise _error()
            # Must outlive the pending read, so it lives on the instance.
            self._read_ov = OVERLAPPED()
        except OSError:
            self.close()
            raise

    def write(self, data: bytes) -> None:
        k32 = _api()[0]
        if any(data[self.out_len:]):
            raise OSError(f"frame of {len(data)} bytes does not fit the "
                          f"{self.out_len}-byte output report")
        out = data[:self.out_len].ljust(self.out_len, b"\0")
        buf = ctypes.create_string_buffer(out, len(out))
        ov = OVERLAPPED()
        ov.hEvent = self._write_event
        k32.ResetEvent(self._write_event)
        done = c_uint32()
        if not k32.WriteFile(self._handle, buf, len(out), None, byref(ov)):
            code = ctypes.get_last_error()
            if code != ERROR_IO_PENDING:
                raise _error(code)
            if k32.WaitForSingleObject(self._write_event,
                                       WRITE_TIMEOUT_MS) != WAIT_OBJECT_0:
                k32.CancelIoEx(self._handle, byref(ov))
                # Windows owns buf and ov until the cancel has completed.
                k32.GetOverlappedResult(self._handle, byref(ov),
                                        byref(done), 1)
                raise OSError("write timed out")
        if not k32.GetOverlappedResult(self._handle, byref(ov),
                                       byref(done), 1):
            raise _error()

    def read(self, timeout: float) -> bytes | None:
        """One input report without its report id, or None on timeout."""
        k32 = _api()[0]
        if not self._pending:
            k32.ResetEvent(self._read_event)
            self._read_ov = OVERLAPPED()
            self._read_ov.hEvent = self._read_event
            if not k32.ReadFile(self._handle, self._buf, len(self._buf),
                                None, byref(self._read_ov)):
                code = ctypes.get_last_error()
                if code != ERROR_IO_PENDING:
                    raise _error(code)
            self._pending = True
        # Round up, so a sub-millisecond remainder does not busy-loop.
        ms = max(0, int(timeout * 1000 + 0.999))
        state = k32.WaitForSingleObject(self._read_event, ms)
        if state == WAIT_TIMEOUT:
            return None                  # stays pending for the next call
        if state != WAIT_OBJECT_0:
            raise _error()
        done = c_uint32()
        ok = k32.GetOverlappedResult(self._handle, byref(self._read_ov),
                                     byref(done), 1)
        self._pending = False
        if not ok:
            raise _error()
        return self._buf.raw[1:done.value]

    def close(self) -> None:
        k32 = _api()[0]
        if self._pending:
            k32.CancelIoEx(self._handle, byref(self._read_ov))
            k32.GetOverlappedResult(self._handle, byref(self._read_ov),
                                    byref(c_uint32()), 1)
            self._pending = False
        for name in ("_read_event", "_write_event", "_handle"):
            if getattr(self, name):
                k32.CloseHandle(getattr(self, name))
                setattr(self, name, None)
