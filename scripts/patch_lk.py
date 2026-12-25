#!/usr/bin/env python3
"""Patch Infinix X6885 (MT6789) lk_a.img so a key combo enters native fastboot.

Four instruction patches / one argument swap inside boot_mode_check (0xdc0c):

P1  0xdc2c  mov w9, #0x4b  ->  mov w9, #0x49
    The early switch routes hardware boot mode 2 (recovery, e.g. left in the
    TOP_RGU reboot-mode register 0x10007024) straight to a table lookup and
    never reads keys. Clearing bit 1 from the mask lets mode 2 fall through
    to the general flow that calls detect_key(); mode 1/4/7 are unchanged.

P2  0xdccc  mov w0, wzr    ->  mov w0, #1
    Key mapping on this device: detect_key(0) = Volume Up (recovery key),
    detect_key(1) = Volume Down (factory key). The first key branch now tests
    Volume Down; and P3 makes it enter fastboot. This branch runs before the
    misc BCB check, so Volume Down still works after a previous recovery boot
    left "boot-recovery" in misc (the sticky case).

P3  0xdcf8  bl 0x7ff6c     ->  b 0xdd8c
    When the Volume Down branch succeeds, jump to the fastboot tail at
    0xdd8c: adrp x8, &boot_mode; mov w19, #0x63 (99 = FASTBOOT_BOOT);
    b 0xdd04.

P4  0xdd98  mov w0, #1     ->  mov w0, wzr
    0xdda4  bl 0x7f96c       ->  b 0xdc80
    The later factory-key branch tests Volume Up instead (arg 0 = VolUp) and
    jumps straight to the mode 2 store (0xdc80), restoring stock
    Volume Up + Power -> recovery without the proinfo enable_factory gate.

Only 17 bytes change in lk_a.img (5 words in the LK payload).
No verification code / certificates are touched; unlocked seccfg required
(same as any modified LK).

Usage: patch_lk.py <input lk_a.img> <output image>
       patch_lk.py

With no arguments, auto-detects the first existing file among lk.img, lk_a.img,
lk.bin, lk_a.bin in the current directory and writes lk_a_patched.img.

The input is accepted based on the bytes around/at the patch sites, not on a
full-image sha256: the LK container header must be valid and every anchor and
patch-site instruction must match the expected stock word. A different stock
build is accepted if those words still match, and rejected as soon as any of
them differs. Short images (zero padding trimmed at the end) are padded back
to the 4 MiB partition size.
"""

from __future__ import annotations

import hashlib
import struct
import sys
from pathlib import Path

KNOWN_STOCK_SHA256 = "03971fc25eb14cce49f4f598434cae007090e10761f0f7611d531c3a8ff5872a"

EXPECTED_SRC_SIZE = 0x400000

LK_PAYLOAD_OFF = 0x200
LK_PAYLOAD_SIZE = 0xE34F8

# (payload address, stock word, patched word, description)
PATCHES = [
    (0xDC2C, 0x52800969, 0x52800929, "P1 mode-2 falls through to key detection (mask 0x4b -> 0x49)"),
    (0xDCCC, 0x2A1F03E0, 0x52800020, "P2 first key branch tests detect_key(1) (Volume Down) (mov w0, #1)"),
    (0xDCF8, 0x9401C89D, 0x14000025, "P3 Volume Down branch hit -> fastboot tail (b 0xdd8c)"),
    (0xDD98, 0x52800020, 0x2A1F03E0, "P4 later key branch tests detect_key(0) (Volume Up) (mov w0, wzr)"),
    (0xDDA4, 0x9401C6F2, 0x17FFFFB7, "P4 Volume Up branch hit -> recovery store (b 0xdc80)"),
]

# untouched sanity anchors around the patch sites
ANCHORS = [
    (0xDC38, 0x97FFDE3B, "general flow: bl boot-mode helper"),
    (0xDCD0, 0x94005D9C, "detect_key call (arg patched by P2)"),
    (0xDD04, 0x3924C113, "store boot_mode (strb w19, [x8, #2352])"),
    (0xDD38, 0x54FFFA40, "hw mode 2 -> recovery store (stock b.eq 0xdc80)"),
    (0xDD3C, 0x94003B21, "misc boot-recovery check (stock)"),
    (0xDD90, 0x52800C73, "fastboot tail: mov w19, #0x63"),
    (0xDD9C, 0x94005D69, "detect_key call (arg patched by P4)"),
]


def le32(data: bytes | bytearray, off: int) -> int:
    return struct.unpack_from("<I", data, off)[0]


LK_INPUT_NAMES = ("lk.img", "lk_a.img", "lk.bin", "lk_a.bin")
DEFAULT_OUTPUT = "lk_a_patched.img"


def main(argv: list[str]) -> int:
    args = argv[1:]
    if not args:
        found = next((Path(n) for n in LK_INPUT_NAMES if Path(n).is_file()), None)
        if found is None:
            print(f"ERROR: no LK image found in current directory (looked for: {', '.join(LK_INPUT_NAMES)})")
            return 1
        print(f"auto-detected input: {found}")
        src = found
        dst = Path(DEFAULT_OUTPUT)
    elif len(args) == 2:
        src = Path(args[0])
        dst = Path(args[1])
    else:
        print(__doc__)
        return 2

    raw = src.read_bytes()
    print(f"input : {src} ({len(raw)} bytes)")

    # Some dumps (for example OTA-extracted lk_a.img files) are trimmed to the
    # last non-zero byte, dropping the zero padding at the end of the 4 MiB
    # partition image. Pad back to the full partition size so the flashed
    # image is complete.
    if len(raw) > EXPECTED_SRC_SIZE:
        print(f"ERROR: input is {len(raw)} bytes, larger than {EXPECTED_SRC_SIZE} bytes")
        return 1
    if len(raw) < EXPECTED_SRC_SIZE:
        pad = EXPECTED_SRC_SIZE - len(raw)
        print(f"note  : short image, zero-padding {pad} bytes to {EXPECTED_SRC_SIZE} bytes")
        raw = raw + b"\x00" * pad

    sha = hashlib.sha256(raw).hexdigest()
    print(f"sha256: {sha}" + (" (known stock build)" if sha == KNOWN_STOCK_SHA256 else " (other build; validated by patch-site words)"))

    data = bytearray(raw)

    min_payload = max([addr for addr, *_ in PATCHES] + [addr for addr, *_ in ANCHORS]) + 4

    magic, size = struct.unpack_from("<II", data, 0)
    name = bytes(data[8:40]).split(b"\x00", 1)[0]
    print(f"container[0]: magic=0x{magic:08x} name={name!r} size=0x{size:x}")
    if magic != 0x58881688 or name != b"lk":
        print("ERROR: unexpected LK container header")
        return 1
    if size < min_payload or LK_PAYLOAD_OFF + size > len(data):
        print(f"ERROR: unexpected LK payload size 0x{size:x} (need >= 0x{min_payload:x} and within image)")
        return 1

    for addr, expect, label in ANCHORS:
        got = le32(data, LK_PAYLOAD_OFF + addr)
        if got != expect:
            print(f"ERROR: anchor '{label}' @0x{addr:x}: got 0x{got:08x}, expected 0x{expect:08x}")
            return 1

    changed = []
    expected = []
    for addr, old, new, desc in PATCHES:
        off = LK_PAYLOAD_OFF + addr
        got = le32(data, off)
        if got != old:
            print(f"ERROR: @0x{addr:x} is 0x{got:08x}, expected stock 0x{old:08x} ({desc})")
            return 1
        struct.pack_into("<I", data, off, new)
        changed.append((addr, off))
        old_b, new_b = struct.pack("<I", old), struct.pack("<I", new)
        expected.extend(off + i for i in range(4) if old_b[i] != new_b[i])
        print(f"patch {addr:#06x} (file {off:#06x}): {old:#010x} -> {new:#010x}  {desc}")

    after = bytes(data)
    diffs = [i for i in range(len(raw)) if raw[i] != after[i]]
    print(f"changed bytes: {len(diffs)} -> {[hex(i) for i in diffs]}")
    if sorted(diffs) != sorted(expected):
        print("ERROR: unexpected diff footprint")
        return 1

    try:
        from capstone import Cs, CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN

        md = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
        for addr, _, new, _ in PATCHES:
            off = LK_PAYLOAD_OFF + addr
            for i in md.disasm(after[off:off + 4], addr):
                print(f"disasm  : 0x{i.address:x}: {i.mnemonic} {i.op_str}")
    except ImportError:
        print("capstone not installed; skipping disassembly check")

    dst.write_bytes(after)
    print(f"output: {dst} ({len(after)} bytes)")
    print(f"sha256: {hashlib.sha256(after).hexdigest()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
