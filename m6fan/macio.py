"""Low-level macOS access for m6fan: the SMC (fans, SMC temperature keys),
IOHID temperature sensors, and the system thermal state.

Standard library only (ctypes). Reading needs no root; writing to the SMC
needs root. This module must stay self-contained, because
tools/make_standalone_probe.py pastes it into dist/m6fan_probe.py.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import fnmatch
import struct
import sys

IS_MAC = sys.platform == "darwin"

# ---------------------------------------------------------------- SMC ----

KERNEL_INDEX_SMC = 2           # IOConnectCallStructMethod selector
CMD_READ_BYTES = 5
CMD_WRITE_BYTES = 6
CMD_READ_INDEX = 8
CMD_READ_KEYINFO = 9

KIO_RETURN_NOT_PRIVILEGED = 0xE00002C1
KIO_RETURN_SUCCESS = 0
SMC_RESULT_KEY_NOT_FOUND = 0x84


class SMCVers(ctypes.Structure):
    _fields_ = [("major", ctypes.c_ubyte), ("minor", ctypes.c_ubyte),
                ("build", ctypes.c_ubyte), ("reserved", ctypes.c_ubyte),
                ("release", ctypes.c_uint16)]


class SMCPLimit(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint16), ("length", ctypes.c_uint16),
                ("cpuPLimit", ctypes.c_uint32), ("gpuPLimit", ctypes.c_uint32),
                ("memPLimit", ctypes.c_uint32)]


class SMCKeyInfo(ctypes.Structure):
    _fields_ = [("dataSize", ctypes.c_uint32), ("dataType", ctypes.c_uint32),
                ("dataAttributes", ctypes.c_ubyte)]


class SMCParam(ctypes.Structure):
    """SMCKeyData_t from Apple's smc.h; must be 80 bytes."""
    _fields_ = [("key", ctypes.c_uint32), ("vers", SMCVers),
                ("pLimitData", SMCPLimit), ("keyInfo", SMCKeyInfo),
                ("result", ctypes.c_ubyte), ("status", ctypes.c_ubyte),
                ("data8", ctypes.c_ubyte), ("data32", ctypes.c_uint32),
                ("bytes", ctypes.c_ubyte * 32)]


assert ctypes.sizeof(SMCParam) == 80, ctypes.sizeof(SMCParam)


def _framework(name: str):
    path = ctypes.util.find_library(name) or f"/System/Library/Frameworks/{name}.framework/{name}"
    return ctypes.CDLL(path)


def fourcc(s: str) -> int:
    b = s.encode("latin-1")
    if len(b) != 4:
        raise ValueError(f"SMC key must be 4 characters: {s!r}")
    return int.from_bytes(b, "big")


def from_fourcc(n: int) -> str:
    return n.to_bytes(4, "big").decode("latin-1")


def decode(dtype: str, data: bytes):
    """Turn raw SMC bytes into a Python value. Unknown types stay hex."""
    t = dtype
    try:
        if t == "flt " and len(data) >= 4:
            return struct.unpack("<f", data[:4])[0]   # little-endian on Apple Silicon
        if t in ("ui8 ", "ui16", "ui32", "ui64"):
            return int.from_bytes(data, "big")
        if t in ("si8 ", "si16", "si32", "si64"):
            return int.from_bytes(data, "big", signed=True)
        if t == "flag":
            return bool(data[0]) if data else None
        if t == "fpe2" and len(data) >= 2:
            return int.from_bytes(data[:2], "big") / 4.0
        if t == "sp78" and len(data) >= 2:
            return int.from_bytes(data[:2], "big", signed=True) / 256.0
        if t == "ioft" and len(data) >= 8:
            return int.from_bytes(data[:8], "little") / 65536.0
        if t.startswith("ch8"):
            return data.split(b"\0", 1)[0].decode("latin-1", "replace")
    except Exception:
        pass
    return data.hex()


def encode(dtype: str, size: int, value) -> bytes:
    if dtype == "flt ":
        return struct.pack("<f", float(value))
    if dtype in ("ui8 ", "ui16", "ui32", "ui64", "flag"):
        return int(value).to_bytes(size, "big")
    raise ValueError(f"writing type {dtype!r} is not supported")


class SMCError(Exception):
    def __init__(self, msg, code=None):
        super().__init__(msg)
        self.code = code

    @property
    def not_privileged(self):
        return self.code == KIO_RETURN_NOT_PRIVILEGED


class SMC:
    """Connection to AppleSMC. Use as a context manager or call close()."""

    def __init__(self):
        if not IS_MAC:
            raise SMCError("the SMC is only available on macOS")
        iokit = _framework("IOKit")
        libsys = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        iokit.IOServiceMatching.restype = ctypes.c_void_p
        iokit.IOServiceMatching.argtypes = [ctypes.c_char_p]
        iokit.IOServiceGetMatchingService.restype = ctypes.c_uint32
        iokit.IOServiceGetMatchingService.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        iokit.IOServiceOpen.restype = ctypes.c_int32
        iokit.IOServiceOpen.argtypes = [ctypes.c_uint32, ctypes.c_uint32,
                                        ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        iokit.IOServiceClose.argtypes = [ctypes.c_uint32]
        iokit.IOObjectRelease.argtypes = [ctypes.c_uint32]
        iokit.IOConnectCallStructMethod.restype = ctypes.c_int32
        iokit.IOConnectCallStructMethod.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t)]
        self._iokit = iokit
        task = ctypes.c_uint32.in_dll(libsys, "mach_task_self_").value
        service = iokit.IOServiceGetMatchingService(0, iokit.IOServiceMatching(b"AppleSMC"))
        if not service:
            raise SMCError("AppleSMC service not found")
        conn = ctypes.c_uint32(0)
        kr = iokit.IOServiceOpen(service, task, 0, ctypes.byref(conn))
        iokit.IOObjectRelease(service)
        if kr != KIO_RETURN_SUCCESS:
            raise SMCError(f"IOServiceOpen failed: {kr & 0xffffffff:#x}", kr & 0xffffffff)
        self._conn = conn.value
        self._info: dict[str, tuple[str, int]] = {}

    def close(self):
        if getattr(self, "_conn", 0):
            self._iokit.IOServiceClose(self._conn)
            self._conn = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _call(self, p: SMCParam) -> SMCParam:
        out = SMCParam()
        size = ctypes.c_size_t(ctypes.sizeof(SMCParam))
        kr = self._iokit.IOConnectCallStructMethod(
            self._conn, KERNEL_INDEX_SMC, ctypes.byref(p), ctypes.sizeof(SMCParam),
            ctypes.byref(out), ctypes.byref(size))
        kr &= 0xffffffff
        if kr != KIO_RETURN_SUCCESS:
            name = "not privileged (run with sudo)" if kr == KIO_RETURN_NOT_PRIVILEGED else ""
            raise SMCError(f"SMC call failed: {kr:#x} {name}".strip(), kr)
        if out.result != 0:
            raise SMCError(f"SMC result {out.result:#x} for {from_fourcc(p.key)}", out.result)
        return out

    def key_info(self, key: str) -> tuple[str, int]:
        if key not in self._info:
            p = SMCParam(key=fourcc(key), data8=CMD_READ_KEYINFO)
            out = self._call(p)
            self._info[key] = (from_fourcc(out.keyInfo.dataType), out.keyInfo.dataSize)
        return self._info[key]

    def has(self, key: str) -> bool:
        try:
            self.key_info(key)
            return True
        except SMCError:
            return False

    def read_raw(self, key: str) -> tuple[str, bytes]:
        dtype, size = self.key_info(key)
        p = SMCParam(key=fourcc(key), data8=CMD_READ_BYTES)
        p.keyInfo.dataSize = size
        out = self._call(p)
        return dtype, bytes(out.bytes[:size])

    def read(self, key: str):
        dtype, data = self.read_raw(key)
        return decode(dtype, data)

    def write(self, key: str, value) -> None:
        dtype, size = self.key_info(key)
        data = encode(dtype, size, value)
        p = SMCParam(key=fourcc(key), data8=CMD_WRITE_BYTES)
        p.keyInfo.dataSize = size
        for i, b in enumerate(data[:32]):
            p.bytes[i] = b
        self._call(p)

    def key_count(self) -> int:
        return int(self.read("#KEY"))

    def key_at(self, index: int) -> str:
        p = SMCParam(data8=CMD_READ_INDEX, data32=index)
        return from_fourcc(self._call(p).key)

    def all_keys(self) -> list[str]:
        keys = []
        for i in range(self.key_count()):
            try:
                keys.append(self.key_at(i))
            except SMCError:
                continue
        return keys


# ------------------------------------------------------------ IOHID ----

class HIDTemps:
    """Temperature sensors seen through IOHIDEventSystemClient (private API,
    used by most Apple Silicon temperature tools). Names look like
    'PMU tdie3' or 'GPU MTR Temp Sensor1' and differ per chip."""

    _TEMP_EVENT = 15
    _UTF8 = 0x08000100

    def __init__(self):
        if not IS_MAC:
            raise OSError("IOHID is only available on macOS")
        cf = _framework("CoreFoundation")
        io = _framework("IOKit")
        vp, i32, i64 = ctypes.c_void_p, ctypes.c_int32, ctypes.c_int64
        for name, res, args in [
            ("CFStringCreateWithCString", vp, [vp, ctypes.c_char_p, ctypes.c_uint32]),
            ("CFNumberCreate", vp, [vp, ctypes.c_int, vp]),
            ("CFDictionaryCreate", vp, [vp, vp, vp, ctypes.c_long, vp, vp]),
            ("CFArrayGetCount", ctypes.c_long, [vp]),
            ("CFArrayGetValueAtIndex", vp, [vp, ctypes.c_long]),
            ("CFStringGetCString", ctypes.c_bool, [vp, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]),
            ("CFGetTypeID", ctypes.c_ulong, [vp]),
            ("CFStringGetTypeID", ctypes.c_ulong, []),
            ("CFRelease", None, [vp]),
        ]:
            f = getattr(cf, name)
            f.restype, f.argtypes = res, args
        for name, res, args in [
            ("IOHIDEventSystemClientCreate", vp, [vp]),
            ("IOHIDEventSystemClientSetMatching", i32, [vp, vp]),
            ("IOHIDEventSystemClientCopyServices", vp, [vp]),
            ("IOHIDServiceClientCopyProperty", vp, [vp, vp]),
            ("IOHIDServiceClientCopyEvent", vp, [vp, i64, i32, i64]),
            ("IOHIDEventGetFloatValue", ctypes.c_double, [vp, i32]),
        ]:
            f = getattr(io, name)
            f.restype, f.argtypes = res, args
        self._cf, self._io = cf, io

        def cfstr(s):
            return cf.CFStringCreateWithCString(None, s.encode(), self._UTF8)

        def cfnum(n):
            v = ctypes.c_int32(n)
            return cf.CFNumberCreate(None, 3, ctypes.byref(v))   # kCFNumberSInt32Type

        keys = (vp * 2)(cfstr("PrimaryUsagePage"), cfstr("PrimaryUsage"))
        vals = (vp * 2)(cfnum(0xFF00), cfnum(5))
        kcb = ctypes.c_char.in_dll(cf, "kCFTypeDictionaryKeyCallBacks")
        vcb = ctypes.c_char.in_dll(cf, "kCFTypeDictionaryValueCallBacks")
        match = cf.CFDictionaryCreate(None, keys, vals, 2, ctypes.addressof(kcb), ctypes.addressof(vcb))
        self._client = io.IOHIDEventSystemClientCreate(None)
        if not self._client:
            raise OSError("IOHIDEventSystemClientCreate failed")
        io.IOHIDEventSystemClientSetMatching(self._client, match)
        self._product = cfstr("Product")
        self._services: list[tuple[str, int]] = []
        arr = io.IOHIDEventSystemClientCopyServices(self._client)
        if arr:
            seen: dict[str, int] = {}
            for i in range(cf.CFArrayGetCount(arr)):
                svc = cf.CFArrayGetValueAtIndex(arr, i)
                name = self._name(svc) or f"sensor{i}"
                seen[name] = seen.get(name, 0) + 1
                if seen[name] > 1:
                    name = f"{name}#{seen[name]}"
                self._services.append((name, svc))
            self._arr = arr          # keep services alive

    def _name(self, svc):
        cf = self._cf
        prop = self._io.IOHIDServiceClientCopyProperty(svc, self._product)
        if not prop:
            return None
        try:
            if cf.CFGetTypeID(prop) != cf.CFStringGetTypeID():
                return None
            buf = ctypes.create_string_buffer(256)
            if cf.CFStringGetCString(prop, buf, 256, self._UTF8):
                return buf.value.decode("utf-8", "replace")
            return None
        finally:
            cf.CFRelease(prop)

    def names(self) -> list[str]:
        return [n for n, _ in self._services]

    def read(self) -> dict[str, float]:
        out = {}
        for name, svc in self._services:
            ev = self._io.IOHIDServiceClientCopyEvent(svc, self._TEMP_EVENT, 0, 0)
            if not ev:
                continue
            try:
                v = self._io.IOHIDEventGetFloatValue(ev, self._TEMP_EVENT << 16)
            finally:
                self._cf.CFRelease(ev)
            if -50.0 < v < 150.0:
                out[name] = round(v, 2)
        return out


# ------------------------------------------------------ thermal state ----

THERMAL_STATES = ["nominal", "fair", "serious", "critical"]


class ThermalState:
    """NSProcessInfo.thermalState: macOS's own view of thermal pressure.
    'serious' and 'critical' mean the system is limiting performance."""

    def __init__(self):
        if not IS_MAC:
            raise OSError("macOS only")
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/Foundation.framework/Foundation")
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        addr = ctypes.cast(objc.objc_msgSend, ctypes.c_void_p).value
        send_obj = ctypes.CFUNCTYPE(ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)(addr)
        self._send_long = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(addr)
        cls = objc.objc_getClass(b"NSProcessInfo")
        self._pi = send_obj(cls, objc.sel_registerName(b"processInfo"))
        self._sel = objc.sel_registerName(b"thermalState")

    def read(self) -> str:
        n = self._send_long(self._pi, self._sel)
        return THERMAL_STATES[n] if 0 <= n < len(THERMAL_STATES) else f"unknown({n})"


def match_any(name: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)
