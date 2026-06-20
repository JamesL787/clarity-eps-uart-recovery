#!/usr/bin/env python3
"""
flash_user_mat.py — flash a prepared Honda Clarity EPS user-MAT image via
SH-2A UART boot mode.

This is the write-capable companion to the read-only recovery scripts.

Supported images:
  - 0x60000 bytes: full user MAT image, written starting at 0x00000000
  - 0x4C000 bytes: app-only image, written starting at 0x00004000

Safety:
  - default mode is dry-run / verification only
  - writes require explicit --yes
  - all stdout/stderr is intended to be captured by run.sh
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
import time
from pathlib import Path

import serial
from tqdm import tqdm

import protocol as proto

HERE = Path(__file__).resolve().parent
DEFAULT_VERIFY_OUT = HERE / "flash_user_mat_readback.bin"

WRITE_BLOCK_SIZE = 256


def sum16be(data: bytes) -> int:
    if len(data) % 2:
        raise ValueError("sum16be requires even-length data")
    return sum(struct.unpack_from(f">{len(data) // 2}H", data)) & 0xFFFF


def log(msg: str = "", **kwargs) -> None:
    kwargs.setdefault("flush", True)
    print(msg, **kwargs)


def load_binary(path: Path) -> bytes:
    data = path.read_bytes()
    if not data:
        raise RuntimeError(f"{path} is empty")
    return data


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
    _ = ser.read(1)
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


def send_request(ser: serial.Serial, cmd: bytes, data: bytes | None = None) -> None:
    pkt = cmd
    if data is not None:
        pkt += bytes([len(data)]) + data
        pkt += bytes([proto.get_checksum(pkt)])
    ser.write(pkt)


def handshake(ser: serial.Serial) -> None:
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    ser.write(b"\x00" * 30)
    wait_for_byte(ser, b"\x00", timeout=2.0)
    send_request(ser, b"\x55")
    wait_for_byte(ser, b"\xE6", timeout=2.0)
    log("[handshake] ok")


def device_inquiry(ser: serial.Serial) -> list[bytes]:
    send_request(ser, b"\x20")
    data = get_response(ser, b"\x30")
    count = data[0]
    devices = []
    i = 1
    for _ in range(count):
        size = data[i]
        i += 1
        devices.append(data[i : i + size])
        i += size
    log(f"[device] {len(devices)} device(s) reported: {''.join(d.hex() for d in devices)}")
    return devices


def device_select(ser: serial.Serial, device: bytes) -> None:
    send_request(ser, b"\x10", device)
    wait_for_byte(ser, b"\x06", timeout=2.0)
    log("[device] selected")


def clock_inquiry(ser: serial.Serial) -> list[int]:
    send_request(ser, b"\x21")
    data = get_response(ser, b"\x31")
    clocks = list(data)
    log(f"[clock] mode bytes: {clocks}")
    return clocks


def clock_select(ser: serial.Serial, clock: int) -> None:
    send_request(ser, b"\x11", bytes([clock]))
    wait_for_byte(ser, b"\x06", timeout=2.0)
    log(f"[clock] selected {clock}")


def multiplication_ratio_inquiry(ser: serial.Serial) -> list[list[int]]:
    send_request(ser, b"\x22")
    data = get_response(ser, b"\x32")
    count = data[0]
    ratios = []
    i = 1
    for _ in range(count):
        n = data[i]
        i += 1
        ratios.append(list(data[i : i + n]))
        i += n
    log(f"[ratios] {ratios}")
    return ratios


def operating_freq_inquiry(ser: serial.Serial) -> list[dict]:
    send_request(ser, b"\x23")
    data = get_response(ser, b"\x33")
    count = data[0]
    freqs = []
    i = 1
    for _ in range(count):
        min_mhz = struct.unpack(">H", data[i : i + 2])[0] / 100.0
        max_mhz = struct.unpack(">H", data[i + 2 : i + 4])[0] / 100.0
        freqs.append({"min_mhz": min_mhz, "max_mhz": max_mhz})
        i += 4
    log(f"[freqs] {freqs}")
    return freqs


def bitrate_select(
    ser: serial.Serial,
    baud_rate: int,
    input_freq_mhz: float,
    clock_count: int,
    ratio1: int,
    ratio2: int,
) -> None:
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
    log(f"[baud] negotiated {baud_rate} bps")


def user_boot_mat_inquiry(ser: serial.Serial) -> None:
    send_request(ser, b"\x24")
    _ = get_response(ser, b"\x34")
    log("[boot mat] ok")


def user_mat_inquiry(ser: serial.Serial) -> list[dict]:
    send_request(ser, b"\x25")
    data = get_response(ser, b"\x35")
    count = data[0]
    mats = []
    i = 1
    for _ in range(count):
        start = struct.unpack(">I", data[i : i + 4])[0]
        end = struct.unpack(">I", data[i + 4 : i + 8])[0]
        mats.append({"start": start, "end": end})
        i += 8
    for m in mats:
        log(f"[user mat] 0x{m['start']:08X} .. 0x{m['end']:08X}")
    return mats


def erasure_block_info_inquiry(ser: serial.Serial) -> list[tuple[int, int]]:
    send_request(ser, b"\x26")
    data = get_response(ser, b"\x36", size_len=2)
    count = data[0]
    blocks = []
    i = 1
    for _ in range(count):
        start = struct.unpack(">I", data[i : i + 4])[0]
        end = struct.unpack(">I", data[i + 4 : i + 8])[0]
        blocks.append((start, end))
        i += 8
    log(f"[erase blocks] {len(blocks)} entries")
    for idx, (start, end) in enumerate(blocks):
        log(f"  block {idx:2d}: 0x{start:08X} .. 0x{end:08X}  ({end - start + 1} bytes)")
    return blocks


def keycode_check(ser: serial.Serial, keycode: bytes = b"\x00" * 16) -> None:
    send_request(ser, b"\x40")
    resp = ser.read(1)
    if resp == b"\x26":
        log("[keycode] OK (or none required)")
        return
    if resp != b"\x16":
        raise RuntimeError(f"unexpected H'40 response 0x{resp.hex() if resp else 'timeout'}")
    send_request(ser, b"\x60", keycode)
    wait_for_byte(ser, b"\x26", timeout=2.0)
    log("[keycode] accepted")


def status_inquiry(ser: serial.Serial) -> int:
    send_request(ser, b"\x4F")
    data = get_response(ser, b"\x5F")
    log(f"[status] {data.hex()}")
    return data[0]


def programming_selection(ser: serial.Serial, mem_area: int) -> None:
    cmd = b"\x42" if mem_area == 0 else b"\x43"
    send_request(ser, cmd)
    wait_for_byte(ser, b"\x06", timeout=2.0)
    log(f"[program] mem_area={mem_area} selected")
    st = status_inquiry(ser)
    if st != 0x4F:
        raise RuntimeError(f"H'43 accepted but MCU status=0x{st:02X} (expected 0x4F)")


def erase_blocks_in_range(
    ser: serial.Serial,
    block_info: list[tuple[int, int]],
    write_start: int,
    write_end: int,
) -> None:
    target = [
        (idx, s, e)
        for idx, (s, e) in enumerate(block_info)
        if s <= write_end - 1 and e >= write_start
    ]
    if not target:
        raise RuntimeError("no erase blocks overlap target range")
    send_request(ser, b"\x48")
    wait_for_byte(ser, b"\x06", timeout=2.0)
    st = status_inquiry(ser)
    if st != 0x5F:
        raise RuntimeError(f"H'48 accepted but MCU status=0x{st:02X} (expected 0x5F)")
    for idx, s, e in target:
        log(f"[erase] block {idx} 0x{s:08X}..0x{e:08X}")
        send_request(ser, b"\x58", bytes([idx]))
        wait_for_byte(ser, b"\x06", timeout=60.0)
    send_request(ser, b"\x58", b"\xFF")
    wait_for_byte(ser, b"\x06", timeout=2.0)
    log("[erase] complete")


def send_program_block(ser: serial.Serial, addr: int, data: bytes) -> None:
    if len(data) != 256:
        raise ValueError(f"program block must be 256 bytes, got {len(data)}")
    req = b"\x50" + struct.pack(">I", addr) + data
    req += bytes([proto.get_checksum(req)])
    ser.write(req)
    wait_for_byte(ser, b"\x06", timeout=30.0)


def send_program_end(ser: serial.Serial) -> None:
    req = b"\x50" + struct.pack(">I", 0xFFFFFFFF)
    req += bytes([proto.get_checksum(req)])
    ser.write(req)
    wait_for_byte(ser, b"\x06", timeout=30.0)


def read_memory(ser: serial.Serial, mem_area: int, start: int, end: int) -> bytes:
    return proto.read_memory(
        ser,
        mem_area,
        start,
        end,
        block_size=WRITE_BLOCK_SIZE,
        desc=f"verify {hex(start)}",
    )


def determine_image_layout(image: bytes) -> tuple[int, int]:
    if len(image) == 0x60000:
        return 0x0000, 0x60000
    if len(image) == 0x4C000:
        return 0x4000, 0x50000
    raise RuntimeError(
        f"unsupported image length {len(image):#x}; expected 0x60000 full MAT or 0x4C000 app-only"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=proto.SERIALPORT)
    parser.add_argument(
        "--image",
        type=Path,
        required=True,
        help="prepared user-MAT image to flash (0x60000 or 0x4C000 bytes)",
    )
    parser.add_argument("--verify-out", type=Path, default=DEFAULT_VERIFY_OUT)
    parser.add_argument("--dry-run", action="store_true", help="connect and verify only; do not write")
    parser.add_argument("--no-erase", action="store_true", help="skip block erase before programming")
    parser.add_argument("--yes", action="store_true", help="required to actually erase/write")
    parser.add_argument(
        "--mem-area",
        type=int,
        default=1,
        choices=(0, 1),
        help="0 = user boot MAT, 1 = user MAT (default)",
    )
    args = parser.parse_args()

    log("=" * 72)
    log("Honda Clarity EPS UART flash")
    log(f"Image: {args.image}")
    log(f"Port:  {args.port}")
    log("=" * 72)

    image = load_binary(args.image)
    image_start, expected_end = determine_image_layout(image)
    image_end = image_start + len(image)

    # The checksum must cover the application payload, not the leading boot pad.
    app_slice = image[0x4000:0x50000] if len(image) == 0x60000 else image

    log(f"image bytes: {len(image)} (0x{len(image):X})")
    log(f"image start: 0x{image_start:08X}")
    log(f"image end:   0x{expected_end:08X}")
    log(f"md5:         {hashlib.md5(image).hexdigest()}")
    log(f"sha256:      {hashlib.sha256(image).hexdigest()}")
    log(f"app sum16BE: 0x{sum16be(app_slice):04X}")

    if not args.dry_run and not args.yes:
        raise RuntimeError("refusing to write without --yes")

    with serial.Serial(args.port, proto.BAUDRATE_HANDSHAKE, timeout=5.0) as ser:
        handshake(ser)
        devices = device_inquiry(ser)
        if not devices:
            raise RuntimeError("EPS reported no devices")
        device_select(ser, devices[0])
        clocks = clock_inquiry(ser)
        clock_select(ser, clocks[0])
        multi_ratios = multiplication_ratio_inquiry(ser)
        op_freqs = operating_freq_inquiry(ser)
        ratio1 = multi_ratios[0][0]
        ratio2 = multi_ratios[1][0] if len(multi_ratios) > 1 else multi_ratios[0][0]
        input_freq_mhz = op_freqs[0]["max_mhz"] / ratio1
        if len(op_freqs) > 1:
            other = op_freqs[1]["max_mhz"] / ratio2
            if abs(input_freq_mhz - other) > 0.1:
                log(
                    f"[freq] clock base mismatch: {input_freq_mhz:.3f} vs {other:.3f} MHz "
                    f"— using {input_freq_mhz:.3f}"
                )
        bitrate_select(ser, 9600, input_freq_mhz, len(multi_ratios), ratio1, ratio2)
        user_boot_mat_inquiry(ser)
        user_mat = user_mat_inquiry(ser)
        block_info = erasure_block_info_inquiry(ser)
        keycode_check(ser, b"\x00" * 16)
        status_inquiry(ser)

        if len(user_mat) != 1:
            raise RuntimeError(f"expected one user MAT entry, got {len(user_mat)}")
        mat_start = user_mat[0]["start"]
        mat_end = user_mat[0]["end"]
        log(f"[range] user MAT span 0x{mat_start:08X}..0x{mat_end:08X}")

        if mat_start != image_start:
            raise RuntimeError(
                f"image start 0x{image_start:08X} does not match user MAT start 0x{mat_start:08X}"
            )
        if mat_end + 1 != image_end:
            raise RuntimeError(
                f"image end 0x{image_end:08X} does not match user MAT end 0x{mat_end + 1:08X}"
            )

        log(f"[range] flashing {len(image)} bytes (0x{len(image):X})")

        if args.dry_run:
            log("[dry-run] no erase, no write")
            verify = read_memory(ser, 1, image_start, image_end)
            args.verify_out.write_bytes(verify)
            log(f"[dry-run] readback saved to {args.verify_out}")
            return 0

        if not args.no_erase:
            erase_blocks_in_range(ser, block_info, image_start, image_end)

        programming_selection(ser, args.mem_area)
        for offset in tqdm(range(0, len(image), WRITE_BLOCK_SIZE), desc="write", unit="blk"):
            block = image[offset : offset + WRITE_BLOCK_SIZE]
            if len(block) < WRITE_BLOCK_SIZE:
                block = block + b"\xFF" * (WRITE_BLOCK_SIZE - len(block))
            send_program_block(ser, image_start + offset, block)
        send_program_end(ser)

        verify = read_memory(ser, args.mem_area, image_start, image_end)
        args.verify_out.write_bytes(verify)
        if verify != image:
            diffs = sum(1 for a, b in zip(verify, image) if a != b)
            raise RuntimeError(f"readback mismatch after write: {diffs} byte(s) differ")

        log("[verify] write verified cleanly")
        log(f"[verify] readback saved to {args.verify_out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
