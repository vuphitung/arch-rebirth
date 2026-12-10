# Architecture Overview

ARCH REBIRTH is structured around strict fail-closed verification, preservation of immutable Linux boot/root boundaries, and separation of risk across distinct migration stages.

## Design Goals

1. **Preserve Protected Linux Partitions In Place**
   - Never move the start sector of the Linux EFI System Partition (ESP) or Linux root (`ext4`) partition.
   - Preserve GPT `PARTTYPE` (including Discoverable Partitions Specification Linux x86-64 Root `4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709`), `PARTUUID`, filesystem `UUID`, and partition attributes.
   - Expand the root partition strictly rightward into contiguous freed space after removing trailing Windows partitions.
   - Reclaim leading freed space (before the Linux ESP) as a dedicated `/data` (`ext4`) partition instead of relocating live partitions across the disk.

2. **Stage Separation**
   - **Stage 1 (`stage1_remove_windows.sh`)**: Validate baseline, remove Windows partitions, create and format `/data`, update `/etc/fstab`, and verify mount integrity — without modifying UEFI NVRAM, `grub.cfg`, or the root partition size.
   - **Stage 1B (`stage1b_boot_cleanup.sh`)**: Independently remove the stale Windows Boot Manager NVRAM entry (`Boot0000`), regenerate and validate `/boot/grub/grub.cfg` in a root-owned private temporary directory, and verify EFI binary checksums.
   - **Stage 2 (`stage2_expand_root.sh`)**: After a controlled reboot confirms Stage 1 and Stage 1B stability, expand the root partition in GPT, notify the kernel via `resizepart`, and grow the mounted `ext4` filesystem online with `resize2fs`.

3. **Defense-in-Depth Safety Controls**
   - **Disk Identity Verification**: Bind operations to stable `/dev/disk/by-id/...` paths, resolved block device name, total sector count, and GPT Disk GUID.
   - **Full Baseline Validation**: Verify all 7 baseline partitions (start, size, type GUID, PARTUUID, attributes) plus live EFI/root filesystem UUIDs before any write.
   - **Protected Partition Verification**: Re-verify protected EFI and root partition geometries, UUIDs, and SHA-256 boot asset hashes before and after writes.
   - **Concurrent Execution Locking**: Exclusive `flock` lockfiles prevent overlapping runs of the same stage.
   - **Durable Operation Journal**: Atomic write (`O_NOFOLLOW` + temp file + `fsync` + `os.replace` + parent directory `fsync`) tracks execution state across crashes or interruptions.
   - **Dry-Run & Full GPT Readback**: Execute `sfdisk --no-act --no-reread --no-tell-kernel --wipe never --wipe-partitions never` prior to apply, and perform a full on-disk `sfdisk -d` + `sfdisk --verify` readback comparison immediately after every GPT write before updating kernel tables or filesystems.
   - **Interactive `sudo` Discipline**: Scripts refuse `EUID=0`, invoke `sudo -n` per command, and authenticate via `/dev/tty` before redirecting stdout/stderr to `tee`.

## Core Safety Invariants

| ID | Invariant | Enforcement |
|---|---|---|
| `INV-01` | Protected EFI partition start, size, `PARTTYPE`, `PARTUUID`, `UUID`, and `/boot` binaries remain unchanged | Pre/post `sfdisk`, `blkid`, and `sha256sum` checks |
| `INV-02` | Protected root partition start, `PARTTYPE`, `PARTUUID`, and `ext4` `UUID` remain unchanged; only end sector expands | Pre/post `sfdisk`, `sysfs`, and `dumpe2fs -h` checks |
| `INV-03` | Partition size must never be smaller than filesystem size (`partition_bytes >= block_count * block_size`) | Hard rollback guard in simulation engine and journal state machine |
| `INV-04` | Full GPT baseline and target checksum must match prior to write | `sha256sum` pinning + Python `sfdisk` parser comparison |
| `INV-05` | No blind GPT rollback once filesystem resize begins (`S2_RESIZING_FS` onward) | Operation journal + live `dumpe2fs` guard |
| `INV-06` | Simulation engine never accesses `/dev/*`, symlinks, hardlinks, or paths outside `/tmp/arch_rebirth_sim*` | `O_NOFOLLOW`, `lstat`/`fstat`, `(st_dev, st_ino)` TOCTOU pinning |
| `INV-07` | Error codes are never masked (`smartctl` bitmask decoded; `e2fsck -n` requires exit `0`; missing tools report `BLOCKED`) | Explicit exit-code classifiers in audit and simulation code |

## Repository Components

- **Read-Only Audit (`scripts/audit/host_readonly_audit.sh`)**: Captures block topology, SMART health with bitmask decoding, GPT consistency, `dumpe2fs -h` (`resize_inode`), UEFI NVRAM, GRUB references, and system integrity.
- **Simulation Engine (`scripts/simulation/consolidate_sim.py`)**: Isolated virtual-image implementation enforcing Backup Receipt v2 (10 cryptographic/metadata bindings), full baseline validation, 6-state recovery machine, and strict `e2fsck` postconditions.
- **Reference Prototypes (`scripts/prototype/`)**: Sanitized historical scripts from `v0.0.1-poc` with live/destructive execution hard-disabled.

For execution details see [migration-process.md](migration-process.md) and [recovery-state-machine.md](recovery-state-machine.md).
