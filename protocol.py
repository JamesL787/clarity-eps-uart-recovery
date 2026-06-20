"""
SH-2A boot-mode protocol primitives for the Honda Clarity EPS (TRW-A020).

Pulled out of flash_stock_from_dump.py so we can share between the
connectivity test and the dump script without duplicating bytes.

NOTE: this module performs NO WRITES. Only read-side commands are exported
publicly; if you add a write command, mark it clearly and gate it behind
an explicit --danger flag in the caller.
"""

from __future__ import annotations

import os
import struct
import sys
import time
from pathlib import Path

import serial
from tqdm import tqdm

# Default serial port — CP2102 USB-to-UART under SiLabs driver
SERIALPORT = os.getenv("SERIAL_PORT", "/dev/tty.SLAB_USBtoUART")
BAUDRATE_HANDSHAKE = 9600
BLOCK_READ_SIZE = 0x100  # 256 bytes per H'52 read


def log(msg: str = "", **kwargs) -> None:
    kwargs.setdefault("flush", True)
    print(msg, **kwargs)


def get_checksum(data: bytes) -> int:
    return (-sum(data)) & 0xFF


def send_request(ser: serial.Serial, cmd: bytes, data: bytes | None = None) -> None:
    pkt = cmd
    if data is not None:
        pkt += bytes([len(data)]) + data
        pkt += bytes([get_checksum(pkt)])
    ser.write(pkt)


def get_response(
    ser: serial.Serial,
    expected_cmd: bytes,
    no_data: bool = False,
    size_len: int = 1,
) -> bytes | None:
    hdr = ser.read(1)
    if not hdr:
        raise TimeoutError(f"timeout waiting for response 0x{expected_cmd.hex()}")
    if hdr != expected_cmd:
        # SH-2A boot-mode error code map
        err_map = {
            b"\x90": "H'90 command error",
            b"\x91": "H'91 command error",
            b"\xBF": "H'BF bitrate error",
            b"\xD0": "H'D0 programming error",
            b"\xD2": "H'D2 memory read error",
            b"\xD8": "H'D8 erase error",
            b"\xE0": "H'E0 keycode error",
        }
        if hdr in err_map:
            extra = ser.read(1)
            code = extra.hex() if extra else "??"
            raise RuntimeError(f"{err_map[hdr]} (sub-code 0x{code})")
        raise RuntimeError(
            f"bad response 0x{hdr.hex()} (expected 0x{expected_cmd.hex()})"
        )
    if no_data:
        return hdr

    sz_bytes = ser.read(size_len)
    if len(sz_bytes) < size_len:
        raise TimeoutError("timeout reading size field")
    if size_len == 1:
        sz = sz_bytes[0]
    elif size_len == 2:
        sz = struct.unpack(">H", sz_bytes)[0]
    else:
        sz = struct.unpack(">I", sz_bytes)[0]
    data = bytearray()
    deadline = time.time() + max(ser.timeout or 0.0, 1.0)
    while len(data) < sz and time.time() < deadline:
        chunk = ser.read(sz - len(data))
        if chunk:
            data.extend(chunk)
    if len(data) < sz:
        raise TimeoutError(f"short response: got {len(data)}, expected {sz}")
    _ = ser.read(1)  # checksum byte (we don't validate)
    return bytes(data)


def wait_for_byte(ser: serial.Serial, expected: bytes, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        b = ser.read(1)
        if b == expected:
            return
        if b == b"\xBF":
            err = ser.read(1)
            raise RuntimeError(f"got H'BF, code=0x{err.hex() if err else '??'}")
        if b == b"\xD0":
            err = ser.read(1)
            raise RuntimeError(f"got H'D0, code=0x{err.hex() if err else '??'}")
    raise TimeoutError(f"timeout waiting for 0x{expected.hex()}")


# ── handshake ────────────────────────────────────────────────────────────────

def handshake(ser: serial.Serial) -> None:
    """SH-2A boot-mode handshake. Pulses 30 × 0x00, expects 0x00 back, then
    sends 0x55 and expects 0xE6. Must be at BAUDRATE_HANDSHAKE (9600)."""
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    ser.write(b"\x00" * 30)
    wait_for_byte(ser, b"\x00", timeout=2.0)
    send_request(ser, b"\x55")
    wait_for_byte(ser, b"\xE6", timeout=2.0)
    log("[handshake] ok")


# ── inquiries (read-only) ────────────────────────────────────────────────────

def device_inquiry(ser: serial.Serial) -> list[bytes]:
    send_request(ser, b"\x20")
    data = get_response(ser, b"\x30")
    count = data[0]
    devices = []
    i = 1
    for _ in range(count):
        size = data[i]
        i += 1
        devices.append(data[i:i + size])
        i += size
    return devices


def device_select(ser: serial.Serial, device: bytes) -> None:
    send_request(ser, b"\x10", device)
    wait_for_byte(ser, b"\x06", timeout=2.0)


def clock_inquiry(ser: serial.Serial) -> list[int]:
    send_request(ser, b"\x21")
    data = get_response(ser, b"\x31")
    return list(data)


def clock_select(ser: serial.Serial, clock: int) -> None:
    send_request(ser, b"\x11", bytes([clock]))
    wait_for_byte(ser, b"\x06", timeout=2.0)


def multiplication_ratio_inquiry(ser: serial.Serial) -> list[list[int]]:
    send_request(ser, b"\x22")
    data = get_response(ser, b"\x32")
    count = data[0]
    ratios = []
    i = 1
    for _ in range(count):
        n = data[i]
        i += 1
        ratios.append(list(data[i:i + n]))
        i += n
    return ratios


def operating_freq_inquiry(ser: serial.Serial) -> list[dict]:
    send_request(ser, b"\x23")
    data = get_response(ser, b"\x33")
    count = data[0]
    freqs = []
    i = 1
    for _ in range(count):
        min_mhz = struct.unpack(">H", data[i:i + 2])[0] / 100.0
        max_mhz = struct.unpack(">H", data[i + 2:i + 4])[0] / 100.0
        freqs.append({"min_mhz": min_mhz, "max_mhz": max_mhz})
        i += 4
    return freqs


def bitrate_select(
    ser: serial.Serial,
    baud_rate: int,
    input_freq_mhz: float,
    clock_count: int,
    ratio1: int,
    ratio2: int,
) -> None:
    """H'3F 7-byte payload — must match what the live Clarity tooling uses."""
    baud_100 = baud_rate // 100
    freq_100 = int(round(input_freq_mhz * 100))
    payload = (
        struct.pack(">H", baud_100)
        + struct.pack(">H", freq_100)
        + bytes([clock_count, ratio1, ratio2])
    )
    send_request(ser, b"\x3F", payload)
    wait_for_byte(ser, b"\x06", timeout=5.0)
    time.sleep(max(0.01, 3.0 / baud_rate))
    ser.baudrate = baud_rate
    ser.reset_input_buffer()
    ser.write(b"\x06")
    wait_for_byte(ser, b"\x06", timeout=5.0)


def derive_input_clock_mhz(
    op_freqs: list[dict],
    multi_ratios: list[list[int]],
) -> float:
    """Derive the H'3F input clock from the reported operating-frequency range.

    The boot ROM reports operating frequency as input_clock × multiplier.
    The recovery workspace's earlier working scripts used the top end of the
    reported operating range divided by the selected multiplier, which matches
    the board's 10 MHz input clock on the Clarity EPS we've been probing.
    """
    if not op_freqs or not multi_ratios:
        return 10.0

    ratio1 = multi_ratios[0][0]
    input_freq_mhz = op_freqs[0]["max_mhz"] / ratio1

    if len(op_freqs) > 1 and len(multi_ratios) > 1:
        ratio2 = multi_ratios[1][0]
        other = op_freqs[1]["max_mhz"] / ratio2
        if abs(input_freq_mhz - other) > 0.1:
            log(
                f"[freq] clock base mismatch: {input_freq_mhz:.3f} vs {other:.3f} MHz "
                f"— using {input_freq_mhz:.3f}"
            )

    return input_freq_mhz


def user_boot_mat_inquiry(ser: serial.Serial) -> bytes:
    send_request(ser, b"\x24")
    return get_response(ser, b"\x34")


def user_mat_inquiry(ser: serial.Serial) -> list[dict]:
    send_request(ser, b"\x25")
    data = get_response(ser, b"\x35")
    count = data[0]
    mats = []
    i = 1
    for _ in range(count):
        start = struct.unpack(">I", data[i:i + 4])[0]
        end = struct.unpack(">I", data[i + 4:i + 8])[0]
        mats.append({"start": start, "end": end})
        i += 8
    return mats


def erasure_block_info_inquiry(ser: serial.Serial) -> list[tuple[int, int]]:
    send_request(ser, b"\x26")
    data = get_response(ser, b"\x36", size_len=2)
    count = data[0]
    blocks = []
    i = 1
    for _ in range(count):
        start = struct.unpack(">I", data[i:i + 4])[0]
        end = struct.unpack(">I", data[i + 4:i + 8])[0]
        blocks.append((start, end))
        i += 8
    return blocks


def keycode_check(ser: serial.Serial, keycode: bytes = b"\x00" * 16) -> None:
    send_request(ser, b"\x40")
    resp = ser.read(1)
    if resp == b"\x26":
        return
    if resp != b"\x16":
        raise RuntimeError(
            f"unexpected H'40 response 0x{resp.hex() if resp else 'timeout'}"
        )
    send_request(ser, b"\x60", keycode)
    wait_for_byte(ser, b"\x26", timeout=2.0)


def status_inquiry(ser: serial.Serial) -> bytes:
    send_request(ser, b"\x4F")
    return get_response(ser, b"\x5F")


# ── memory read ──────────────────────────────────────────────────────────────

def read_memory(
    ser: serial.Serial,
    mem_area: int,
    start: int,
    end: int,
    block_size: int = BLOCK_READ_SIZE,
    desc: str = "read",
) -> bytes:
    """Read [start, end) from mem_area (0=user boot mat, 1=user mat).
    No writes are issued."""
    out = bytearray()
    saved_timeout = ser.timeout
    ser.timeout = 10.0
    try:
        rng = range(start, end, block_size)
        for addr in tqdm(rng, desc=desc, unit="blk"):
            count = min(block_size, end - addr)
            payload = bytes([mem_area]) + struct.pack(">I", addr) + struct.pack(">I", count)
            resp = None
            for attempt in range(3):
                send_request(ser, b"\x52", payload)
                try:
                    resp = get_response(ser, b"\x52", size_len=4)
                    break
                except (TimeoutError, ValueError, RuntimeError) as exc:
                    msg = str(exc)
                    retriable = (
                        "bad response 0x" in msg
                        or "timeout" in msg.lower()
                        or "short response" in msg.lower()
                    )
                    if not retriable or attempt >= 2:
                        raise
                    log(
                        f"[read] glitch at 0x{addr:08X}, retry {attempt + 1}/2 — draining RX"
                    )
                    ser.timeout = 0.2
                    while ser.read(256):
                        pass
                    ser.timeout = 10.0
            if len(resp) != count:
                raise RuntimeError(
                    f"short read at 0x{addr:08X}: got {len(resp)}, expected {count}"
                )
            out.extend(resp)
    finally:
        ser.timeout = saved_timeout
    return bytes(out)


# ── high-level: full bring-up to read-mode ───────────────────────────────────

def bring_up_for_read(
    ser: serial.Serial,
    target_baud: int = 9600,
    input_clock_mhz: float | None = None,
) -> dict:
    """Take the EPS through the boot-mode handshake + inquiries needed before
    any read or erase. Returns a dict of everything the EPS reported.

    Does NOT touch any erase or program commands.
    """
    handshake(ser)

    devices = device_inquiry(ser)
    log(f"[device] {len(devices)} device(s) reported: " + ", ".join(d.hex() for d in devices))
    if not devices:
        raise RuntimeError("no devices reported by H'20")
    device_select(ser, devices[0])

    clocks = clock_inquiry(ser)
    log(f"[clock] mode bytes: {clocks}")
    if not clocks:
        raise RuntimeError("no clock modes reported by H'21")
    clock_select(ser, clocks[0])

    multi_ratios = multiplication_ratio_inquiry(ser)
    log(f"[ratios] {multi_ratios}")
    op_freqs = operating_freq_inquiry(ser)
    log(f"[freqs] {op_freqs}")

    if multi_ratios:
        ratio1 = multi_ratios[0][0]
        ratio2 = multi_ratios[1][0] if len(multi_ratios) >= 2 else 0
    else:
        ratio1 = ratio2 = 0
    input_freq_mhz = (
        input_clock_mhz
        if input_clock_mhz is not None
        else derive_input_clock_mhz(op_freqs, multi_ratios)
    )
    log(f"[freq] input clock for H'3F: {input_freq_mhz:.3f} MHz")

    bitrate_select(ser, target_baud, input_freq_mhz, len(multi_ratios), ratio1, ratio2)
    log(f"[baud] negotiated {target_baud} bps")

    boot = user_boot_mat_inquiry(ser)
    log(f"[boot mat] {boot.hex()}")
    user_mats = user_mat_inquiry(ser)
    for m in user_mats:
        log(f"[user mat] 0x{m['start']:08X} .. 0x{m['end']:08X}")
    block_info = erasure_block_info_inquiry(ser)
    log(f"[erase blocks] {len(block_info)} entries")
    for idx, (s, e) in enumerate(block_info):
        log(f"  block {idx:>2}: 0x{s:08X} .. 0x{e:08X}  ({e - s + 1} bytes)")

    keycode_check(ser)
    log("[keycode] OK (or none required)")

    status = status_inquiry(ser)
    log(f"[status] {status.hex()}")

    return {
        "devices": [d.hex() for d in devices],
        "clocks": clocks,
        "multi_ratios": multi_ratios,
        "op_freqs": op_freqs,
        "boot_mat": boot.hex(),
        "user_mats": user_mats,
        "erase_blocks": block_info,
        "status": status.hex(),
    }
