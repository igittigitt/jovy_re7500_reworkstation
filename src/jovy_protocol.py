"""Jovy Systems RE-7500 serial/USB protocol driver.

Implements the binary frame protocol extracted from Jovy RE-7500 Control Room
v3.06 over standard Windows COM ports (FTDI FT232R at 115200 8N1).
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import serial
import serial.tools.list_ports

# Heater and machine mode constants matching firmware protocol bytes
LH_OFF = 1
LH_PREHEAT = 2
LH_REFLOW = 3
LH_FAST_REFLOW = 4

UH_OFF = 1
UH_REFLOW = 2
UH_FAST_REFLOW = 3

MODE_NORMAL = 1
MODE_PARK = 2

LH_NAMES = {
    LH_OFF: "OFF",
    LH_PREHEAT: "PREHEAT",
    LH_REFLOW: "REFLOW",
    LH_FAST_REFLOW: "FAST REFLOW",
}

UH_NAMES = {
    UH_OFF: "OFF",
    UH_REFLOW: "REFLOW",
    UH_FAST_REFLOW: "FAST REFLOW",
}

MODE_NAMES = {
    MODE_NORMAL: "NORMAL",
    MODE_PARK: "PARK",
}

# Key emulation IDs (ClassSpecial.GetKey)
KEY_UH_UP = 1
KEY_UH_DOWN = 2
KEY_LH_UP = 3
KEY_LH_DOWN = 4
KEY_CANCEL = 5
KEY_COOL_FAN = 6
KEY_BUZZER = 7
KEY_INTERNAL_FAN_ON = 8
KEY_INTERNAL_FAN_OFF = 9


@dataclass
class JovyStatus:
    """Decoded 10-byte status response from Jovy RE-7500."""

    temp_c: Optional[int]
    raw_temp: int
    lh_status: int
    uh_status: int
    machine_mode: int
    fan_on: bool
    timestamp: float

    @property
    def lh_name(self) -> str:
        return LH_NAMES.get(self.lh_status, f"UNK({self.lh_status})")

    @property
    def uh_name(self) -> str:
        return UH_NAMES.get(self.uh_status, f"UNK({self.uh_status})")

    @property
    def mode_name(self) -> str:
        return MODE_NAMES.get(self.machine_mode, f"UNK({self.machine_mode})")


def build_frame(payload: bytes) -> bytes:
    """Build a Jovy protocol frame: [0xAA, checksum, length, *payload]."""
    length = len(payload)
    checksum = (length + sum(payload)) & 0xFF
    return bytes([0xAA, checksum, length]) + payload


def parse_status_packet(data: bytes) -> JovyStatus:
    """Parse the 10-byte response of AA 02 01 01."""
    if len(data) != 10:
        raise ValueError(f"Expected 10 status bytes, got {len(data)}: {data.hex(' ')}")
    if data[0] != 0x55 or data[2] != 0x07 or data[3] != 0x01:
        raise ValueError(f"Invalid status header: {data.hex(' ')}")

    raw_temp = data[4] + (data[5] * 256)
    temp_c = None if raw_temp > 64000 else raw_temp

    return JovyStatus(
        temp_c=temp_c,
        raw_temp=raw_temp,
        lh_status=data[6],
        uh_status=data[7],
        machine_mode=data[8],
        fan_on=(data[9] == 1),
        timestamp=time.time(),
    )


def list_serial_ports() -> list[tuple[str, str]]:
    """Return list of (port_device, description) sorted by port name."""
    ports = serial.tools.list_ports.comports()
    return sorted(
        [(p.device, p.description or p.device) for p in ports],
        key=lambda item: item[0],
    )


def probe_port(
    port_name: str,
    timeout: float = 0.35,
    retries: int = 2,
    log_cb: Optional[Callable[[str], None]] = None,
) -> Optional[JovyStatus]:
    """Send status ping AA 02 01 01 to a COM port and return JovyStatus if valid."""
    ser: Optional[serial.Serial] = None
    try:
        ser = serial.Serial(
            port=port_name,
            baudrate=115200,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=timeout,
            write_timeout=timeout,
        )
        time.sleep(0.03)
        frame = build_frame(b"\x01")
        for attempt in range(retries):
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            ser.write(frame)
            ser.flush()
            resp = ser.read(10)
            if len(resp) == 10 and resp[0] == 0x55 and resp[2] == 0x07 and resp[3] == 0x01:
                return parse_status_packet(resp)
            if attempt + 1 < retries:
                time.sleep(0.05)
        return None
    except (serial.SerialException, OSError, ValueError) as exc:
        if log_cb and "PermissionError" in str(exc):
            log_cb(f"{port_name} belegt (Zugriff verweigert – evtl. anderes Programm offen).")
        return None
    finally:
        if ser is not None and ser.is_open:
            try:
                ser.close()
            except OSError:
                pass


def auto_detect_jovy_port(
    preferred_port: Optional[str] = None,
    log_cb: Optional[Callable[[str], None]] = None,
) -> Optional[str]:
    """Scan all COM ports (preferred & FTDI first) and return the first responding Jovy RE-7500 port."""
    ports = list(serial.tools.list_ports.comports())
    ports.sort(
        key=lambda p: (
            0 if (preferred_port and p.device == preferred_port) else 1,
            0 if p.vid == 0x0403 else 1,
            p.device,
        )
    )
    for p in ports:
        if probe_port(p.device, log_cb=log_cb) is not None:
            return p.device
    return None


class JovyStation:
    """Thread-safe interface to a connected Jovy RE-7500 station."""

    def __init__(self, log_cb: Optional[Callable[[str], None]] = None) -> None:
        self._lock = threading.RLock()
        self._ser: Optional[serial.Serial] = None
        self._port_name: Optional[str] = None
        self._log_cb = log_cb
        self.last_status: Optional[JovyStatus] = None

    def _log(self, msg: str) -> None:
        if self._log_cb:
            self._log_cb(msg)

    @property
    def is_connected(self) -> bool:
        with self._lock:
            return self._ser is not None and self._ser.is_open

    @property
    def port_name(self) -> Optional[str]:
        return self._port_name

    def connect(self, port_name: str) -> JovyStatus:
        """Open COM port and verify communication with a status read."""
        with self._lock:
            self.disconnect()
            ser = serial.Serial(
                port=port_name,
                baudrate=115200,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=0.35,
                write_timeout=0.35,
            )
            self._ser = ser
            self._port_name = port_name
            try:
                status = self.read_status()
                self._log(f"Verbunden mit Jovy RE-7500 an {port_name}")
                return status
            except Exception:
                self.disconnect()
                raise

    def disconnect(self) -> None:
        with self._lock:
            if self._ser is not None:
                try:
                    if self._ser.is_open:
                        self._ser.close()
                except OSError:
                    pass
                self._ser = None
            self._port_name = None

    def _transact(self, frame: bytes, expected_rx: int, retries: int = 2) -> bytes:
        """Send a frame and read exact expected_rx bytes with retry."""
        with self._lock:
            if self._ser is None or not self._ser.is_open:
                raise ConnectionError("Nicht mit der Jovy RE-7500 verbunden.")

            last_err: Optional[Exception] = None
            for attempt in range(retries + 1):
                try:
                    self._ser.reset_input_buffer()
                    self._ser.write(frame)
                    self._ser.flush()
                    data = self._ser.read(expected_rx)
                    if len(data) == expected_rx:
                        return data
                    last_err = TimeoutError(
                        f"Erwartet {expected_rx} Bytes, erhalten {len(data)} Bytes"
                    )
                except (serial.SerialException, OSError) as exc:
                    last_err = exc
                if attempt < retries:
                    time.sleep(0.05)

            raise ConnectionError(f"USB/COM-Kommunikationsfehler: {last_err}")

    def read_status(self) -> JovyStatus:
        """Poll live status and thermocouple temperature (AA 02 01 01)."""
        raw = self._transact(build_frame(b"\x01"), expected_rx=10, retries=2)
        status = parse_status_packet(raw)
        self.last_status = status
        return status

    def send_key(self, key_id: int) -> bytes:
        """Emulate a key/command (0xF0 + key_id) and return 4-byte ACK."""
        cmd = (0xF0 + key_id) & 0xFF
        return self._transact(build_frame(bytes([cmd])), expected_rx=4, retries=2)

    def uh_up(self) -> bytes:
        return self.send_key(KEY_UH_UP)

    def uh_down(self) -> bytes:
        return self.send_key(KEY_UH_DOWN)

    def lh_up(self) -> bytes:
        return self.send_key(KEY_LH_UP)

    def lh_down(self) -> bytes:
        return self.send_key(KEY_LH_DOWN)

    def cancel_process(self) -> bytes:
        return self.send_key(KEY_CANCEL)

    def toggle_cool_fan(self) -> bytes:
        return self.send_key(KEY_COOL_FAN)

    def buzzer(self) -> bytes:
        return self.send_key(KEY_BUZZER)

    def run_internal_fan(self) -> bytes:
        return self.send_key(KEY_INTERNAL_FAN_ON)

    def stop_internal_fan(self) -> bytes:
        return self.send_key(KEY_INTERNAL_FAN_OFF)

    def set_lh_level(self, target_level: int) -> JovyStatus:
        """Step Lower Heater to target_level (1=OFF..4=FAST REFLOW) with verification."""
        if target_level not in LH_NAMES:
            raise ValueError(f"Ungültige Unterhitze-Stufe: {target_level}")

        with self._lock:
            status = self.read_status()
            for _ in range(6):
                if status.lh_status == target_level:
                    return status
                if status.lh_status < target_level:
                    self.lh_up()
                else:
                    self.lh_down()
                time.sleep(0.15)
                status = self.read_status()
            return status

    def set_uh_level(self, target_level: int) -> JovyStatus:
        """Step Upper Heater to target_level (1=OFF..3=FAST REFLOW) with verification."""
        if target_level not in UH_NAMES:
            raise ValueError(f"Ungültige Oberhitze-Stufe: {target_level}")

        with self._lock:
            status = self.read_status()
            if target_level > UH_OFF and status.machine_mode != MODE_NORMAL:
                raise RuntimeError(
                    "Oberhitze kann im PARK MODE nicht eingeschaltet werden! "
                    "Bitte Heizarm über das Board schwenken (NORMAL MODE)."
                )
            for _ in range(5):
                if status.uh_status == target_level:
                    return status
                if status.uh_status < target_level:
                    self.uh_up()
                else:
                    self.uh_down()
                time.sleep(0.15)
                status = self.read_status()
            return status

    def set_fan(self, desired_on: bool) -> JovyStatus:
        """Toggle cooling fan if current state differs from desired_on (Park Mode)."""
        with self._lock:
            status = self.read_status()
            if status.fan_on != desired_on:
                self.toggle_cool_fan()
                time.sleep(0.08)
                status = self.read_status()
            return status

    def emergency_stop(self, cool_fan_if_park: bool = False) -> Optional[JovyStatus]:
        """Immediately turn OFF both heaters; optionally enable fan if in Park Mode."""
        with self._lock:
            if not self.is_connected:
                return None
            try:
                status = self.set_lh_level(LH_OFF)
                if status.machine_mode == MODE_NORMAL:
                    status = self.set_uh_level(UH_OFF)
                else:
                    # Send UH down twice as extra safety even in Park Mode
                    if status.uh_status != UH_OFF:
                        self.uh_down()
                        time.sleep(0.05)
                if cool_fan_if_park and status.machine_mode == MODE_PARK and not status.fan_on:
                    self.toggle_cool_fan()
                return self.read_status()
            except Exception as exc:
                self._log(f"Not-Aus Warnung: {exc}")
                try:
                    self.cancel_process()
                except Exception:
                    pass
                return None
