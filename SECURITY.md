# Security & Safety Policy

## Experimental Status

ARCH REBIRTH (`v0.0.1-poc`) is an **experimental proof of concept**. Partition table modification, kernel partition synchronization, bootloader cleanup, and online filesystem resizing are inherently destructive operations capable of causing permanent data loss or an unbootable system.

## Do Not Run Prototypes on Real Systems

- Scripts in `scripts/prototype/` were written for a single tested 256 GB SATA SSD layout and have **live/destructive execution hard-disabled** in this public repository.
- Do **not** remove the safety locks or run prototype scripts on production or personal hardware.
- During further development and auditing, test exclusively on isolated virtual disk images (e.g., via `scripts/simulation/consolidate_sim.py` under `/tmp/arch_rebirth_sim*` or disposable virtual machines).
- Any future real-hardware migration should require an independent, verified backup and an independent recovery medium (such as a Live USB).

## Reporting Safety Bugs or Security Issues

If you discover a safety flaw (such as a rollback hazard, path/symlink/TOCTOU weakness, partition geometry edge case, or accidental destructive execution path):

1. Open a GitHub Issue on this repository with reproduction steps on a synthetic disk image (never include personal disk serials, real UUIDs, or private logs).
2. For sensitive security reports that should not be posted publicly first, use GitHub's private vulnerability reporting (Security Advisories) if enabled on the repository, or contact the repository maintainer via GitHub.
