# X6885 LK patch — fastboot via key combo

> ## ⚠️ WARNING — DWYOR (Do With Your Own Risk)
>
> Modifying and flashing bootloader (lk) partitions can brick your device if
> flashed to the wrong slot or used on an incompatible build. Always keep a
> verified backup of lk_a and lk_b ready before flashing.

Patches `lk_a.img` (Infinix X6885 / MT6789, stock sha256 `03971fc2...5872a`) so
**Volume Down + Power** enters native LK fastboot (boot mode 99) even when the
hardware reboot-mode register already says recovery (mode 2) and
`proinfo[0x332]` (`enable_factory`) is 0.

## What changes

Five instructions in `boot_mode_check()` inside the LK payload:

| Address | Stock | Patched | Why |
|---|---|---|---|
| `0xdc2c` | `mov w9, #0x4b` | `mov w9, #0x49` | mask bit 1 (mode 2) cleared: hw mode 2 no longer short-circuits to the table lookup, it falls through to the general key-detection flow (modes 1/4/7 unchanged) |
| `0xdccc` | `mov w0, wzr` | `mov w0, #1` | first key branch tests `detect_key(1)` = Volume Down. This branch runs before the misc BCB check, so Volume Down still works even when a previous recovery boot left `boot-recovery` in misc |
| `0xdcf8` | `bl 0x7ff6c` | `b 0xdd8c` | when the Volume Down branch succeeds, jump to the fastboot tail |
| `0xdd98` | `mov w0, #1` | `mov w0, wzr` | later key branch tests `detect_key(0)` = Volume Up |
| `0xdda4` | `bl 0x7f96c` | `b 0xdc80` | Volume Up branch jumps straight to the mode 2 store (recovery) |

Key mapping on this device: `detect_key(0)` = Volume Up (`kpd_hw_recovery_key = 0`),
`detect_key(1)` = Volume Down (`kpd_hw_factory_key = 1`).

`0xdd8c` loads `&boot_mode`, sets `w19 = 0x63` (99 = FASTBOOT_BOOT) and branches to
`0xdd04` (store + log). `mt_boot_init` then calls `notify_enter_fastboot()` ->
`wait_for_enter_fastboot()` -> `fastboot_init()`.

File offsets in `lk_a.img`: `0x200 + 0xdc2c = 0xde2c`, `0x200 + 0xdccc = 0xdecc`,
`0x200 + 0xdcf8 = 0xdef8`, `0x200 + 0xdd98 = 0xdf98`, `0x200 + 0xdda4 = 0xdfa4`.
Exactly 17 bytes differ (P1 changes 1 byte `0x69` -> `0x29`, the four word patches
change 4 bytes each); the patch script itself asserts the exact diff footprint.

No boot-chain verification code (`sec_get_vfy_policy`, certs) is touched; the
bootloader still verifies `lk_a`, and the device is unlocked (`seccfg` unlocked,
`verifiedbootstate=orange`, `img_auth_required=0`).

## Behaviour after flashing

- Volume Down + Power held at boot → fastboot (mode 99), including after a
  recovery boot left `boot-recovery` in misc (the key check runs before the BCB
  check) and while the hw reboot-mode register is stuck at 2.
- Volume Up + Power → stock recovery path (mode 2).
- Boot without keys → stock behaviour unchanged: hw mode 2 still goes straight
  to recovery (mode 2) at `0xdd38`.
- `adb reboot recovery` / misc BCB `boot-recovery` → still recovery.
- PayJoy gate untouched (FRP flag byte is 0 on this device, gate inactive).

## Usage

```bash
python3 scripts/patch_lk.py lk_a.img lk_a_patched.img
# or auto-detect lk.img / lk_a.img / lk.bin / lk_a.bin in the current directory:
python3 scripts/patch_lk.py
```

GitHub Actions: run the `Patch X6885 LK` workflow (workflow_dispatch or push);
download the `lk_a_patched` artifact.

Input handling:
- Default: put one of `lk.img`, `lk_a.img`, `lk.bin`, `lk_a.bin` in the repo
  root and run the workflow.
- Optional `lk_repo` input: `owner/repo`, a git URL, or a direct file URL
  (for example a GitHub `.../blob/<ref>/<file>` or `raw.githubusercontent.com`
  link). `lk_ref` and `lk_path` pick a branch/tag/commit and file path inside
  a repo source (default: auto-detect the names above in its root). For a
  private source, set a secret `LK_REPO_TOKEN`.

Flashing (device-side, user's choice of tool):

```bash
# EDL/BROM via mtkclient
python mtk.py w lk_a lk_a_patched.img
# or fastboot
fastboot flash lk_a lk_a_patched.img
```

Revert: flash the original `lk_a.img` (same sha256 as above).

## Credits

- Boot-mode/key-flow research for Transsion MT6789 LK:
  [RapliVx/Tachikoma](https://github.com/RapliVx/Tachikoma)
