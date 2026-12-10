#!/usr/bin/env python3
"""
ARCH REBIRTH — FAT32 ESP + UEFI/OVMF Boot Verification Harness (Synthetic Data).

Design:
- Never treats an EFI byte checksum as proof of UEFI/GRUB boot.
- Builds a genuine FAT32 EFI System Partition (mkfs.fat -F 32 + mcopy), populates a
  synthetic UEFI startup.nsh payload, checks FAT32 via fsck.fat, and boots headless
  under QEMU + OVMF capturing serial console output.
- Strict policy: never auto-installs missing packages. If any required tool or OVMF
  firmware file is absent, prints structured BLOCKED status and exits with code 77.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile


OVMF_CANDIDATES = [
    "/usr/share/edk2/x64/OVMF_CODE.4m.fd",
    "/usr/share/edk2/x64/OVMF_CODE.fd",
    "/usr/share/edk2-ovmf/x64/OVMF_CODE.4m.fd",
    "/usr/share/edk2-ovmf/x64/OVMF_CODE.fd",
    "/usr/share/OVMF/OVMF_CODE.fd",
]


def check_prerequisites() -> tuple[list[str], str | None]:
    missing = []
    for binary in ["qemu-system-x86_64", "mkfs.fat", "fsck.fat", "mcopy", "sfdisk"]:
        if shutil.which(binary) is None:
            missing.append(f"binary:{binary}")
    ovmf_code = next((p for p in OVMF_CANDIDATES if pathlib.Path(p).is_file()), None)
    if ovmf_code is None:
        missing.append("firmware:OVMF_CODE.fd (package edk2-ovmf)")
    return missing, ovmf_code


def run_synthetic_fat32_ovmf_boot_test() -> int:
    missing, ovmf_code = check_prerequisites()
    if missing:
        print("TEST_ID=UEFI-OVMF-BOOT")
        print("STATUS=BLOCKED")
        print("REASON=Required virtualization/FAT32 tools not installed")
        print("MISSING_PREREQUISITES=" + ", ".join(missing))
        print("REQUIRED_PACKAGES=qemu-desktop edk2-ovmf dosfstools mtools")
        return 77

    workdir = pathlib.Path(tempfile.mkdtemp(prefix="arch_rebirth_sim_ovmf_", dir="/tmp"))
    try:
        esp = workdir / "esp_fat32.img"
        subprocess.run(["truncate", "-s", "64M", str(esp)], check=True)
        subprocess.run(["mkfs.fat", "-F", "32", "-n", "ARCHEFI", str(esp)], check=True)
        subprocess.run(["fsck.fat", "-n", str(esp)], check=True)

        startup = workdir / "startup.nsh"
        startup.write_text("echo ARCH_REBIRTH_OVMF_BOOT_OK\nreset -s\n", encoding="utf-8")
        subprocess.run(["mcopy", "-i", str(esp), str(startup), "::startup.nsh"], check=True)

        disk = workdir / "ovmf_gpt.img"
        subprocess.run(["truncate", "-s", "80M", str(disk)], check=True)
        sfd = f"label: gpt\nunit: sectors\n\n{disk}6 : start=2048, size=131072, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\n"
        subprocess.run(["sfdisk", "--no-reread", str(disk)], input=sfd, text=True, check=True)
        with esp.open("rb") as src, disk.open("r+b") as dst:
            dst.seek(2048 * 512)
            shutil.copyfileobj(src, dst)

        proc = subprocess.run(
            [
                "qemu-system-x86_64",
                "-machine", "q35",
                "-m", "512",
                "-nographic",
                "-drive", f"if=pflash,format=raw,readonly=on,file={ovmf_code}",
                "-drive", f"format=raw,file={disk}",
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if "ARCH_REBIRTH_OVMF_BOOT_OK" in proc.stdout:
            print("TEST_ID=UEFI-OVMF-BOOT")
            print("STATUS=PASS")
            return 0
        print("TEST_ID=UEFI-OVMF-BOOT")
        print("STATUS=FAIL")
        print(proc.stdout[-500:])
        return 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(run_synthetic_fat32_ovmf_boot_test())
