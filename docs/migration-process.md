# Migration Process

This document summarizes the staged online migration workflow used in `v0.0.1-poc` to convert a UEFI/GPT Windows–Arch Linux dual-boot system into Arch Linux-only from a running Linux session.

> **Note:** The public prototype scripts in [`scripts/prototype/`](../scripts/prototype/) have execution disabled. This document is provided for technical reference.

## Pre-Migration Verification

Before any partition table modification:

1. **Power & Hardware Checks**: Confirm AC power is online (`/sys/class/power_supply/AC/online == 1`) and inspect SMART health (`smartctl -a/-x`) plus kernel logs (`journalctl -k`, `dmesg`) for active I/O or SATA link errors.
2. **Partition & Boot Independence**: Verify via `efibootmgr -v`, `/boot/grub/grub.cfg`, `/etc/fstab`, and `/proc/cmdline` that Linux boots exclusively from its own EFI System Partition (`sda6`) and does not depend on the Windows EFI partition (`sda1`).
3. **Read-Only NTFS Inspection**: Inspect Windows partitions using read-only tools (`ntfsinfo`, `ntfsls`) without mounting NTFS read-write, confirming no required user files remain.
4. **Online Resize Readiness**: Inspect root `ext4` metadata with `dumpe2fs -h` to confirm `Block size: 4096`, clean state, `resize_inode` feature, and reserved GDT blocks.
5. **Local Snapshots**: Save `sfdisk -d`, binary GPT sector backups, `/etc/fstab`, `/etc/default/grub`, `/boot/grub/grub.cfg`, `efibootmgr -v`, and EFI binary SHA-256 hashes. *(For general use, an independent off-disk backup and Live USB are strongly recommended.)*

## Stage 1 — Windows Removal & `/data` Creation

Reference: [`scripts/prototype/stage1_remove_windows.sh`](../scripts/prototype/stage1_remove_windows.sh)

1. **Preflight & Locks**: Acquire exclusive `flock`, authenticate interactive `sudo` on `/dev/tty` before `tee` redirection, verify journal state is strictly `S0_PRE_GPT`, and verify target `sfdisk` SHA-256.
2. **Baseline & Protected Partition Check**: Confirm partitions 1–5 are unmounted with no swap or kernel `holders`, `/data` does not conflict with existing files or `/etc/fstab`, and all 7 live GPT entries match the recorded baseline.
3. **Dry-Run & GPT Write**: Run `sfdisk --lock=yes --no-act --no-reread --no-tell-kernel --wipe never --wipe-partitions never`, record `S1_GPT_WRITE_PENDING` durably, back up GPT sectors, and apply Stage 1 GPT (leaving only `sda1`, `sda6`, `sda7`).
4. **Full On-Disk Readback**: Run `sfdisk --verify` and compare `sfdisk -d` against the approved target header-by-header and partition-by-partition. Re-verify `sda6` and `sda7` UUIDs via `blkid`. Any mismatch halts in a `*_HOLD` state without touching the kernel or formatting.
5. **Targeted Kernel Synchronization**: Update the kernel only for unmounted partitions via `partx -d --nr 1:5`, `partx -a --nr 1`, and `udevadm settle`. Avoid whole-disk forced reread while `/` and `/boot` are mounted.
6. **Format, Mount & Verify `/data`**: Verify `/dev/disk/by-partuuid/<new-data-partuuid>` resolves to `/dev/sda1` with exact sector bounds, run `wipefs -a`, `mkfs.ext4 -L arch-data`, `e2fsck -f -n`, append `UUID=... /data ext4 rw,noatime,nofail 0 2` to `/etc/fstab`, validate with `findmnt --verify`, mount `/data`, and verify mounted `SOURCE`, `FSTYPE`, `UUID`, and `PARTUUID` before `chown`.

## Stage 1B — UEFI/GRUB Boot Cleanup

Reference: [`scripts/prototype/stage1b_boot_cleanup.sh`](../scripts/prototype/stage1b_boot_cleanup.sh)

1. **Entry Gate**: Confirm journal state is `S1_DATA_FORMATTED_AND_MOUNTED`, `/boot` is `sda6`, `/` is `sda7`, `/data` matches expected `PARTUUID`, and Linux UEFI entries (`Boot0001`, `Boot0002`) explicitly reference `sda6` with intact EFI binary checksums.
2. **NVRAM Cleanup (Idempotent)**: Remove `Boot0000` only if it matches the removed Windows EFI `PARTUUID`; resume cleanly if already absent; abort if `Boot0000` points to an unexpected target.
3. **Protected-Regular-Safe `grub.cfg` Generation**: Create a private root-owned temporary directory (`sudo mktemp -d` + `chmod 0700`) and run `grub-mkconfig -o`. Validate the staged config with `grub-script-check` and grep checks for EFI/root UUIDs, kernels, initramfs, microcode, theme directives, and zero stale Windows references.
4. **FAT32-Safe Atomic Swap**: Copy into `/boot/grub/grub.cfg.new` with `--no-preserve=mode,ownership`, `sync`, `mv -f` onto `/boot/grub/grub.cfg`, `sync`, re-run verification on the installed file, and transition journal to `S1B_BOOT_CLEANUP_COMPLETE`.

## Controlled Intermediate Reboot

Reboot the machine before Stage 2 to verify UEFI boot order, GRUB menu and theme, kernel boot parameters, `/`, `/boot`, `/data` mounts, desktop environment, and zero kernel disk/filesystem errors.

## Stage 2 — Online Root Expansion

Reference: [`scripts/prototype/stage2_expand_root.sh`](../scripts/prototype/stage2_expand_root.sh)

1. **Preflight Gate**: Confirm journal state is `S1B_BOOT_CLEANUP_COMPLETE`, AC power is online, all 3 partitions match exact Stage 1 sectors/UUIDs/PARTUUIDs, `/boot` and `/etc/fstab` hashes are recorded, and `dumpe2fs -h` confirms `resize_inode`, 4K blocks, and clean state.
2. **Phase 2A (GPT Expansion)**: Write Stage 2 GPT keeping `sda1` and `sda6` identical and `sda7` start fixed while extending `sda7` end to the 2048-sector aligned boundary near `last-lba`. Verify with `sfdisk --verify` and full `sfdisk -d` readback.
3. **Phase 2B (Kernel Resize)**: Call `resizepart "$DISK" 7 305289216` (512-byte sectors) + `udevadm settle` and verify `/sys/block/sda/{sda1,sda6,sda7}/{start,size}` match exact expectations.
4. **Phase 2C (Online `ext4` Grow — Point of No GPT Rollback)**: Durably transition the journal to `S2_RESIZING_FS` before invoking `resize2fs`. Once entered, GPT rollback is permanently forbidden. After `resize2fs` succeeds, verify updated `Block count`, unchanged `Filesystem UUID`, unchanged UUID/PARTUUID across all partitions, `findmnt --verify`, and byte-identical `/boot` and `/etc/fstab` hashes, then transition to `S3_FS_RESIZED`.

## Post-Migration Verification

Perform a final cold reboot and verify `lsblk -f`, `df -hT`, `findmnt --verify`, `efibootmgr -v`, `systemctl --failed`, and `journalctl -b 0 -k -p err..emerg`.
