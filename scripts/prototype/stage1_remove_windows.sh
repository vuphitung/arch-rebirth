#!/usr/bin/env bash
# =============================================================================
# ARCH REBIRTH — HISTORICAL PROOF-OF-CONCEPT PROTOTYPE (REFERENCE ONLY)
# Stage 1: Remove Windows Partitions & Create /data (92.40 GiB)
# =============================================================================
# WARNING:
# - This script is a sanitized historical prototype from the v0.0.1-poc test
#   performed on a single 256 GB SATA SSD dual-boot layout.
# - It is NOT a universal migration tool.
# - Live and destructive execution is HARD-DISABLED in this public release to
#   prevent accidental execution against real storage hardware.
# - All device IDs, disk GUIDs, UUIDs, PARTUUIDs, paths, and hashes below are
#   anonymized placeholders.
#
# Preserved technical patterns for reference:
# - Exclusive flock concurrency guard.
# - Controlling-TTY interactive sudo auth BEFORE stdout tee redirection.
# - Durable atomic JSON operation journal with fsync + directory fsync.
# - Strict state-machine entry guard (S0_PRE_GPT only).
# - Full 7-partition GPT baseline verification + protected partition checks.
# - sfdisk --no-reread --no-tell-kernel --wipe never + full on-disk readback.
# - Targeted kernel sync via partx -d / partx -a for unmounted partitions only.
# - Anti-stale, anti-automount, swap/holder, and PARTUUID+UUID verification.
# =============================================================================

set -euo pipefail

# HARD SAFETY LOCK: Public reference prototype — execution disabled.
echo "ERROR: Historical PoC prototype (reference-only). Direct execution is disabled in this public release." >&2
echo "This script was authored for a single tested partition layout and must NOT be run on real disks." >&2
echo "Use scripts/simulation/consolidate_sim.py for isolated virtual-disk image testing." >&2
exit 125

if [ "$EUID" -eq 0 ]; then
  echo "ERROR: Do NOT run this script as root. Run as normal user; sudo is invoked per command." >&2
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
EFI_UUID_EXPECTED="BBBB-0006"
ROOT_UUID_EXPECTED="11111111-1111-4111-8111-111111111117"
NEW_DATA_PARTUUID="00000008-0000-4000-8000-000000000008"
NEW_DATA_DEV="/dev/disk/by-partuuid/${NEW_DATA_PARTUUID}"
TARGET_GPT_EXPECTED_SHA256="REPLACE_WITH_APPROVED_STAGE1_TARGET_SFDISK_SHA256"
DATA_OWNER="${USER:-linuxuser}"

REC_DIR="${ARCH_REBIRTH_WORKDIR:-./local-recovery}"
BASELINE_GPT="${REC_DIR}/gpt_baseline_pre_stage1.sfdisk"
TARGET_GPT="${REC_DIR}/stage1_target.sfdisk"
JOURNAL="${REC_DIR}/operation_journal.json"
LOCKFILE="${REC_DIR}/.stage1.lock"
LOG="${REC_DIR}/stage1_${MODE}_$(date +%Y%m%d_%H%M%S).log"

if [ -L "$REC_DIR" ] || [ -L "$TARGET_GPT" ] || [ -L "$BASELINE_GPT" ] || [ -L "$JOURNAL" ] || [ -L "$LOCKFILE" ]; then
  echo "ABORT: Refusing symlink in recovery paths." >&2
  exit 2
fi
mkdir -p "$REC_DIR"

# Exclusive flock preventing concurrent Stage 1 runs
exec 9>"$LOCKFILE"
if ! flock -n 9; then
  echo "ABORT: Another Stage 1 process already holds lock ${LOCKFILE}." >&2
  exit 1
fi

# Verify reviewed stage1_target.sfdisk SHA-256 is byte-for-byte unchanged
ACTUAL_TARGET_SHA256="$(sha256sum "$TARGET_GPT" | awk '{print $1}')"
if [ "$ACTUAL_TARGET_SHA256" != "$TARGET_GPT_EXPECTED_SHA256" ]; then
  echo "ABORT: stage1_target.sfdisk SHA-256 mismatch (${ACTUAL_TARGET_SHA256} != ${TARGET_GPT_EXPECTED_SHA256})." >&2
  exit 1
fi

# Authenticate sudo via controlling /dev/tty BEFORE stdout/stderr tee redirect
HAS_CONTROLLING_TTY=0
if [ -r /dev/tty ] && [ -w /dev/tty ] && ( : </dev/tty ) 2>/dev/null; then
  HAS_CONTROLLING_TTY=1
fi

ensure_sudo() {
  if sudo -n true 2>/dev/null; then
    return 0
  fi
  if [ "$INTERACTIVE_SUDO" -eq 1 ] && [ "$HAS_CONTROLLING_TTY" -eq 1 ]; then
    sudo -v </dev/tty >/dev/tty 2>/dev/tty || {
      echo "ABORT: sudo authentication failed." >&2
      exit 126
    }
    sudo -n true 2>/dev/null || {
      echo "ABORT: sudo credential cache unavailable after sudo -v." >&2
      exit 126
    }
    return 0
  fi
  echo "BLOCKED: sudo password required (run with --interactive on a controlling terminal)." >&2
  exit 126
}

ensure_sudo

exec > >(tee -a "$LOG") 2>&1
echo "=== ARCH REBIRTH STAGE 1 PROTOTYPE (MODE=${MODE}) — $(date -Iseconds) ==="
echo "LOG=${LOG}"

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
if not p.is_file():
    print("MISSING")
    sys.exit(0)
try:
    d = json.loads(p.read_text(encoding="utf-8"))
    print(d.get("state", "UNKNOWN"))
except Exception:
    print("CORRUPT")
PY
}

update_journal() {
  local new_state="$1"
  local note="$2"
  python3 - "$JOURNAL" "$new_state" "$note" <<'PY'
import datetime, json, os, pathlib, sys
jpath = pathlib.Path(sys.argv[1])
new_state, note = sys.argv[2], sys.argv[3]
data = json.loads(jpath.read_text(encoding="utf-8"))
old_state = data.get("state")
data["state"] = new_state
data.setdefault("history", []).append({
    "from": old_state,
    "to": new_state,
    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    "note": note,
})
tmp = jpath.with_suffix(".json.tmp")
fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
try:
    os.write(fd, json.dumps(data, indent=2).encode("utf-8"))
    os.fsync(fd)
finally:
    os.close(fd)
os.replace(tmp, jpath)
# fsync parent directory so journal rename is durable
dfd = os.open(str(jpath.parent), os.O_RDONLY)
try:
    os.fsync(dfd)
finally:
    os.close(dfd)
PY
}

check_unmounted_no_holders_no_swap() {
  local dev="$1"
  local sys_part="$2"
  if findmnt -rn --source "$dev" >/dev/null 2>&1; then
    echo "ABORT: Device ${dev} is currently mounted!" >&2
    return 1
  fi
  local real_dev
  real_dev="$(readlink -f "$dev")"
  if findmnt -rn --source "$real_dev" >/dev/null 2>&1; then
    echo "ABORT: Resolved device ${real_dev} is currently mounted!" >&2
    return 1
  fi
  if swapon --show=NAME --noheadings 2>/dev/null | grep -Fxq "$real_dev"; then
    echo "ABORT: Device ${real_dev} is active swap!" >&2
    return 1
  fi
  if [ -d "/sys/block/sda/${sys_part}/holders" ] && [ -n "$(ls -A "/sys/block/sda/${sys_part}/holders")" ]; then
    echo "ABORT: Device /dev/${sys_part} has active kernel holders (dm/md/lvm)!" >&2
    return 1
  fi
  return 0
}

check_data_mountpoint_clean() {
  if findmnt -rn --mountpoint /data >/dev/null 2>&1; then
    echo "ABORT: /data is already mounted!" >&2
    return 1
  fi
  if [ -L /data ]; then
    echo "ABORT: /data is a symlink!" >&2
    return 1
  fi
  if [ -e /data ]; then
    if [ ! -d /data ]; then
      echo "ABORT: /data exists and is not a directory!" >&2
      return 1
    fi
    if [ -n "$(ls -A /data)" ]; then
      echo "ABORT: /data already contains files! Refusing to mount over existing data." >&2
      return 1
    fi
  fi
  if awk '$1 !~ /^[[:space:]]*#/ && NF >= 2 && $2 == "/data" {found=1} END {exit !found}' /etc/fstab; then
    echo "ABORT: Conflicting /data entry already exists in /etc/fstab!" >&2
    return 1
  fi
  return 0
}

# =====================================================================
# STEP 1: EXECUTION STATE GUARD & FULL 7-PARTITION BASELINE CHECK
# =====================================================================
echo "[1/6] Checking operation journal state, AC power, mounts, holders, swap, /data, and full 7-part baseline..."
CUR_STATE="$(read_journal_state)"
echo "JOURNAL_STATE=${CUR_STATE}"
if [ "$CUR_STATE" != "S0_PRE_GPT" ]; then
  echo "ABORT: Stage 1 may ONLY start from S0_PRE_GPT (current state=${CUR_STATE})." >&2
  exit 1
fi

AC="$(cat /sys/class/power_supply/AC/online 2>/dev/null || echo 0)"
[ "$AC" = "1" ] || { echo "ABORT: AC power is not online (AC=${AC})." >&2; exit 1; }
[ -b "$DISK" ] || { echo "ABORT: Target disk ${DISK} not found." >&2; exit 1; }
[ -f "$TARGET_GPT" ] || { echo "ABORT: Missing ${TARGET_GPT}." >&2; exit 1; }
[ -f "$BASELINE_GPT" ] || { echo "ABORT: Missing ${BASELINE_GPT}." >&2; exit 1; }

DISK_REAL="$(readlink -f "$DISK")"
[ "$DISK_REAL" = "/dev/sda" ] || { echo "ABORT: Expected ${DISK} -> /dev/sda, got ${DISK_REAL}." >&2; exit 1; }

for n in 1 2 3 4 5; do
  if [ -b "${DISK}-part${n}" ]; then
    check_unmounted_no_holders_no_swap "${DISK}-part${n}" "sda${n}"
  fi
done

check_data_mountpoint_clean

# Verify exact live sda6 & sda7 sectors, mountpoints, and filesystem UUIDs
[ "$(cat /sys/block/sda/sda6/start)" = "193779712" ] || { echo "ABORT: sda6 start mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda6/size)"  = "1048576"   ] || { echo "ABORT: sda6 size mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda7/start)" = "194828288" ] || { echo "ABORT: sda7 start mismatch." >&2; exit 1; }
[ "$(cat /sys/block/sda/sda7/size)"  = "101351424" ] || { echo "ABORT: sda7 size mismatch." >&2; exit 1; }
[ "$(findmnt -rn --mountpoint /boot -o SOURCE)" = "/dev/sda6" ] || { echo "ABORT: /boot is not /dev/sda6." >&2; exit 1; }
[ "$(findmnt -rn --mountpoint / -o SOURCE)"     = "/dev/sda7" ] || { echo "ABORT: / is not /dev/sda7." >&2; exit 1; }
[ "$(run_sudo blkid -s UUID -o value "${DISK}-part6")" = "$EFI_UUID_EXPECTED" ] || { echo "ABORT: Live sda6 UUID mismatch." >&2; exit 1; }
[ "$(run_sudo blkid -s UUID -o value "${DISK}-part7")" = "$ROOT_UUID_EXPECTED" ] || { echo "ABORT: Live sda7 UUID mismatch." >&2; exit 1; }
echo "PREFLIGHT_SDA6_SDA7_UUID_MATCH=PASS"

# Capture live GPT & verify ENTIRE 7-partition baseline (Disk GUID + all 7 entries + attrs)
run_sudo sfdisk --lock=yes -d "$DISK" > "${REC_DIR}/gpt_live_pre_stage1.sfdisk"
run_sudo sfdisk --lock=yes --verify "$DISK"

python3 - "$BASELINE_GPT" "${REC_DIR}/gpt_live_pre_stage1.sfdisk" "$TARGET_GPT" "$DISK_GUID_EXPECTED" <<'PY'
import pathlib, re, sys

def norm_dump(txt):
    hdrs = {}
    parts = {}
    for raw in txt.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ":" in line and "start=" not in line:
            k, v = line.split(":", 1)
            hdrs[k.strip()] = v.strip()
        else:
            m = re.search(r'-part(\d+)\s*:\s*(.*)$', line)
            if m:
                parts[int(m.group(1))] = re.sub(r'\s+', ' ', m.group(2).strip())
    return hdrs, parts

b_h, b_p = norm_dump(pathlib.Path(sys.argv[1]).read_text())
l_h, l_p = norm_dump(pathlib.Path(sys.argv[2]).read_text())
t_h, t_p = norm_dump(pathlib.Path(sys.argv[3]).read_text())
expected_guid = sys.argv[4]

assert l_h.get("label-id") == expected_guid, f"Disk GUID mismatch: {l_h}"
assert l_h.get("first-lba") == b_h.get("first-lba") and l_h.get("last-lba") == b_h.get("last-lba"), "LBA bounds mismatch"
assert set(l_p.keys()) == {1, 2, 3, 4, 5, 6, 7}, f"Live partitions != 1..7: {sorted(l_p.keys())}"
for n in range(1, 8):
    assert l_p[n] == b_p[n], f"Baseline drift on part{n}:\n live={l_p[n]}\n base={b_p[n]}"
assert sorted(t_p.keys()) == [1, 6, 7], f"Target partitions != [1,6,7]: {sorted(t_p.keys())}"
assert t_p[6] == l_p[6], f"Target part6 differs from live:\n tgt={t_p[6]}\n live={l_p[6]}"
assert t_p[7] == l_p[7], f"Target part7 differs from live:\n tgt={t_p[7]}\n live={l_p[7]}"
print("FULL_7_PARTITION_BASELINE_AND_PROTECTED_MATCH=PASS")
PY

# =====================================================================
# STEP 2: DRY-RUN (Zero writes, zero destructive commands)
# =====================================================================
echo "[2/6] Running sfdisk --lock=yes --no-act --no-reread --no-tell-kernel --wipe never --wipe-partitions never..."
run_sudo sfdisk --lock=yes --no-act --no-reread --no-tell-kernel --wipe never --wipe-partitions never "$DISK" < "$TARGET_GPT"

if [ "$MODE" != "apply" ]; then
  echo "=== DRY-RUN PASS: 0 bytes written, 0 destructive commands executed. ==="
  exit 0
fi

# Secondary safety lock before any destructive phase
echo "ABORT: Destructive execution is permanently disabled in this public prototype." >&2
exit 125

# =====================================================================
# STEP 3 (REFERENCE ONLY): DURABLE JOURNAL + WRITE STAGE 1 GPT
# =====================================================================
echo "[3/6] Persisting journal S1_GPT_WRITE_PENDING, backing up GPT sectors & writing Stage 1 GPT..."
update_journal "S1_GPT_WRITE_PENDING" "Full 7-part baseline verified; about to write Stage 1 GPT"

run_sudo sfdisk --lock=yes --no-reread --no-tell-kernel --wipe never --wipe-partitions never \
  --backup --backup-file "${REC_DIR}/sfdisk_pt_sectors_pre_stage1.bak" \
  "$DISK" < "$TARGET_GPT"

update_journal "S1_STAGE1_GPT_WRITTEN_PRE_KERNEL_SYNC" "Stage 1 GPT written on disk; verifying full on-disk readback before kernel update"
run_sudo sfdisk --lock=yes --verify "$DISK"

# Full on-disk GPT readback match against approved target BEFORE partx/format
run_sudo sfdisk --lock=yes -d "$DISK" > "${REC_DIR}/gpt_on_disk_post_write.sfdisk"
if ! python3 - "$TARGET_GPT" "${REC_DIR}/gpt_on_disk_post_write.sfdisk" <<'PY'
import pathlib, re, sys

def norm_dump(txt):
    hdrs = {}
    parts = {}
    for raw in txt.splitlines():
        line = raw.strip()
        if not line:
            continue
        if ":" in line and "start=" not in line:
            k, v = line.split(":", 1)
            hdrs[k.strip()] = v.strip()
        else:
            m = re.search(r'-part(\d+)\s*:\s*(.*)$', line)
            if m:
                parts[int(m.group(1))] = re.sub(r'\s+', ' ', m.group(2).strip())
    return hdrs, parts

t_h, t_p = norm_dump(pathlib.Path(sys.argv[1]).read_text())
o_h, o_p = norm_dump(pathlib.Path(sys.argv[2]).read_text())

for k in ("label", "label-id", "unit", "first-lba", "last-lba", "sector-size"):
    assert o_h.get(k) == t_h.get(k), f"Header mismatch on {k}: on_disk={o_h.get(k)} expected={t_h.get(k)}"
assert sorted(o_p.keys()) == [1, 6, 7], f"On-disk partition set != [1,6,7]: {sorted(o_p.keys())}"
for n in (1, 6, 7):
    assert o_p[n] == t_p[n], f"On-disk part{n} mismatch:\n on_disk={o_p[n]}\n target ={t_p[n]}"
print("POST_GPT_FULL_ON_DISK_READBACK_MATCH=PASS")
PY
then
  update_journal "S1_POST_GPT_READBACK_MISMATCH_HOLD" "On-disk GPT readback did not match approved target; halted without partx, format, or rollback"
  echo "STOP: ON-DISK GPT READBACK MISMATCH. NOT UPDATING KERNEL. NOT FORMATTING. NOT ROLLING BACK." >&2
  exit 1
fi

# Re-verify live sda6 & sda7 filesystem UUIDs are intact after GPT write
[ "$(run_sudo blkid -s UUID -o value "${DISK}-part6")" = "$EFI_UUID_EXPECTED" ] || {
  update_journal "S1_POST_GPT_UUID_MISMATCH_HOLD" "sda6 UUID check failed after GPT write"
  echo "STOP: sda6 UUID mismatch after GPT write!" >&2
  exit 1
}
[ "$(run_sudo blkid -s UUID -o value "${DISK}-part7")" = "$ROOT_UUID_EXPECTED" ] || {
  update_journal "S1_POST_GPT_UUID_MISMATCH_HOLD" "sda7 UUID check failed after GPT write"
  echo "STOP: sda7 UUID mismatch after GPT write!" >&2
  exit 1
}
echo "POST_GPT_SDA6_SDA7_UUID_MATCH=PASS"

# =====================================================================
# STEP 4 (REFERENCE ONLY): UPDATE KERNEL TABLE FOR UNMOUNTED 1..5
# =====================================================================
echo "[4/6] Updating kernel partition table for unmounted partitions 1..5 via partx..."
if ! run_sudo partx -d --nr 1:5 "$DISK" || ! run_sudo partx -a --nr 1 "$DISK" || ! run_sudo udevadm settle; then
  update_journal "S1_KERNEL_SYNC_FAILED_HOLD" "GPT written but partx kernel sync failed; halted safely without formatting or rollback"
  echo "STOP: GPT WAS WRITTEN BUT KERNEL PARTITION UPDATE FAILED." >&2
  exit 1
fi

# =====================================================================
# STEP 5 (REFERENCE ONLY): STRICT ANTI-STALE / PARTUUID CHECK
# =====================================================================
echo "[5/6] Verifying kernel geometry, PARTUUID, non-stale path, holders, swap, and anti-automount..."
verify_fail() {
  update_journal "S1_KERNEL_VERIFY_FAILED_HOLD" "$1"
  echo "STOP: POST-PARTX VERIFICATION FAILED ($1)." >&2
  exit 1
}

verify_new_data_target() {
  [ -b "$NEW_DATA_DEV" ] || verify_fail "New PARTUUID device node ${NEW_DATA_DEV} not present"
  local new_real live_puuid
  new_real="$(readlink -f "$NEW_DATA_DEV")"
  [ "$new_real" = "/dev/sda1" ] || verify_fail "${NEW_DATA_DEV} resolved to ${new_real}, expected /dev/sda1"
  [ "$(cat /sys/block/sda/sda1/start)" = "2048"      ] || verify_fail "Kernel sda1 start != 2048"
  [ "$(cat /sys/block/sda/sda1/size)"  = "193777664" ] || verify_fail "Kernel sda1 size != 193777664"
  for n in 2 3 4 5; do
    [ ! -e "/sys/block/sda/sda${n}" ] || verify_fail "Kernel still exposes deleted sda${n}"
  done
  [ "$(cat /sys/block/sda/sda6/start)" = "193779712" ] || verify_fail "Post-GPT sda6 start changed"
  [ "$(cat /sys/block/sda/sda6/size)"  = "1048576"   ] || verify_fail "Post-GPT sda6 size changed"
  [ "$(cat /sys/block/sda/sda7/start)" = "194828288" ] || verify_fail "Post-GPT sda7 start changed"
  [ "$(cat /sys/block/sda/sda7/size)"  = "101351424" ] || verify_fail "Post-GPT sda7 size changed"
  live_puuid="$(run_sudo blkid -s PARTUUID -o value "$NEW_DATA_DEV" | tr '[:upper:]' '[:lower:]')"
  [ "$live_puuid" = "$NEW_DATA_PARTUUID" ] || verify_fail "PARTUUID mismatch: got ${live_puuid}"
  check_unmounted_no_holders_no_swap "$NEW_DATA_DEV" "sda1" || verify_fail "Target sda1 mounted, swap, or has holders"
}

verify_new_data_target

# =====================================================================
# STEP 6 (REFERENCE ONLY): FORMAT /data, MOUNT, VERIFY BEFORE CHOWN
# =====================================================================
echo "[6/6] Re-verifying target before wipefs & mkfs.ext4 on ${NEW_DATA_DEV}..."
verify_new_data_target
run_sudo wipefs -a "$NEW_DATA_DEV"

verify_new_data_target
run_sudo mkfs.ext4 -L arch-data "$NEW_DATA_DEV"
run_sudo e2fsck -f -n "$NEW_DATA_DEV"
run_sudo udevadm settle

DATA_UUID="$(run_sudo blkid -s UUID -o value "$NEW_DATA_DEV")"
[ -n "$DATA_UUID" ] || { echo "ABORT: Empty new /data UUID." >&2; exit 1; }
[ "$DATA_UUID" != "$ROOT_UUID_EXPECTED" ] || { echo "ABORT: DATA_UUID collided with root UUID!" >&2; exit 1; }

check_data_mountpoint_clean
run_sudo mkdir -p /data
[ ! -L /data ] && [ -d /data ] && [ -z "$(ls -A /data)" ] || { echo "ABORT: /data cleanliness check failed after mkdir!" >&2; exit 1; }

printf '\n# /dev/sda1 (Arch Data - Stage 1)\nUUID=%s\t/data\text4\trw,noatime,nofail\t0 2\n' "$DATA_UUID" | run_sudo tee -a /etc/fstab >/dev/null
findmnt --verify --verbose
run_sudo mount /data

MNT_SRC="$(findmnt -rn --mountpoint /data -o SOURCE)"
MNT_FS="$(findmnt -rn --mountpoint /data -o FSTYPE)"
MNT_UUID="$(findmnt -rn --mountpoint /data -o UUID)"
MNT_PUUID="$(findmnt -rn --mountpoint /data -o PARTUUID | tr '[:upper:]' '[:lower:]')"
[ "$MNT_SRC" = "/dev/sda1" ] || { echo "ABORT: /data SOURCE=${MNT_SRC} != /dev/sda1" >&2; exit 1; }
[ "$MNT_FS" = "ext4" ] || { echo "ABORT: /data FSTYPE=${MNT_FS} != ext4" >&2; exit 1; }
[ "$MNT_UUID" = "$DATA_UUID" ] || { echo "ABORT: /data UUID=${MNT_UUID} != ${DATA_UUID}" >&2; exit 1; }
[ "$MNT_PUUID" = "$NEW_DATA_PARTUUID" ] || { echo "ABORT: /data PARTUUID=${MNT_PUUID} != ${NEW_DATA_PARTUUID}" >&2; exit 1; }

run_sudo chown "${DATA_OWNER}:${DATA_OWNER}" /data

update_journal "S1_DATA_FORMATTED_AND_MOUNTED" "Windows removed; /data verified & mounted; sda6/sda7 unchanged"

echo "=== STAGE 1 POST-CHECK ==="
run_sudo sfdisk --lock=yes -d "$DISK" > "${REC_DIR}/gpt_post_stage1.sfdisk"
lsblk -f -o NAME,SIZE,FSTYPE,LABEL,UUID,PARTUUID,PARTTYPE,MOUNTPOINTS "$DISK"
df -hT / /boot /data
echo "=== STAGE 1 COMPLETE ==="
