#!/usr/bin/env bash
# =============================================================================
# ARCH REBIRTH — HISTORICAL PROOF-OF-CONCEPT PROTOTYPE (REFERENCE ONLY)
# Stage 2: Controlled Online Root Expansion (48.33 GiB -> 145.5732 GiB)
# =============================================================================
# WARNING:
# - This script is a sanitized historical prototype from the v0.0.1-poc test
#   performed on a single 256 GB SATA SSD layout.
# - Live and destructive execution is HARD-DISABLED in this public release.
# - All device IDs, disk GUIDs, UUIDs, PARTUUIDs, paths, and hashes below are
#   anonymized placeholders.
#
# Strict 3-phase design preserved for reference:
#   Phase 2A: Write Stage 2 GPT (sda1 & sda6 unchanged; sda7 start unchanged,
#             end expanded to 2048-sector aligned boundary) + full on-disk readback.
#   Phase 2B: Update kernel partition size ONLY via `resizepart` (NO forced reread)
#             and verify exact sysfs sector geometry before touching ext4.
#   Phase 2C: Online ext4 growth via `resize2fs` (NO e2fsck on mounted root, NO shrink).
#             Once journal enters S2_RESIZING_FS, GPT rollback is PERMANENTLY FORBIDDEN.
# =============================================================================

set -euo pipefail

# HARD SAFETY LOCK: Public reference prototype — execution disabled.
echo "ERROR: Historical PoC prototype (reference-only). Direct execution is disabled in this public release." >&2
echo "This script was authored for a single tested partition layout and must NOT be run on real disks." >&2
echo "Use scripts/simulation/consolidate_sim.py for isolated virtual-disk image testing." >&2
exit 125

if [ "$EUID" -eq 0 ]; then
  echo "ERROR: Run as normal user (not root); sudo is invoked per command." >&2
  exit 2
fi

MODE="dry-run"
INTERACTIVE_SUDO=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) MODE="dry-run" ;;
    --apply)
      echo "ERROR: Destructive --apply mode is permanently disabled in the public reference prototype." >&2
      exit 125
      ;;
    --interactive) INTERACTIVE_SUDO=1 ;;
    *)
      echo "Usage: $0 [--dry-run] [--interactive]" >&2
      exit 2
      ;;
  esac
done

# Anonymized placeholders from the v0.0.1-poc reference layout
DISK="/dev/disk/by-id/ata-EXAMPLE_SATA_SSD_256GB_SERIAL000001"
DISK_GUID_EXPECTED="11111111-2222-4333-8444-555555555555"
DATA_UUID_EXPECTED="22222222-2222-4222-8222-222222222221"
DATA_PARTUUID_EXPECTED="00000008-0000-4000-8000-000000000008"
EFI_UUID_EXPECTED="BBBB-0006"
EFI_PARTUUID_EXPECTED="00000006-0000-4000-8000-000000000006"
ROOT_UUID_EXPECTED="11111111-1111-4111-8111-111111111117"
ROOT_PARTUUID_EXPECTED="00000007-0000-4000-8000-000000000007"
TARGET_GPT_EXPECTED_SHA256="REPLACE_WITH_APPROVED_STAGE2_TARGET_SFDISK_SHA256"

REC_DIR="${ARCH_REBIRTH_WORKDIR:-./local-recovery}"
POST_S1_GPT="${REC_DIR}/gpt_post_stage1.sfdisk"
TARGET_GPT="${REC_DIR}/stage2_target.sfdisk"
JOURNAL="${REC_DIR}/operation_journal.json"
LOCKFILE="${REC_DIR}/.stage2.lock"
LOG="${REC_DIR}/stage2_${MODE}_$(date +%Y%m%d_%H%M%S).log"

for bin in sfdisk resizepart resize2fs dumpe2fs blkid udevadm findmnt python3 sha256sum; do
  command -v "$bin" >/dev/null 2>&1 || { echo "ABORT: Required binary missing: ${bin}" >&2; exit 2; }
done

if [ -L "$REC_DIR" ] || [ -L "$TARGET_GPT" ] || [ -L "$POST_S1_GPT" ] || [ -L "$JOURNAL" ] || [ -L "$LOCKFILE" ]; then
  echo "ABORT: Refusing symlink in recovery paths." >&2
  exit 2
fi

[ -f "$POST_S1_GPT" ] || { echo "ABORT: Missing ${POST_S1_GPT}." >&2; exit 2; }
[ -f "$TARGET_GPT" ] || { echo "ABORT: Missing ${TARGET_GPT}." >&2; exit 2; }

ACTUAL_TARGET_SHA256="$(sha256sum "$TARGET_GPT" | awk '{print $1}')"
if [ "$ACTUAL_TARGET_SHA256" != "$TARGET_GPT_EXPECTED_SHA256" ]; then
  echo "ABORT: stage2_target.sfdisk SHA-256 mismatch (${ACTUAL_TARGET_SHA256} != ${TARGET_GPT_EXPECTED_SHA256})." >&2
  exit 1
fi

exec 9>"$LOCKFILE"
if ! flock -n 9; then
  echo "ABORT: Another Stage 2 process holds ${LOCKFILE}." >&2
  exit 1
fi

HAS_CONTROLLING_TTY=0
if [ -r /dev/tty ] && [ -w /dev/tty ] && ( : </dev/tty ) 2>/dev/null; then
  HAS_CONTROLLING_TTY=1
fi

ensure_sudo() {
  if sudo -n true 2>/dev/null; then
    return 0
  fi
  if [ "$INTERACTIVE_SUDO" -eq 1 ] && [ "$HAS_CONTROLLING_TTY" -eq 1 ]; then
    sudo -v </dev/tty >/dev/tty 2>/dev/tty || { echo "ABORT: sudo auth failed." >&2; exit 126; }
    sudo -n true 2>/dev/null || { echo "ABORT: sudo cache unavailable." >&2; exit 126; }
    return 0
  fi
  echo "BLOCKED: sudo password required (run with --interactive on a controlling terminal)." >&2
  exit 126
}

ensure_sudo

exec > >(tee -a "$LOG") 2>&1
echo "=== ARCH REBIRTH STAGE 2 PROTOTYPE (MODE=${MODE}) — $(date -Iseconds) ==="

run_sudo() {
  if ! sudo -n true 2>/dev/null; then
    ensure_sudo
  fi
  sudo -n "$@"
}

read_journal_state() {
  python3 - "$JOURNAL" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
if not p.is_file(): print("MISSING"); sys.exit(0)
try: print(json.loads(p.read_text()).get("state", "UNKNOWN"))
except Exception: print("CORRUPT")
PY
}

update_journal() {
  local new_state="$1"
  local note="$2"
  python3 - "$JOURNAL" "$new_state" "$note" <<'PY'
import datetime, json, os, pathlib, sys
jpath = pathlib.Path(sys.argv[1])
new_state, note = sys.argv[2], sys.argv[3]
data = json.loads(jpath.read_text())
old = data.get("state")
data["state"] = new_state
data.setdefault("history", []).append({
    "from": old, "to": new_state,
    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "note": note,
})
tmp = jpath.with_suffix(".json.tmp")
fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
try:
    os.write(fd, json.dumps(data, indent=2).encode())
    os.fsync(fd)
finally:
    os.close(fd)
os.replace(tmp, jpath)
dfd = os.open(str(jpath.parent), os.O_RDONLY)
try: os.fsync(dfd)
finally: os.close(dfd)
PY
}

# 1. Preconditions: AC online, Stage 1B complete, exact 3-part Stage 1 GPT, UUID/PARTUUID, resize_inode present
CUR_STATE="$(read_journal_state)"
echo "JOURNAL_STATE=${CUR_STATE}"
if [ "$MODE" = "apply" ] && [ "$CUR_STATE" != "S1B_BOOT_CLEANUP_COMPLETE" ]; then
  echo "ABORT: Stage 2 --apply requires S1B_BOOT_CLEANUP_COMPLETE (current=${CUR_STATE})." >&2
  exit 1
fi

AC="$(cat /sys/class/power_supply/AC/online 2>/dev/null || echo 0)"
[ "$AC" = "1" ] || { echo "ABORT: AC power is not online." >&2; exit 1; }
[ -b "$DISK" ] || { echo "ABORT: Target disk ${DISK} not found." >&2; exit 1; }
DISK_REAL="$(readlink -f "$DISK")"
[ "$DISK_REAL" = "/dev/sda" ] || { echo "ABORT: Expected ${DISK} -> /dev/sda, got ${DISK_REAL}." >&2; exit 1; }
[ "$(cat /sys/block/sda/size)"       = "500118192" ] || { echo "ABORT: sda total sectors != 500118192." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda1/start)" = "2048"      ] || { echo "ABORT: sda1 start mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda1/size)"  = "193777664" ] || { echo "ABORT: sda1 size mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda6/start)" = "193779712" ] || { echo "ABORT: sda6 start mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda6/size)"  = "1048576"   ] || { echo "ABORT: sda6 size mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda7/start)" = "194828288" ] || { echo "ABORT: sda7 start mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda7/size)"  = "101351424" ] || { echo "ABORT: sda7 size != 101351424." >&2; exit 1; }
[ "$(findmnt -rn --mountpoint / -o SOURCE)" = "/dev/sda7" ] || { echo "ABORT: / is not /dev/sda7." >&2; exit 1; }
[ "$(findmnt -rn --mountpoint /boot -o SOURCE)" = "/dev/sda6" ] || { echo "ABORT: /boot is not /dev/sda6." >&2; exit 1; }
[ "$(findmnt -rn --mountpoint /data -o SOURCE)" = "/dev/sda1" ] || { echo "ABORT: /data is not /dev/sda1." >&2; exit 1; }
findmnt --verify

verify_all_uuids() {
  local s1_u s1_p s6_u s6_p s7_u s7_p
  s1_u="$(run_sudo blkid -s UUID -o value "${DISK}-part1")"
  s1_p="$(run_sudo blkid -s PARTUUID -o value "${DISK}-part1" | tr '[:upper:]' '[:lower:]')"
  s6_u="$(run_sudo blkid -s UUID -o value "${DISK}-part6")"
  s6_p="$(run_sudo blkid -s PARTUUID -o value "${DISK}-part6" | tr '[:upper:]' '[:lower:]')"
  s7_u="$(run_sudo blkid -s UUID -o value "${DISK}-part7")"
  s7_p="$(run_sudo blkid -s PARTUUID -o value "${DISK}-part7" | tr '[:upper:]' '[:lower:]')"
  [ "$s1_u" = "$DATA_UUID_EXPECTED" ]     || { echo "ABORT: sda1 UUID mismatch." >&2; return 1; }
  [ "$s1_p" = "$DATA_PARTUUID_EXPECTED" ] || { echo "ABORT: sda1 PARTUUID mismatch." >&2; return 1; }
  [ "$s6_u" = "$EFI_UUID_EXPECTED" ]      || { echo "ABORT: sda6 UUID mismatch." >&2; return 1; }
  [ "$s6_p" = "$EFI_PARTUUID_EXPECTED" ]  || { echo "ABORT: sda6 PARTUUID mismatch." >&2; return 1; }
  [ "$s7_u" = "$ROOT_UUID_EXPECTED" ]     || { echo "ABORT: sda7 UUID mismatch." >&2; return 1; }
  [ "$s7_p" = "$ROOT_PARTUUID_EXPECTED" ] || { echo "ABORT: sda7 PARTUUID mismatch." >&2; return 1; }
}
verify_all_uuids
echo "PREFLIGHT_ALL_UUID_PARTUUID_MATCH=PASS"

PRE_BOOT_HASHES="$(sha256sum /boot/EFI/GRUB/grubx64.efi /boot/EFI/BOOT/BOOTX64.EFI /boot/grub/grub.cfg /etc/fstab)"

# Verify ext4 resize_inode, clean state, 4K block size, exact pre-resize block count & UUID
DUMPE_PRE="$(run_sudo dumpe2fs -h "${DISK}-part7")"
echo "$DUMPE_PRE" | grep -Eq "^Filesystem UUID:[[:space:]]+${ROOT_UUID_EXPECTED}$" || { echo "ABORT: Root UUID mismatch." >&2; exit 1; }
echo "$DUMPE_PRE" | grep -Eq "^Block size:[[:space:]]+4096$" || { echo "ABORT: Root ext4 block size != 4096." >&2; exit 1; }
echo "$DUMPE_PRE" | grep -Eq "^Block count:[[:space:]]+12668928$" || { echo "ABORT: Root ext4 pre-resize block count != 12668928." >&2; exit 1; }
echo "$DUMPE_PRE" | grep -Eq "^Filesystem features:.*resize_inode" || { echo "ABORT: ext4 resize_inode feature missing; online grow blocked." >&2; exit 1; }
if echo "$DUMPE_PRE" | grep -iEq "^Filesystem state:.*error"; then
  echo "ABORT: Root ext4 Filesystem state reports errors; online grow blocked." >&2
  exit 1
fi
echo "PREFLIGHT_EXT4_RESIZE_INODE=PASS"

# Verify live GPT matches gpt_post_stage1.sfdisk and target GPT headers/partitions are valid
run_sudo sfdisk --lock=yes -d "$DISK" > "${REC_DIR}/gpt_live_pre_stage2.sfdisk"
run_sudo sfdisk --lock=yes --verify "$DISK"
python3 - "$POST_S1_GPT" "${REC_DIR}/gpt_live_pre_stage2.sfdisk" "$TARGET_GPT" "$DISK_GUID_EXPECTED" "$ROOT_PARTUUID_EXPECTED" <<'PY'
import pathlib, re, sys
def norm(txt):
    h, p = {}, {}
    for l in txt.splitlines():
        l = l.strip()
        if not l: continue
        if ":" in l and "start=" not in l:
            k, v = l.split(":", 1); h[k.strip()] = v.strip()
        else:
            m = re.search(r'-part(\d+)\s*:\s*(.*)$', l)
            if m: p[int(m.group(1))] = re.sub(r'\s+', ' ', m.group(2).strip())
    return h, p
b_h, b_p = norm(pathlib.Path(sys.argv[1]).read_text())
l_h, l_p = norm(pathlib.Path(sys.argv[2]).read_text())
t_h, t_p = norm(pathlib.Path(sys.argv[3]).read_text())
expected_guid = sys.argv[4]
expected_root_puuid = sys.argv[5].upper()
assert l_h.get("label-id") == expected_guid
for k in ("label", "label-id", "unit", "first-lba", "last-lba", "sector-size"):
    assert l_h.get(k) == b_h.get(k), f"Live vs Stage1 header drift on {k}"
    assert t_h.get(k) == l_h.get(k), f"Target vs Live header mismatch on {k}"
assert sorted(l_p.keys()) == [1, 6, 7], f"Live parts != [1,6,7]: {sorted(l_p.keys())}"
assert sorted(t_p.keys()) == [1, 6, 7], f"Target parts != [1,6,7]: {sorted(t_p.keys())}"
for n in (1, 6, 7): assert l_p[n] == b_p[n], f"Stage 1 drift on part{n}"
assert t_p[1] == l_p[1] and t_p[6] == l_p[6], "Stage 2 target must not alter part1 or part6"
expected_p7 = f"start= 194828288, size= 305289216, type=4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709, uuid={expected_root_puuid}"
assert expected_p7 == t_p[7]
print("STAGE2_BASELINE_AND_TARGET_MATCH=PASS")
PY

run_sudo sfdisk --lock=yes --no-act --no-reread --no-tell-kernel --wipe never --wipe-partitions never "$DISK" < "$TARGET_GPT"
if [ "$MODE" != "apply" ]; then
  echo "=== STAGE 2 DRY-RUN PASS (0 bytes written). ==="
  exit 0
fi

# Secondary safety lock before any destructive phase
echo "ABORT: Destructive execution is permanently disabled in this public prototype." >&2
exit 125

# Phase 2A (REFERENCE ONLY): Write Stage 2 GPT + full on-disk readback match
update_journal "S2_ROOT_GPT_PENDING" "Expanding sda7 end sector to 500117503 (305289216 sectors)"
run_sudo sfdisk --lock=yes --no-reread --no-tell-kernel --wipe never --wipe-partitions never \
  --backup --backup-file "${REC_DIR}/sfdisk_pt_sectors_pre_stage2.bak" \
  "$DISK" < "$TARGET_GPT"
update_journal "S2_ROOT_GPT_WRITTEN_PRE_KERNEL" "Stage 2 GPT written; verifying on-disk readback before resizepart"

if ! run_sudo sfdisk --lock=yes --verify "$DISK" || ! run_sudo sfdisk --lock=yes -d "$DISK" > "${REC_DIR}/gpt_on_disk_post_stage2.sfdisk"; then
  update_journal "S2_POST_GPT_READBACK_MISMATCH_HOLD" "sfdisk --verify or dump failed after Stage 2 GPT write"
  echo "STOP: POST-WRITE SFDISK VERIFY/DUMP FAILED. NOT CALLING resizepart/resize2fs. NOT ROLLING BACK." >&2
  exit 1
fi

if ! python3 - "$TARGET_GPT" "${REC_DIR}/gpt_on_disk_post_stage2.sfdisk" <<'PY'
import pathlib, re, sys
def norm(txt):
    h, p = {}, {}
    for l in txt.splitlines():
        l = l.strip()
        if not l: continue
        if ":" in l and "start=" not in l:
            k, v = l.split(":", 1); h[k.strip()] = v.strip()
        else:
            m = re.search(r'-part(\d+)\s*:\s*(.*)$', l)
            if m: p[int(m.group(1))] = re.sub(r'\s+', ' ', m.group(2).strip())
    return h, p
t_h, t_p = norm(pathlib.Path(sys.argv[1]).read_text())
o_h, o_p = norm(pathlib.Path(sys.argv[2]).read_text())
for k in ("label", "label-id", "unit", "first-lba", "last-lba", "sector-size"):
    assert o_h.get(k) == t_h.get(k), f"Header mismatch {k}"
assert sorted(o_p.keys()) == [1, 6, 7], f"On-disk parts != [1,6,7]: {sorted(o_p.keys())}"
for n in (1, 6, 7):
    assert o_p[n] == t_p[n], f"On-disk part{n} mismatch"
print("STAGE2_ON_DISK_GPT_READBACK=PASS")
PY
then
  update_journal "S2_POST_GPT_READBACK_MISMATCH_HOLD" "On-disk GPT readback mismatch"
  echo "STOP: ON-DISK GPT READBACK MISMATCH. NOT CALLING resizepart/resize2fs. NOT ROLLING BACK." >&2
  exit 1
fi

# Phase 2B (REFERENCE ONLY): Update kernel partition size ONLY via resizepart (NO forced reread!)
if ! run_sudo resizepart "$DISK" 7 305289216 || ! run_sudo udevadm settle; then
  update_journal "S2_KERNEL_RESIZEPART_FAILED_HOLD" "resizepart failed; halted without calling resize2fs or rolling back"
  echo "STOP: resizepart FAILED. NOT CALLING resize2fs. NOT ROLLING BACK. NOT REBOOTING." >&2
  exit 1
fi
[ "$(cat /sys/block/sda/sda1/start)" = "2048"      ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda1 start changed"; exit 1; }
[ "$(cat /sys/block/sda/sda1/size)"  = "193777664" ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda1 size changed"; exit 1; }
[ "$(cat /sys/block/sda/sda6/start)" = "193779712" ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda6 start changed"; exit 1; }
[ "$(cat /sys/block/sda/sda6/size)"  = "1048576"   ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda6 size changed"; exit 1; }
[ "$(cat /sys/block/sda/sda7/start)" = "194828288" ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda7 start changed"; exit 1; }
[ "$(cat /sys/block/sda/sda7/size)"  = "305289216" ] || { update_journal "S2_KERNEL_GEOM_MISMATCH_HOLD" "sda7 kernel size != 305289216"; exit 1; }
echo "STAGE2_KERNEL_SIZE_VERIFIED=305289216"

# Phase 2C (REFERENCE ONLY): Online ext4 expansion (POINT OF NO GPT ROLLBACK!)
update_journal "S2_RESIZING_FS" "Starting online resize2fs on mounted /dev/sda7 (GPT rollback PERMANENTLY FORBIDDEN)"
if ! run_sudo resize2fs "${DISK}-part7"; then
  echo "STOP: resize2fs FAILED! JOURNAL IS S2_RESIZING_FS. GPT ROLLBACK IS PERMANENTLY FORBIDDEN. DO NOT REBOOT." >&2
  exit 1
fi

DUMPE_POST="$(run_sudo dumpe2fs -h "${DISK}-part7")"
echo "$DUMPE_POST" | grep -Eq "^Filesystem UUID:[[:space:]]+${ROOT_UUID_EXPECTED}$" || { echo "FAIL: Root UUID mismatch post-resize!" >&2; exit 1; }
echo "$DUMPE_POST" | grep -Eq "^Block size:[[:space:]]+4096$" || { echo "FAIL: Unexpected post-resize block size!" >&2; exit 1; }
echo "$DUMPE_POST" | grep -Eq "^Block count:[[:space:]]+38161152$" || { echo "FAIL: Unexpected post-resize block count!" >&2; exit 1; }
verify_all_uuids
findmnt --verify

POST_BOOT_HASHES="$(sha256sum /boot/EFI/GRUB/grubx64.efi /boot/EFI/BOOT/BOOTX64.EFI /boot/grub/grub.cfg /etc/fstab)"
[ "$POST_BOOT_HASHES" = "$PRE_BOOT_HASHES" ] || { echo "FAIL: /boot or /etc/fstab hash changed during Stage 2!" >&2; exit 1; }
echo "POST_STAGE2_BOOT_FSTAB_UUID_INTEGRITY=PASS"

update_journal "S3_FS_RESIZED" "Root ext4 expanded online to 38161152 4K blocks (145.5732 GiB); UUID & PARTUUID preserved"
lsblk -f -o NAME,SIZE,FSTYPE,LABEL,UUID,PARTUUID,PARTTYPE,MOUNTPOINTS "$DISK"
df -hT / /boot /data
echo "=== STAGE 2 COMPLETE ==="
