# ARCH REBIRTH

**Remove Windows. Reclaim your disk. Keep your Linux.**

An experimental Linux migration toolkit for converting a Windows–Linux dual-boot system into a Linux-only installation directly from a running Linux environment.

## Overview

ARCH REBIRTH explores safe, verifiable in-place conversion of a Windows–Linux dual-boot disk to Linux-only without reinstalling Linux:

- Remove Windows partitions and Windows Boot Manager from an existing dual-boot layout.
- Reclaim freed disk space for Linux.
- Expand an existing `ext4` root filesystem online.
- Preserve Linux EFI boot components, UUIDs, PARTUUIDs, partition start boundaries, and existing desktop/system configuration.
- Avoid reinstalling Linux where supported.

## Proof of Concept

Verified on a single tested machine during `v0.0.1-poc`:

- **Device:** Dell Latitude E7470
- **CPU:** Intel Core i7-6600U
- **RAM:** 8 GB
- **SSD:** 256 GB SATA SSD
- **OS:** Arch Linux
- **Partition table:** GPT
- **Boot mode:** UEFI
- **Bootloader:** GRUB
- **Filesystem:** `ext4`
- **Root expansion:** `48.33 GiB` → `145.57 GiB` (online `resize2fs`)
- **New data partition:** `92.4 GiB` (`/data`, `ext4`)
- **Result:** Successful migration, boot cleanup, and post-migration reboots on the tested hardware with no observed Linux data loss in verified scopes.

## Current Status

**Experimental Proof of Concept — `v0.0.1-poc`.**

The current implementation demonstrates a successful migration on one specific hardware and partition layout. It is **not** yet a universal migration utility.

## Safety

- Partition modification can cause permanent data loss or boot failure.
- The prototype scripts under [`scripts/prototype/`](scripts/prototype/) are preserved for **technical reference only** and have live/destructive execution hard-disabled in this public repository.
- Only [`scripts/simulation/consolidate_sim.py`](scripts/simulation/consolidate_sim.py) and [`tests/`](tests/) are intended to be executed, strictly against isolated virtual disk images under `/tmp/arch_rebirth_sim*`.
- An independent verified backup and an independent recovery environment (such as a Live USB) are strongly recommended before any real disk modification.
- No guarantee of universal compatibility or zero data loss is provided.

See [SECURITY.md](SECURITY.md) for safety guidelines and reporting.

## Repository Layout

- [`scripts/audit/`](scripts/audit/) — Read-only host hardware, SMART, GPT, ext4, and boot audit reference script.
- [`scripts/simulation/`](scripts/simulation/) — Isolated virtual-image simulation engine with state machine and rollback guards.
- [`scripts/prototype/`](scripts/prototype/) — Sanitized historical PoC scripts (execution disabled).
- [`tests/`](tests/) — Automated simulation, 12-class backup/restore drill, and optional QEMU/OVMF test harness.
- [`examples/`](examples/) — Anonymized GPT dumps (`sfdisk`) and execution journal examples.
- [`docs/`](docs/) — [Architecture](docs/architecture.md), [Migration Process](docs/migration-process.md), [Recovery State Machine](docs/recovery-state-machine.md), [Case Study](docs/case-study.md), and [Lessons Learned](docs/lessons-learned.md).

## Roadmap

See [ROADMAP.md](ROADMAP.md) for completed milestones and planned phases toward a universal offline migration toolkit.

## License

Released under the [MIT License](LICENSE).
