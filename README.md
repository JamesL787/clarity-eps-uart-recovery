# EPS UART Recovery

Read-only UART recovery helpers plus one explicit flash script for SH-2A-based Honda Clarity EPS units.

## What's in here

- `protocol.py` - low-level boot-mode protocol helpers shared by the scripts
- `test_connect.py` - boot handshake plus read-only inquiries
- `dump_full.py` - dump the current user MAT to a `.bin` file plus hash/probe sidecars
- `flash_user_mat.py` - flash a prepared user-MAT image with verification
- `run.sh` - wrapper that captures logs and marks each run `PASS` or `FAIL`

## Requirements

- Python 3
- `pyserial`
- `tqdm`

Install the Python dependencies with:

```bash
python3 -m pip install -r requirements.txt
```

## Hardware

- CP2102 or similar USB-to-TTL adapter
- 3.3 V logic
- `FLMD0` held high at reset so the LSI starts in boot mode
- TX, RX, GND, and power wired correctly

## Typical flow

Run everything through `run.sh` so the full stdout/stderr log is saved.

1. Confirm the boot handshake and the chip-reported layout:

```bash
SERIAL_PORT=/dev/tty.SLAB_USBtoUART ./run.sh test_connect.py
```

2. Dump the current ROM/user MAT:

```bash
./run.sh dump_full.py
```

3. Flash a prepared image:

```bash
./run.sh flash_user_mat.py --image /path/to/prepared_image.bin --yes
```

Use `--dry-run` first if you want the flash script to connect and verify layout without writing.

## Notes

- This repo intentionally excludes blank-check helpers and erase-only tooling.
- The default serial port is `/dev/tty.SLAB_USBtoUART`; override with `SERIAL_PORT=...` or `--port`.
- Output files and logs are ignored by git so the repo stays clean.

## References

- Upstream protocol reference: [gregjhogan/renesas-bootmode](https://github.com/gregjhogan/renesas-bootmode)
- SH-2A implementation used as a guide: [sh-2a.py](https://github.com/gregjhogan/renesas-bootmode/blob/master/sh-2a.py)
- Wiring/reference PDF linked from that repo: [Renesas Flash Programmer Sample Circuit for Programming by Using a PC's Serial Port](https://www.renesas.com/us/en/doc/products/tool/doc/001/r20ut0857ej0300_rfpsplcrct.pdf)
