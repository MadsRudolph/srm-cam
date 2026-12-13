"""Find the Spirit on USB and send a job.

The laser enumerates as a plain USB printer (class 7/1/2), vendor 0f0b,
product 8101, name "GCC USB-PRINTER"/"GCC EXPLORER". Linux's usblp driver
gives it /dev/usb/lpN, and a job is just the bytes written there.
"""
from __future__ import annotations

import glob
import os
import threading
from pathlib import Path

GCC_VID = "0f0b"
UDEV_RULE = (
    "# GCC LaserPro (Spirit): let the logged-in user write jobs to it\n"
    f'SUBSYSTEM=="usbmisc", KERNEL=="lp[0-9]*", ATTRS{{idVendor}}=="{GCC_VID}", TAG+="uaccess"\n'
    f'SUBSYSTEM=="usb", ENV{{DEVTYPE}}=="usb_device", ATTR{{idVendor}}=="{GCC_VID}", TAG+="uaccess"\n'
)
UDEV_PATH = "/etc/udev/rules.d/70-gcc-spirit.rules"


def find_lasers() -> list[dict]:
    found = []
    for lp in sorted(glob.glob("/sys/class/usbmisc/lp*")):
        dev = Path(os.path.realpath(lp))
        # .../<usbdev>/<usbdev>:1.0/usbmisc/lpN -> usb device is three levels up
        usb = dev.parent.parent.parent
        try:
            vid = (usb / "idVendor").read_text().strip()
            pid = (usb / "idProduct").read_text().strip()
        except OSError:
            continue
        info = {"node": f"/dev/usb/{dev.name}", "vid": vid, "pid": pid,
                "maker": _read(usb / "manufacturer"), "product": _read(usb / "product")}
        info["is_gcc"] = vid == GCC_VID or "GCC" in info["maker"].upper()
        found.append(info)
    return found


def _read(p: Path) -> str:
    try:
        return p.read_text().strip()
    except OSError:
        return ""


def default_node() -> str:
    gcc = [l for l in find_lasers() if l["is_gcc"]]
    if not gcc:
        raise RuntimeError(
            "no GCC laser found. Is the USB cable in and the laser switched on?\n"
            "  (check: `spirit status`, `lsusb | grep -i 0f0b`)")
    if len(gcc) > 1:
        raise RuntimeError(f"several GCC lasers found: {[l['node'] for l in gcc]}; pick one with --device")
    return gcc[0]["node"]


# one writer at a time: a status question must never land inside a job's bytes
LOCK = threading.Lock()


def send(job: bytes, node: str) -> None:
    with LOCK:
        _send(job, node)


def _send(job: bytes, node: str) -> None:
    try:
        fd = os.open(node, os.O_WRONLY)
    except PermissionError:
        raise RuntimeError(
            f"no permission to write {node}. Run once:  spirit setup-usb  "
            "(installs a udev rule, asks for sudo), then re-plug the laser.") from None
    try:
        # SmartCONTROL ends any half-received job before each new one
        os.write(fd, b"\x1b%1A\x1bE\x1b%-12345X")
        view = memoryview(job)
        while view:
            n = os.write(fd, view[:4096])
            view = view[n:]
    finally:
        os.close(fd)


# Status question GCC SmartCONTROL asks before every job (recorded 2026-12-13);
# the laser answers 28 bytes on the job channel within a few ms. The last 4
# bytes of both look like a checksum (not a standard CRC32), so only this exact
# message is sent: never made-up variants.
STATUS_QUERY = bytes.fromhex("1a246932520d000000003252000000117654c0")


def read_status(node: str, timeout: float = 1.0, wait: bool = True) -> bytes | None:
    """Ask the laser for its status. wait=False: give up at once (None) if a job is being sent."""
    if not LOCK.acquire(blocking=wait):
        return None
    try:
        return _read_status(node, timeout)
    finally:
        LOCK.release()


def parse_status(st: bytes | None) -> dict | None:
    """Head position from a status answer (decoded 2026-12-13 by jogging from the panel):
    bytes 15-18 X and 19-22 Y (from the FRONT), big-endian signed, 120 units per mm;
    byte 14 bit 4 = moving. Returned in our frame: mm from the back-left 0 point."""
    if not st or len(st) < 28 or st[3:7] != b"HAAS":
        return None
    x = int.from_bytes(st[15:19], "big", signed=True) / 120
    y = int.from_bytes(st[19:23], "big", signed=True) / 120
    return {"x": x, "y": BED_DEPTH_MM - y, "moving": bool(st[14] & 0x10), "raw": st}


BED_DEPTH_MM = 460.0


def _read_status(node: str, timeout: float, query: bytes = STATUS_QUERY) -> bytes | None:
    import select
    fd = os.open(node, os.O_RDWR)
    try:
        os.write(fd, query)
        r, _, _ = select.select([fd], [], [], timeout)
        return os.read(fd, 1024) if r else None
    finally:
        os.close(fd)


def gcc_crc(data: bytes) -> int:
    """GCC's checksum (cracked 2026-12-13 from 62 status answers): CRC-32 with
    poly 0xEDB88320 run MSB-first (the reflected constant in the non-reflected
    algorithm, hence the 5 zero low bits), init 0xFFFFFFFF, no final xor."""
    c = 0xFFFFFFFF
    for b in data:
        c ^= b << 24
        for _ in range(8):
            c = ((c << 1) ^ 0xEDB88320) & 0xFFFFFFFF if c & 0x80000000 else (c << 1) & 0xFFFFFFFF
    return c


SILENCING = {"Q", "R", "S"}   # each made the laser go silent until power-cycled


def build_inquiry(reg: str, value: int = 0) -> bytes:
    """ESC-like 0x1A '$' 'i' <reg> 'R' + [13][value u32][reg 'R'][0 0 0][crc of the bracketed part].

    Known (2026-12-13, firmware 03.09-04): 0 and 2 = status/position (28 B),
    F = ASCII machine + firmware id. X = ASCII machine settings (97 B, see
    machine_settings). Q, R and S = the laser STOPS ANSWERING until it is
    power-cycled (5R 0/1, a reset and up to 2 KB of padding don't undo it), so
    they are refused here. 1, 3-9, A-E, G-P, T-W, Y, Z, a-z: no answer, no
    visible effect. 0 answers only with value 0; 2 echoes the value in bytes 7-10;
    F and X ignore the value."""
    if reg in SILENCING:
        raise ValueError(f"$i{reg}R makes the laser stop answering until power-cycled")
    r = reg.encode("ascii")
    body = bytes([13]) + value.to_bytes(4, "big") + r + b"R" + b"\0\0\0"
    return b"\x1a$i" + r + b"R" + body + gcc_crc(body).to_bytes(4, "big")


def machine_settings(node: str, timeout: float = 1.0) -> list[str] | None:
    """$iXR: the machine's settings line, comma-separated, e.g. (DTU, 2026-12-13)
    'H1.0,03.09-04,25,500,500,0,400,200,YES  , Common USB,0,0,10000,
    Right:0.0 mm,Up   :0.0 mm,Quality,'. Field meanings are guesses: format
    version, firmware, tube watts?, ..., interface, red-dot/origin offsets,
    engrave mode. Fields are returned stripped, the trailing empty one dropped."""
    import select
    import time
    for _ in range(40):
        try:
            with LOCK:
                fd = os.open(node, os.O_RDWR)
                try:
                    os.write(fd, build_inquiry("X"))
                    out = b""
                    while True:
                        r, _, _ = select.select([fd], [], [], timeout if not out else 0.3)
                        chunk = os.read(fd, 4096) if r else b""
                        if not chunk:
                            break
                        out += chunk
                finally:
                    os.close(fd)
            while (i := out.find(b"\x1b\x00\x1cHAAS")) >= 0:   # someone else's status answer
                out = out[:i] + out[i + 28:]
            if not out:
                return None
            return [f.strip() for f in out.decode("latin1").split(",")][:-1] if out.endswith(b",") \
                else [f.strip() for f in out.decode("latin1").split(",")]
        except OSError as e:
            if e.errno != 16:
                raise
            time.sleep(0.05)
    raise OSError(16, "laser port busy")


def answer_fits(reg: str, a: bytes) -> bool:
    """Is ``a`` the kind of answer register ``reg`` gives? Status (0, 2) is
    binary with the HAAS header and a good CRC; F and X are ASCII text."""
    status = a[:7] == b"\x1b\x00\x1cHAAS" and check_answer(a)
    return status if reg in ("0", "2") else not status


def check_answer(st: bytes) -> bool:
    return len(st) > 4 and gcc_crc(st[:-4]) == int.from_bytes(st[-4:], "big")


def ask(node: str, reg: str, value: int = 0, timeout: float = 1.0, tries: int = 40) -> bytes | None:
    """Send inquiry $i<reg>R and return the raw answer (None: no answer). Retries
    while another program (the app) has the port open."""
    import time
    for _ in range(tries):
        try:
            with LOCK:
                a = _read_status(node, timeout, build_inquiry(reg, value))
            # Another program polling the same laser (the app) can read our
            # answer and we theirs: keep only an answer of the kind asked for.
            if a is not None and not answer_fits(reg, a):
                time.sleep(0.05)
                continue
            return a
        except OSError as e:
            if e.errno != 16:
                raise
            time.sleep(0.05)
    raise OSError(16, "laser port busy")
