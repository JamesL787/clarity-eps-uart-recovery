#!/usr/bin/env python3
"""
dump_full.py — Read the current ROM/user MAT image from the EPS via UART
boot mode and save it to disk. NO writes, NO erases.

Output filename pattern:
    eps_dump_clarity_eps_<YYYYMMDD>_<HHMMSS>.bin

Plus a sidecar SHA-256/MD5 + connection-probe JSON so the capture can be
verified later.

Usage:
    SERIAL_PORT=/dev/tty.SLAB_USBtoUART python3 dump_full.py
    # optional overrides:
    python3 dump_full.py --port /dev/tty.usbserial-XXXX
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

import serial

import protocol as proto

HERE = Path(__file__).resolve().parent

# Tag every artifact with this so the file naming is unambiguous on disk
TAG = "clarity_eps"


def parse_range(s: str) -> tuple[int, int]:
    if ":" not in s:
        raise argparse.ArgumentTypeError("expected start:end, e.g. 0:0x60000")
    start_s, end_s = s.split(":", 1)
    return int(start_s, 0), int(end_s, 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=proto.SERIALPORT)
    parser.add_argument("--target-baud", type=int, default=9600)
    parser.add_argument(
        "--input-clock-mhz",
        type=float,
        default=None,
        help="override the H'3F input clock in MHz (default: derive from inquiries)",
    )
    parser.add_argument(
        "--range",
        type=parse_range,
        default=None,
        help="override read range as start:end (default: full user mat per H'25)",
    )
    parser.add_argument(
        "--mem-area",
        type=int,
        default=1,
        help="0 = user boot mat, 1 = user mat (default)",
    )
    parser.add_argument(
        "--prefix",
        default="eps_dump",
        help="filename prefix (default: eps_dump)",
    )
    args = parser.parse_args()

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = f"{args.prefix}_{TAG}_{ts}"
    bin_path = HERE / f"{base_name}.bin"
    probe_path = HERE / f"{base_name}_probe.json"
    hash_path = HERE / f"{base_name}.hashes.txt"

    proto.log(f"[port] {args.port}")
    proto.log(f"[output] {bin_path}")
    proto.log("")
    proto.log("=== Full ROM dump (NO writes, NO erases) ===")
    proto.log("")

    try:
        with serial.Serial(args.port, proto.BAUDRATE_HANDSHAKE, timeout=5.0) as ser:
            info = proto.bring_up_for_read(
                ser,
                target_baud=args.target_baud,
                input_clock_mhz=args.input_clock_mhz,
            )

            if args.range is not None:
                start, end = args.range
                proto.log(f"[range] explicit {hex(start)} .. {hex(end)}")
            else:
                if not info["user_mats"]:
                    raise RuntimeError("EPS reported no user mats")
                m = info["user_mats"][0]
                start, end = m["start"], m["end"] + 1
                proto.log(f"[range] full user mat per H'25: {hex(start)} .. {hex(end)}")

            length = end - start
            if length <= 0:
                raise RuntimeError(f"non-positive read range: {length}")
            proto.log(f"[range] reading {length} bytes (0x{length:X})")
            proto.log("")

            data = proto.read_memory(
                ser,
                args.mem_area,
                start,
                end,
                block_size=proto.BLOCK_READ_SIZE,
                desc=f"dump {hex(start)}",
            )

    except FileNotFoundError:
        proto.log(f"ERROR: serial port {args.port} not present.")
        return 2
    except Exception as e:
        proto.log("")
        proto.log(f"FAILED: {type(e).__name__}: {e}")
        return 1

    # Save the bin
    bin_path.write_bytes(data)

    # Save the probe info alongside
    info_to_save = dict(info)
    info_to_save["erase_blocks"] = [list(b) for b in info["erase_blocks"]]
    info_to_save["dump_meta"] = {
        "timestamp": ts,
        "tag": TAG,
        "start": start,
        "end": end,
        "length": length,
        "mem_area": args.mem_area,
        "bin_path": str(bin_path),
    }
    probe_path.write_text(json.dumps(info_to_save, indent=2))

    # Hashes
    md5 = hashlib.md5(data).hexdigest()
    sha = hashlib.sha256(data).hexdigest()
    hash_path.write_text(
        f"file: {bin_path.name}\n"
        f"size: {length} (0x{length:X})\n"
        f"md5:    {md5}\n"
        f"sha256: {sha}\n"
    )

    proto.log("")
    proto.log("=== DUMP COMPLETE ===")
    proto.log(f"  bytes:  {length} (0x{length:X})")
    proto.log(f"  md5:    {md5}")
    proto.log(f"  sha256: {sha}")
    proto.log(f"  bin:    {bin_path}")
    proto.log(f"  probe:  {probe_path}")
    proto.log(f"  hashes: {hash_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
