# Roadmap

This document tracks what has been completed in the Proof of Concept (`v0.0.1-poc`) and outlines planned future development toward a general-purpose, offline Linux migration toolkit.

Future architecture is intended to run **fully offline** and **not require AI at runtime**.

## Completed — Proof of Concept (`v0.0.1-poc`)

- [x] Real-world dual-boot migration.
- [x] Windows partition removal from running Linux.
- [x] GPT validation and migration.
- [x] Kernel partition synchronization.
- [x] Online `ext4` root expansion.
- [x] UEFI/GRUB boot cleanup.
- [x] Dry-run validation.
- [x] Execution state machine and journal.
- [x] Post-migration verification.
- [x] Successful reboot on tested hardware.

## Future Development

### Phase 1 — Universal Scanner

- [ ] Automatic disk discovery.
- [ ] Windows installation detection.
- [ ] Linux partition identification.
- [ ] Filesystem and boot dependency analysis.
- [ ] Multi-disk topology detection.
- [ ] Read-only system compatibility assessment.

### Phase 2 — Migration Planner

- [ ] Automatic partition layout planning.
- [ ] Risk assessment.
- [ ] Protected partition classification.
- [ ] Shared EFI handling.
- [ ] Filesystem capability detection.
- [ ] Human-readable migration plan.

### Phase 3 — Simulation and Safety

- [ ] Virtual disk testing.
- [ ] QEMU-based boot verification.
- [ ] Fault injection.
- [ ] Interrupted migration testing.
- [ ] Power-loss scenario testing.
- [ ] Independent backup verification.
- [ ] Recovery engine.
- [ ] Property-based tests.

### Phase 4 — Universal Execution Engine

- [ ] Remove hardware-specific hardcoding.
- [ ] Support SATA and NVMe devices.
- [ ] Support multiple Linux distributions.
- [ ] Support additional bootloader configurations.
- [ ] Evaluate Btrfs, XFS, LVM, and LUKS.
- [ ] Safe refusal of unsupported configurations.

### Phase 5 — User Experience

- [ ] Lightweight graphical interface.
- [ ] Interactive partition visualization.
- [ ] Guided migration workflow.
- [ ] Clear error reporting.
- [ ] Vietnamese and English documentation.
- [ ] Fully offline operation.
- [ ] Stable public release.
