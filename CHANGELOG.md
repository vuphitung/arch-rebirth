# Changelog

All notable changes to ARCH REBIRTH are documented in this file.

## [v0.0.1-poc] — 2026-12-11

- Initial real-world proof of concept on a Windows–Arch Linux dual-boot laptop (Dell Latitude E7470, 256 GB SATA SSD, UEFI/GPT/GRUB/ext4).
- Successful Windows-to-Linux-only migration directly from a running Linux environment without a Live USB or OS reinstall.
- Online `ext4` root expansion (`48.33 GiB` → `145.57 GiB`) and creation of a `92.4 GiB` `/data` partition.
- GPT geometry, UUID/PARTUUID, and UEFI/GRUB boot integrity verification.
- Isolated virtual-image simulation engine, 12-class backup/restore drill tests, and initial public documentation.
- Sanitized historical prototype scripts published with live/destructive execution disabled.
