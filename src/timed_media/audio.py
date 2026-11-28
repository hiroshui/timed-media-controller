"""List and select macOS system playback devices through the public Core Audio HAL."""

import ctypes as C
import time

from pydantic import BaseModel

from .media import MediaError

SYSTEM = 1  # kAudioObjectSystemObject
UTF8 = 0x08000100  # kCFStringEncodingUTF8


def fourcc(code: str) -> int:
    return int.from_bytes(code.encode("ascii"), "big")


class Address(C.Structure):
    _fields_ = [("selector", C.c_uint32), ("scope", C.c_uint32), ("element", C.c_uint32)]

    def __init__(self, selector: str, scope: str = "glob"):
        super().__init__(fourcc(selector), fourcc(scope), 0)


class AudioDevice(BaseModel):
    id: int
    name: str


class AudioOutputs(BaseModel):
    selected: int
    devices: list[AudioDevice]


class MacAudio:
    def __init__(self):
        try:
            self.hal = C.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
            self.cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        except OSError as exc:
            raise MediaError("Mac audio outputs are unavailable.") from exc
        uint = C.c_uint32
        arguments = [uint, C.POINTER(Address), uint, C.c_void_p]
        self.hal.AudioObjectGetPropertyDataSize.argtypes = [*arguments, C.POINTER(uint)]
        self.hal.AudioObjectGetPropertyData.argtypes = [*arguments, C.POINTER(uint), C.c_void_p]
        self.hal.AudioObjectSetPropertyData.argtypes = [*arguments, uint, C.c_void_p]
        self.cf.CFStringGetCString.argtypes = [C.c_void_p, C.c_void_p, C.c_long, uint]
        self.cf.CFStringGetCString.restype = C.c_bool
        self.cf.CFRelease.argtypes = [C.c_void_p]
        self.cf.CFRelease.restype = None

    @staticmethod
    def check(result: int) -> None:
        if result:
            raise MediaError(f"macOS audio output operation failed (Core Audio status {result}).")

    def _read(self, device: int, address: Address, value) -> int:
        size = C.c_uint32(C.sizeof(value))
        self.check(
            self.hal.AudioObjectGetPropertyData(device, C.byref(address), 0, None, C.byref(size), C.byref(value))
        )
        return size.value

    def _uint(self, device: int, address: Address) -> int:
        value = C.c_uint32()
        self._read(device, address, value)
        return value.value

    def _selected(self) -> int:
        return self._uint(SYSTEM, Address("dOut"))

    def _name(self, device: int) -> str:
        reference = C.c_void_p()
        self._read(device, Address("lnam"), reference)
        if not reference:
            return f"Audio device {device}"
        try:
            buffer = C.create_string_buffer(1024)
            if self.cf.CFStringGetCString(reference, buffer, len(buffer), UTF8):
                return buffer.value.decode("utf-8")
            return f"Audio device {device}"
        finally:
            self.cf.CFRelease(reference)

    def outputs(self) -> AudioOutputs:
        address = Address("dev#")
        size = C.c_uint32()
        self.check(self.hal.AudioObjectGetPropertyDataSize(SYSTEM, C.byref(address), 0, None, C.byref(size)))
        devices = (C.c_uint32 * (size.value // C.sizeof(C.c_uint32)))()
        used = self._read(SYSTEM, address, devices) if size.value else 0
        selected = self._selected()
        outputs = []
        for device in devices[:used // C.sizeof(C.c_uint32)]:
            try:
                # kAudioDevicePropertyDeviceCanBeDefaultDevice in the output scope.
                if device == selected or self._uint(device, Address("dflt", "outp")):
                    outputs.append(AudioDevice(id=device, name=self._name(device)))
            except MediaError:
                # A device can disappear while enumerating Bluetooth or USB hardware.
                continue
        return AudioOutputs(selected=selected, devices=outputs)

    def select(self, device: int) -> AudioOutputs:
        outputs = self.outputs()
        if not any(item.id == device for item in outputs.devices):
            raise MediaError("That output is unavailable. Refresh devices after connecting it to the Mac.")
        if outputs.selected != device:
            value = C.c_uint32(device)
            self.check(self.hal.AudioObjectSetPropertyData(
                SYSTEM, C.byref(Address("dOut")), 0, None, C.sizeof(value), C.byref(value),
            ))
            deadline = time.monotonic() + 2
            while self._selected() != device:
                if time.monotonic() >= deadline:
                    raise MediaError("macOS did not confirm the output change.")
                time.sleep(0.075)
        return self.outputs()


class MockAudio:
    def __init__(self):
        self.selected = 1

    def outputs(self) -> AudioOutputs:
        return AudioOutputs(
            selected=self.selected,
            devices=[AudioDevice(id=1, name="Demo Mac speakers"), AudioDevice(id=2, name="Demo USB output")],
        )

    def select(self, device: int) -> AudioOutputs:
        if device not in {1, 2}:
            raise MediaError("That demo output is unavailable.")
        self.selected = device
        return self.outputs()
