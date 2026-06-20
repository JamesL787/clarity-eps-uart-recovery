#!/usr/bin/env python3
"""
test_connect.py — UART connectivity test for the Clarity EPS.

Runs the SH-2A boot-mode handshake and the read-only inquiries (device,
clocks, multiplication ratios, frequencies, user mat, erase block map,
keycode, status). Issues NO erase and NO write commands.

Reports everything it learned to stdout AND to a timestamped JSON file in
the same directory so we have a record across attempts.

Usage:
    SERIAL_PORT=/dev/tty.SLAB_USBtoUART python3 test_connect.py
    # or:
    python3 test_connect.py --port /dev/tty.usbserial-XXXX
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import serial

import protocol as proto

HERE = Path(__file__).resolve().parent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=proto.SERIALPORT, help="serial device path")
    parser.add_argument(
        "--target-baud",
        type=int,
        default=9600,
        help="post-handshake baudrate (default 9600; raise carefully)",
    )
    parser.add_argument(
        "--input-clock-mhz",
        type=float,
        default=None,
        help="override the H'3F input clock in MHz (default: derive from inquiries)",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="skip writing the JSON probe-result file",
    )
    args = parser.parse_args()

    proto.log(f"[port] {args.port}")
    proto.log(f"[target-baud] {args.target_baud}")
    proto.log("")
    proto.log("=== UART connectivity test (NO writes) ===")
    proto.log("")

    try:
        with serial.Serial(args.port, proto.BAUDRATE_HANDSHAKE, timeout=5.0) as ser:
            info = proto.bring_up_for_read(
                ser,
                target_baud=args.target_baud,
                input_clock_mhz=args.input_clock_mhz,
            )
    except FileNotFoundError:
        proto.log(f"ERROR: serial port {args.port} not present.")
        proto.log("Hints: check the CP2102 is plugged in and FLMD0=HIGH at RESET.")
        return 2
    except Exception as e:
        proto.log("")
        proto.log(f"FAILED: {type(e).__name__}: {e}")
        return 1

    proto.log("")
    proto.log("=== EPS responded — SUMMARY ===")
    proto.log(f"  devices:        {info['devices']}")
    proto.log(f"  clocks:         {info['clocks']}")
    proto.log(f"  multi_ratios:   {info['multi_ratios']}")
    proto.log(f"  op_freqs:       {info['op_freqs']}")
    proto.log(f"  boot_mat:       0x{info['boot_mat']}")
    proto.log(f"  user_mats:")
    for m in info["user_mats"]:
        proto.log(f"      0x{m['start']:08X} .. 0x{m['end']:08X}")
    proto.log(f"  erase blocks:   {len(info['erase_blocks'])}")
    proto.log(f"  status:         0x{info['status']}")

    if not args.no_save:
        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        out = HERE / f"connect_probe_{ts}.json"
        # erase_blocks is a list of tuples — JSON wants lists
        info_to_save = dict(info)
        info_to_save["erase_blocks"] = [list(b) for b in info["erase_blocks"]]
        out.write_text(json.dumps(info_to_save, indent=2))
        proto.log("")
        proto.log(f"[saved] {out}")

    proto.log("")
    proto.log("OK — connectivity verified. EPS is responsive in boot mode.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
