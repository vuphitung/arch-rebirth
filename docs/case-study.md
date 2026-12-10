# Real-World Proof-of-Concept Case Study (`v0.0.1-poc`)

This case study documents the real-world migration performed on a single Windows–Arch Linux dual-boot laptop to validate the ARCH REBIRTH approach. All machine-specific identifiers (username, disk serial, Disk GUID, UUIDs, PARTUUIDs, and local hashes) have been anonymized.

> **Honest Risk Disclosure:** The initial real-world experiment was executed **without an independent off-disk backup and without a Live USB** (`BACKUP_VERIFIED=false`, `RECOVERY_VERIFIED=false`). This risk was explicitly accepted by the system owner for a single personal machine. **It is NOT a recommended procedure for the community.** Any future real-disk migration should use an independent verified backup and an independent recovery environment.

## 1. Original Dual-Boot Layout

- **Hardware:** Dell Latitude E7470 (2016), Intel Core i7-6600U (2C/4T), 8 GB RAM (with 3.8 GiB `zram0` swap), 256 GB SATA SSD (`500,118,192` 512-byte sectors = `238.47 GiB`, GPT usable LBA `34..500,118,158`).
- **OS & Boot:** Arch Linux (`linux-zen` primary kernel + `linux` fallback, `intel-ucode`), UEFI boot (Secure Boot disabled), GRUB (with Fallout theme), Hyprland + Quickshell desktop.
- **Original 7-partition GPT layout (ordered by physical disk sector):**

| Order | Partition | Sector Range | Size | Type / Role | Planned Action |
|---|---|---|---|---|---|
| 1 | `sda1` | `2048..206847` | `100 MiB` | FAT32 Windows EFI | Remove |
| 2 | `sda2` | `206848..239615` | `16 MiB` | Microsoft Reserved (MSR) | Remove |
| 3 | `sda3` | `239616..193778316` | `92.3 GiB` | NTFS Windows `C:` | Remove |
| 4 | `sda6` | `193779712..194828287` | `512 MiB` | FAT32 Linux EFI (`/boot`) | **Protect (immutable)** |
| 5 | `sda7` | `194828288..296179711` | `48.33 GiB` | `ext4` Linux Root (`/`, type `4F68BCE3-...`) | **Protect start; expand right** |
| 6 | `sda4` | `296179712..297222143` | `509 MiB` | NTFS Windows Recovery (WinRE) | Remove |
| 7 | `sda5` | `297224192..500117503` | `96.7 GiB` | NTFS Windows Data | Remove |

Notice that GPT partition numbers were not in physical disk order (`sda6`/`sda7` sat physically between `sda3` and `sda4`).

## 2. Hardware and Filesystem Inspection

Non-destructive host inspection confirmed:

- **SSD SMART Health (`WARN`):** Overall SMART health `PASSED`, 14% wear used (~86% remaining endurance), ~24.23 TB written, 0 reallocated/uncorrectable/CRC errors, 4/4 short self-tests passed. However, SMART ID 195 (`Cumulativ_Corrected_ECC`) recorded `FAIL=Past` (`smartctl` exit code `32` / bit 5) along with historical hardware reset counters, while the last 10 Linux boots showed `0` kernel SATA/I/O errors.
- **Boot Independence:** `efibootmgr -v` confirmed `Boot0001` (GRUB) and `Boot0002` (UEFI fallback) pointed exclusively to `sda6`. Arch Linux had zero runtime dependency on Windows EFI (`sda1`).
- **`ext4` Online Resize Capability:** `dumpe2fs -h` on `sda7` verified `Block size: 4096`, `Block count: 12,668,928`, `resize_inode` enabled, and `Reserved GDT blocks: 1024`.
- **Read-Only NTFS Audit:** `ntfsinfo` and `ntfsls` inspected `sda3` and `sda5` without mounting NTFS read-write; `sda3` contained `hiberfil.sys`, reinforcing the rule never to mount it read-write.

## 3. Migration Design

To avoid relocating ~32 GiB of live Linux data across the SSD:

- Keep `sda6` (`/boot`) 100% immutable in sector location, `PARTTYPE`, `PARTUUID`, and `UUID`.
- Keep `sda7` (`/`) start sector (`194828288`), `PARTTYPE` (`4F68BCE3-...`), `PARTUUID`, and `ext4` `UUID` immutable.
- Reclaim sectors `2048..193779711` as a new `92.40 GiB` `ext4` partition (`sda1` mounted at `/data`).
- Expand `sda7` rightward into sectors `194828288..500117503` (`145.57 GiB`, 2048-sector aligned, 655 sectors clear of `last-lba`).
- Separate execution into **Stage 1** (Windows removal + `/data`), **Stage 1B** (UEFI/GRUB cleanup), a **controlled reboot**, and **Stage 2** (online root expansion) followed by a **final reboot**.

## 4. Windows Partition Removal (Stage 1)

- Pre-flight verified all 7 baseline partitions, unmounted state for `sda1..sda5`, no active swap/holders, clean `/data` mountpoint, and `sfdisk --no-act`.
- `sfdisk --no-reread --no-tell-kernel --wipe never --wipe-partitions never` wrote the 3-partition Stage 1 GPT (`sda1`, `sda6`, `sda7`) while saving binary GPT sector backups locally.
- Full on-disk readback (`sfdisk --verify` + `sfdisk -d` comparison) and `blkid` checks confirmed `sda6` and `sda7` remained byte-identical.
- `partx -d --nr 1:5`, `partx -a --nr 1`, and `udevadm settle` synchronized the kernel table without disturbing mounted `sda6`/`sda7`.

## 5. Data Partition Creation

- After confirming the new `PARTUUID` symlink resolved strictly to `/dev/sda1` (`start=2048`, `size=193777664`), residual signatures were cleared (`wipefs -a`) and `/dev/sda1` was formatted as `ext4` (`arch-data`) and checked with `e2fsck -f -n`.
- `/etc/fstab` received a `UUID=... /data ext4 rw,noatime,nofail 0 2` entry, verified via `findmnt --verify`.
- `/data` mounted cleanly (`91G` usable / `86G` free), passed a read/write/SHA-256 smoke test, and journal state advanced to `S1_DATA_FORMATTED_AND_MOUNTED`.

## 6. UEFI and GRUB Cleanup (Stage 1B)

- The first Stage 1B attempt removed Windows `Boot0000` cleanly, but `grub-mkconfig` failed with `Permission denied` on a user-owned temp file in `/tmp` due to Linux `fs.protected_regular=1` (see [lessons-learned.md](lessons-learned.md)).
- Existing `/boot/grub/grub.cfg` remained completely untouched.
- After patching Stage 1B to use a private root-owned temporary directory (`sudo mktemp -d` + `chmod 0700`) and adding idempotent `Boot0000` resume logic, `grub-mkconfig` succeeded, passed `grub-script-check` and content/theme checks, and atomically replaced `/boot/grub/grub.cfg`.
- Final NVRAM state: `BootOrder: 0001,0002` pointing exclusively to `sda6`, zero Windows entries, and preserved Fallout GRUB theme.

## 7. First Reboot (Controlled Verification)

- The machine rebooted cleanly into GRUB (Fallout theme intact, Arch Linux entries only, zero Windows entries).
- Post-reboot checks verified `linux-zen` kernel boot parameters, `/`, `/boot`, `/data` mounts, exact `sysfs` sector boundaries, Hyprland + Quickshell desktop operation, `0` failed systemd units, and `0` kernel disk/SATA/ext4 errors.

## 8. Online Root Expansion (Stage 2)

- Preflight re-verified Stage 1B completion, all UUIDs/PARTUUIDs, `dumpe2fs -h` (`resize_inode`, `12,668,928` 4K blocks), and recorded pre-stage hashes of `/boot` EFI binaries, `grub.cfg`, and `/etc/fstab`.
- **Phase 2A:** Wrote Stage 2 GPT extending `sda7` to `305,289,216` sectors (`end=500117503`), verified via `sfdisk --verify` and full `sfdisk -d` readback.
- **Phase 2B:** Updated live kernel partition size via `resizepart "$DISK" 7 305289216` + `udevadm settle` and verified `/sys/block/sda/{sda1,sda6,sda7}` geometry.
- **Phase 2C:** Transitioned journal to `S2_RESIZING_FS` (permanently disabling GPT rollback) and ran online `resize2fs` on mounted `/dev/sda7`. The filesystem grew from `12,668,928` to `38,161,152` 4K blocks (`48.33 GiB` → `145.5732 GiB`, `old_desc_blocks = 7, new_desc_blocks = 19`).
- Post-checks confirmed unchanged root UUID, unchanged UUID/PARTUUID on all 3 partitions, `findmnt --verify` pass, and byte-identical `/boot` EFI/GRUB and `/etc/fstab` SHA-256 hashes.

## 9. Final Reboot

- The system rebooted cleanly into Arch Linux with all 3 partitions mounted (`/` at `143G` usable / `107G` available, `/data` at `91G` usable / `86G` available, `/boot` at `511M`), GRUB Fallout theme and Hyprland/Quickshell desktop intact, and no observed Linux data loss in checked locations.

## 10. Results, Verification Scope, and Limitations

### Clearly Distinguished Verification Scope

- **Verified in Isolated Simulation (`scripts/simulation/consolidate_sim.py` & `tests/`):**
  - 16/16 simulation engine unit, negative, TOCTOU, Receipt v2, and state-machine rollback-prohibition tests passed on synthetic 256 MiB sparse images.
  - 1/1 12-class `tar` backup/restore drill passed (content SHA-256, ownership, permissions, POSIX ACLs, `user.*` xattrs, hardlinks, symlinks, hidden files, sparse files, dirty Git repo, Python venv, synthetic EFI tree).
- **Verified on Real Hardware (Single Machine):**
  - Stage 1 Windows removal and `/data` creation (`92.4 GiB`).
  - Stage 1B UEFI/GRUB cleanup (`Boot0000` removal, `grub.cfg` regeneration with Fallout theme preserved).
  - Intermediate reboot and Stage 2 online `ext4` expansion (`48.33 GiB` → `145.57 GiB`).
  - Final reboot with Arch Linux, GRUB, Hyprland, and Quickshell operational.
- **Not Verified in `v0.0.1-poc`:**
  - Automated QEMU + OVMF UEFI boot test (`tests/test_uefi_ovmf_boot.py`) remained `BLOCKED` (exit `77`) because QEMU/OVMF/mtools were intentionally not installed on the host.
  - Power-loss / mid-`resize2fs` crash recovery was validated only via state-machine unit tests on virtual images, not by cutting power on real hardware.
  - Single-hardware scope: not tested on NVMe, shared Windows/Linux ESPs, BitLocker/LUKS, LVM, Btrfs/XFS, Secure Boot, or other Linux distributions.
