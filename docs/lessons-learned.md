# Lessons Learned

Real-world engineering issues encountered during `v0.0.1-poc` and how each was resolved.

## 1. Historical SMART Warnings (`smartctl` Exit Code 32 / Bit 5)

- **What happened:** Running `smartctl -a/-x` on the 256 GB SATA SSD exited with code `32` (`0x20`) even though `SMART overall-health self-assessment` reported `PASSED`, wear was `14%`, and bad-block/CRC counts were `0`.
- **Root cause:** `smartctl(8)` returns an 8-bit bitmask. Bit 5 (`32`) means at least one pre-fail attribute (`ID 195 Cumulativ_Corrected_ECC`) had `VALUE <= THRESH` in the past (`FAIL=Past`). Naive `if [ $rc -ne 0 ]` checks either misclassified this as a command failure or encouraged people to ignore non-zero exit codes.
- **Mitigation:** Implemented an explicit 8-bit `decode_smartctl_rc()` classifier in [`scripts/audit/host_readonly_audit.sh`](../scripts/audit/host_readonly_audit.sh) that distinguishes `BLOCKED` (permission denied), `FAIL` (bits 0–4: parse/open/SMART error/failing disk/active prefail), and `WARN` (bits 5–7: historical prefail/logs), cross-checked against kernel SATA/I/O logs across recent boots.

## 2. Interactive `sudo` and `stdout` Redirection (`exec > >(tee ...)`)

- **What happened:** Redirecting stdout/stderr through process substitution (`exec > >(tee -a "$LOG") 2>&1`) before authenticating `sudo` caused password prompts to break or hang when combined with stdin redirects (`sfdisk < target.sfdisk`).
- **Root cause:** Once stdout/stderr are attached to a pipe (`tee`), terminal detection and interactive `sudo` prompts behave inconsistently, and redirecting stdin to a file prevents `sudo` from reading a password unless explicitly bound to `/dev/tty`.
- **Mitigation:** Authenticate `sudo` once **before** `exec > >(tee ...)` by verifying `/dev/tty` readability/writability and calling `sudo -v </dev/tty >/dev/tty 2>/dev/tty`, then invoking every privileged command via `sudo -n` (with re-authentication fallback if the credential cache expires).

## 3. Kernel vs. On-Disk GPT Synchronization on a Mounted Root Disk

- **What happened / Risk:** Standard tools like `partprobe` or `sfdisk` default reread issue `BLKRRPART`, which fails (`EBUSY`) or is unsafe while `/` (`sda7`) and `/boot` (`sda6`) are mounted on the same disk.
- **Mitigation:**
  - Always pass `--lock=yes --no-reread --no-tell-kernel --wipe never --wipe-partitions never` to `sfdisk`, then verify the on-disk GPT via `sfdisk --verify` and full `sfdisk -d` readback **before** notifying the kernel.
  - In Stage 1 (removing/adding only unmounted partitions 1..5), use targeted `partx -d --nr 1:5` and `partx -a --nr 1` followed by `udevadm settle`, then confirm exact `/sys/block/sda/*` geometry and `/dev/disk/by-partuuid/*` resolution.
  - In Stage 2 (growing mounted `sda7`), use `resizepart "$DISK" 7 <sectors>` (verified to take 512-byte sectors on `util-linux`) and verify `/sys/block/sda/sda7/size` before running online `resize2fs`.

## 4. Linux `fs.protected_regular=1` Breaking `grub-mkconfig`

- **What happened:** During the first Stage 1B apply run, `sudo grub-mkconfig -o "$TMP_GRUB"` failed on line 339 (`cat ${grub_cfg}.new > ${grub_cfg}`) with:
  ```text
  /usr/bin/grub-mkconfig: line 339: /tmp/grub.cfg.stage1b.XXXXXX: Permission denied
  ```
- **Root cause:** The script had created the temporary file with `mktemp` as the unprivileged user directly inside world-writable sticky `/tmp` (`1777`). With kernel hardening `fs.protected_regular=1`, `root` is forbidden from opening a regular file owned by another user with `O_CREAT` in a world-writable sticky directory.
- **Mitigation:** Never weaken `fs.protected_regular` or use `chmod 777`. Instead, create a private root-owned temporary directory via `sudo mktemp -d /tmp/arch_rebirth_grub.XXXXXX` + `sudo chmod 0700`, write `grub.cfg` inside it, validate with `grub-script-check`, and install atomically onto FAT32 `/boot/grub/grub.cfg`. Make `Boot0000` deletion idempotent so re-running after a partial failure resumes cleanly.

## 5. Preventing Destructive GPT Rollback After Filesystem Expansion

- **What happened / Risk:** Early designs assumed restoring the pre-migration GPT backup (`sfdisk < backup`) was always a safe rollback. In reality, once `resize2fs` starts writing group descriptors or metadata beyond the original partition end sector, restoring the smaller GPT partition boundary truncates and corrupts the `ext4` filesystem.
- **Mitigation:** Introduced a durable `fsync`-backed JSON operation journal and strict state machine ([recovery-state-machine.md](recovery-state-machine.md)). Entering `S2_RESIZING_FS` permanently forbids GPT rollback. As defense-in-depth in the simulation engine, `rollback_gpt_from_backup()` also inspects live `ext4` geometry via `dumpe2fs -h` and refuses rollback if `live_fs_bytes > backup_partition_bytes`, even if the journal was tampered.
