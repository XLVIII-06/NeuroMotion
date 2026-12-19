"""Minimal 64-bit Nori Xvision 10.00.10 binding for this DECXIN USB camera."""

import ctypes as ct
from contextlib import ExitStack, contextmanager
from pathlib import Path
from queue import Empty, Full, Queue
from time import perf_counter_ns
from typing import NamedTuple

SDK = Path(__file__).resolve().with_name("Nori_Xvision_API_x64.dll")
TARGET = (0x1BCF, 0x2D4F)
U, S, L, Str = ct.c_uint32, ct.c_uint16, ct.c_int32, ct.c_char * 260
PU, PL = ct.POINTER(U), ct.POINTER(L)
OnFrame = ct.CFUNCTYPE(U, U, ct.c_void_p, U, U, U, ct.c_void_p)
TRIGGERS = {"free": 0, "software": 1, "hardware": 2, "command": 3}


class Device(ct.Structure):
    _fields_ = [
        ("vid", S),
        ("pid", S),
        ("bcd", S),
        ("vendor", Str),
        ("product", Str),
        ("serial", Str),
        ("usb", U),
        ("port", S),
        ("number", S),
        ("hub", Str),
        ("pdo", Str),
        ("device_id", Str),
        ("friendly", Str),
        ("reserved", S),
    ]


class Version(ct.Structure):
    _fields_ = [(key, Str) for key in ("sdk", "chip", "isp", "fpga")]


class Mode(ct.Structure):
    _fields_ = [("fmt", U), ("width", U), ("height", U), ("fps", ct.c_float)]

    @property
    def fourcc(self):
        return self.fmt.to_bytes(4, "little").decode("ascii")

    def info(self):
        return {"format": self.fourcc, "width": self.width, "height": self.height, "fps": self.fps}


class Frame(ct.Structure):
    # FILETIME is two DWORDs. PixFormat has a different field order from VIDEO_INFO.
    _fields_ = [
        ("addr", ct.c_void_p),
        ("size", U),
        ("number", ct.c_uint64),
        ("low", U),
        ("high", U),
        ("fps", ct.c_float),
        ("fmt", U),
        ("width", U),
        ("height", U),
        ("capacity", U),
    ]


class Packet(NamedTuple):
    arrival_ns: int
    number: int | None
    filetime: int | None
    reported_fps: float | None
    data: bytes


class CallbackQueue:
    """Copy only. This SDK callback has no frame ID, sensor timestamp or FPS fields."""

    def __init__(self, mode):
        self.queue = Queue(maxsize=360)
        self.mode = mode
        self.callback = OnFrame(self._receive)
        self.failure = None

    def _receive(self, fmt, addr, size, width, height, user):
        now = perf_counter_ns()
        try:
            if (fmt, width, height) != (self.mode.fmt, self.mode.width, self.mode.height):
                raise ValueError("Unexpected callback video format")
            if not addr or not 0 < size <= width * height * 4:
                raise ValueError("Invalid callback buffer")
            packet = Packet(now, None, None, None, ct.string_at(addr, size))
            self.queue.put_nowait(packet)
        except Full:
            self.failure = RuntimeError("Recording queue overflow")
        except Exception as exc:  # noqa: BLE001 - never propagate through a C callback
            self.failure = exc
        return 0

    def read(self, mode, timeout_ms=100):
        if self.failure:
            raise self.failure
        try:
            return self.queue.get(timeout=timeout_ms / 1000)
        except Empty:
            return None


class SdkError(RuntimeError):
    def __init__(self, name, code):
        self.code = code
        super().__init__(f"Nori_Xvision_{name} returned 0x{code:04X}")


def bind():
    if ct.sizeof(ct.c_void_p) != 8 or ct.sizeof(Frame) != 56:
        raise RuntimeError("Use 64-bit Python on Windows.")
    dll = ct.CDLL(str(SDK))
    signatures = {
        "Init": (U, PU),
        "UnInit": (),
        "GetDeviceInfo": (U, ct.POINTER(Device)),
        "GetVersion": (U, ct.POINTER(Version)),
        "GetDeviceVideoInfoSize": (U, PU),
        "GetDeviceVideoInfo": (U, U, ct.POINTER(Mode)),
        "DeviceVideoInit": (U, Mode),
        "DeviceVideoUnInit": (U,),
        "VideoStart": (U,),
        "VideoStop": (U,),
        "VideoCallBack": (U, OnFrame, ct.c_void_p),
        "GetFrameBuff": (U, ct.POINTER(ct.POINTER(Frame)), U),
        "FreeFrameBuff": (U, ct.POINTER(Frame)),
        "SetTriggerCommand": (U,),
        "GetSensorGain": (U, PU, PU, PU, PU),
        "SetSensorGain": (U, U),
    }
    for prop in ("TriggerMode", "TriggerFrequency", "SensorShutter", "SensorMirrorFlip"):
        signatures["Get" + prop] = (U, PU)
        signatures["Set" + prop] = (U, U)
    for prop in ("ProcessingUnitControl", "CameraTerminalControl"):
        signatures["Get" + prop] = (U, U) + (PL,) * 7
        signatures["Set" + prop] = (U, U, L, L)
    for name, args in signatures.items():
        fn = getattr(dll, "Nori_Xvision_" + name)
        fn.argtypes = args
        fn.restype = U
    return dll


class Camera:
    def __init__(self):
        self.dll = bind()

    def _run(self, name, *args):
        code = getattr(self.dll, "Nori_Xvision_" + name)(*args)
        if code:
            raise SdkError(name, code)

    def call(self, name, *args):
        self._run(name, self.index, *args)

    def __enter__(self):
        n = U()
        self._run("Init", 1, n)
        try:
            matches = []
            for i in range(n.value):
                d = Device()
                self._run("GetDeviceInfo", i, d)
                if (d.vid, d.pid) == TARGET and d.product == b"DECXIN CAMERA":
                    matches.append((i, d))
            if len(matches) != 1:
                raise RuntimeError(f"Expected one DECXIN CAMERA (1BCF:2D4F), found {len(matches)}.")
            self.index, d = matches[0]
            ver = Version()
            self.call("GetVersion", ver)
            self.device = {
                "name": d.product.decode(),
                "usb_id": f"{d.vid:04X}:{d.pid:04X}",
                "bcdUSB": f"0x{d.usb:04X}",
                "bcdDevice": f"0x{d.bcd:04X}",
                "sdk": ver.sdk.decode(),
                "chip": ver.chip.decode(),
                "isp": ver.isp.decode(),
            }
            self.call("GetDeviceVideoInfoSize", n)
            self.modes = [Mode() for _ in range(n.value)]
            for i, mode in enumerate(self.modes):
                self.call("GetDeviceVideoInfo", i, mode)
            return self
        except BaseException:
            self._run("UnInit")
            raise

    def __exit__(self, *exc):
        self._run("UnInit")

    def get(self, prop):
        value = U()
        self.call("Get" + prop, value)
        return value.value

    def set_checked(self, prop, value):
        self.call("Set" + prop, value)
        actual = self.get(prop)
        if actual != value:
            raise RuntimeError(f"{prop} requested {value}, read {actual}")

    def gain(self):
        values = [U() for _ in range(4)]
        self.call("GetSensorGain", *values)
        return dict(zip(("value", "min", "max", "step"), [v.value for v in values]))

    def control(self, index, terminal=False):
        values = [L() for _ in range(7)]
        op = "GetCameraTerminalControl" if terminal else "GetProcessingUnitControl"
        self.call(op, index, *values)
        names = ("value", "flags", "step", "min", "max", "default", "caps")
        return dict(zip(names, [v.value for v in values]))

    def settings(self):
        return {
            "trigger": self.get("TriggerMode"),
            "frequency": self.get("TriggerFrequency"),
            "exposure": self.control(4, True),
            "shutter_us": self.get("SensorShutter"),
            "sensor_gain": self.gain(),
            "uvc_gain": self.control(9),
            "flip": self.get("SensorMirrorFlip"),
        }

    @contextmanager
    def manual(self, shutter_us, gain):
        """Use sensor microseconds and the UVC gain scale. Restore even on errors."""
        exposure, uv = self.control(4, True), self.control(9)
        shutter = self.get("SensorShutter")
        if not (1 <= shutter_us <= 8333 and uv["min"] <= gain <= uv["max"]):
            raise ValueError("Check shutter (1..8333 us) and UVC gain range")
        with ExitStack() as restore:
            restore.callback(
                self.call, "SetCameraTerminalControl", 4, exposure["value"], exposure["flags"]
            )
            self.call("SetCameraTerminalControl", 4, exposure["value"], 2)
            if self.control(4, True)["flags"] != 2:
                raise RuntimeError("Camera did not enter manual exposure")
            restore.callback(self.set_checked, "SensorShutter", shutter)
            restore.callback(self.call, "SetProcessingUnitControl", 9, uv["value"], uv["flags"])
            self.set_checked("SensorShutter", shutter_us)
            self.call("SetProcessingUnitControl", 9, gain, 2)
            if self.control(9)["value"] != gain:
                raise RuntimeError("UVC gain readback mismatch")
            yield

    @contextmanager
    def stream(self, mode, trigger="free", hz=None, callback=None):
        old = self.get("TriggerMode")
        old_hz = self.get("TriggerFrequency") if hz is not None else None
        with ExitStack() as cleanup:
            self.call("DeviceVideoInit", mode)
            cleanup.callback(self.call, "DeviceVideoUnInit")
            if callback is not None:
                self.call("VideoCallBack", callback, None)
            requested = TRIGGERS[trigger]
            if requested != old or self.get("TriggerMode") != old:
                cleanup.callback(self.set_checked, "TriggerMode", old)
                self.set_checked("TriggerMode", requested)
            if hz is not None:
                if trigger != "software" or not 1 <= hz <= mode.fps:
                    raise ValueError("Software trigger frequency outside video mode range")
                cleanup.callback(self.set_checked, "TriggerFrequency", old_hz)
                self.set_checked("TriggerFrequency", hz)
            self.call("VideoStart")
            cleanup.callback(self.call, "VideoStop")
            if self.get("TriggerMode") != requested:
                raise RuntimeError("Unexpected trigger mode after VideoStart")
            yield

    def read(self, mode, timeout_ms=100):
        ptr = ct.POINTER(Frame)()
        try:
            self.call("GetFrameBuff", ct.byref(ptr), timeout_ms)
        except SdkError as exc:
            if exc.code == 0x8007:  # no buffer, normal while waiting for a trigger
                return None
            raise
        now = perf_counter_ns()
        try:
            f = ptr.contents
            if (f.fmt, f.width, f.height) != (mode.fmt, mode.width, mode.height):
                raise RuntimeError(f"Unexpected stream format {f.fmt:08X} {f.width}x{f.height}")
            if not f.addr or not 0 < f.size <= 4 * f.width * f.height:
                raise RuntimeError(f"Invalid payload size {f.size}")
            return Packet(now, f.number, f.low + (f.high << 32), f.fps, ct.string_at(f.addr, f.size))
        finally:
            self.call("FreeFrameBuff", ptr)
