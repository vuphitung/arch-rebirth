#!/usr/bin/env bash
# ARCH REBIRTH — Read-Only Host Audit Reference Script (v0.0.1-poc)
#
# Purpose:
# - Non-destructive hardware, SMART, GPT, ext4, UEFI/GRUB, and system health audit.
# - Demonstrates read-only privilege isolation (refuses EUID=0; invokes sudo per command).
# - Implements official smartctl(8) 8-bit exit status bitmask classification so historical
#   SMART warnings (e.g., bit 5 FAIL=Past) are reported as WARN rather than masked or mislabeled.
#
# Safety Policy:
# - ZERO writes to disks or system configs.
# - ZERO NTFS read-write mounts.
# - ZERO reads of private keys or credentials.

set -u
umask 027

if [ "$EUID" -eq 0 ]; then
  echo "ERROR: Do NOT run this entire script as root. Run as a normal user; sudo is invoked per read-only command only." >&2
  exit 2
fi

INTERACTIVE_SUDO=0
DISK_BY_ID=""
ROOT_PART=""
OUT="/tmp/arch_rebirth_audit_$(date +%Y%m%d_%H%M%S).log"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --interactive)
      INTERACTIVE_SUDO=1
      shift
      ;;
    --disk)
      DISK_BY_ID="${2:-}"
      shift 2
      ;;
    --root-part)
      ROOT_PART="${2:-}"
      shift 2
      ;;
    --out)
      OUT="${2:-}"
      shift 2
      ;;
    -h|--help)
      echo "Usage: $0 --disk /dev/disk/by-id/<disk> [--root-part /dev/disk/by-id/<disk>-partN] [--out /tmp/arch_rebirth_audit_...] [--interactive]"
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ -z "$DISK_BY_ID" ]; then
  echo "ERROR: --disk /dev/disk/by-id/<target-disk> is required." >&2
  exit 2
fi

case "$OUT" in
  *".."*)
    echo "ERROR: Output path must not contain '..': $OUT" >&2
    exit 2
    ;;
  /tmp/arch_rebirth_audit_*)
    ;;
  *)
    echo "ERROR: Output path must match /tmp/arch_rebirth_audit_*: $OUT" >&2
    exit 2
    ;;
esac

OUT_DIR="$(dirname "$OUT")"
if [ -L "$OUT" ] || [ -L "$OUT_DIR" ]; then
  echo "ERROR: Refusing symlink output path or directory: $OUT" >&2
  exit 2
fi
mkdir -p "$OUT_DIR"
: > "$OUT"

SUMMARY_PASS=0
SUMMARY_WARN=0
SUMMARY_FAIL=0
SUMMARY_BLOCKED=0

# Determine whether sudo can run non-interactively or interactively (ONLY with --interactive on a real TTY)
SUDO_MODE="none"
if command -v sudo >/dev/null 2>&1; then
  if sudo -n true 2>/dev/null; then
    SUDO_MODE="cached"
  elif [ "$INTERACTIVE_SUDO" -eq 1 ] && [ -t 0 ] && [ -t 1 ]; then
    SUDO_MODE="tty"
  else
    SUDO_MODE="blocked_requires_password"
  fi
fi

log() {
  printf '%s\n' "$*" | tee -a "$OUT"
}

# Official smartctl(8) 8-bit exit status bitmask classifier.
# Never dismisses bit 5 (historical prefail attribute) as PASS or false positive,
# and never mislabels bit 5 as a command execution failure.
decode_smartctl_rc() {
  local rc="$1"
  local tmp_out="$2"
  local bits=()

  if [ "$rc" -eq 0 ]; then
    if grep -q "SMART overall-health self-assessment test result: PASSED" "$tmp_out"; then
      echo "PASS|SMART_HEALTH_PASSED|bits=0x00"
    else
      echo "WARN|CMD_OK_HEALTH_UNCONFIRMED|bits=0x00 (exit 0 but SMART PASSED line not verified)"
    fi
    return 0
  fi

  (( rc & 1 ))   && bits+=("bit0:CMDLINE_PARSE_ERR")
  (( rc & 2 ))   && bits+=("bit1:DEVICE_OPEN_ERR")
  (( rc & 4 ))   && bits+=("bit2:SMART_CMD_ERR")
  (( rc & 8 ))   && bits+=("bit3:DISK_FAILING")
  (( rc & 16 ))  && bits+=("bit4:PREFAIL_ATTR_NOW")
  (( rc & 32 ))  && bits+=("bit5:HISTORICAL_PREFAIL_ATTR_PAST")
  (( rc & 64 ))  && bits+=("bit6:ERROR_LOG_NONEMPTY")
  (( rc & 128 )) && bits+=("bit7:SELFTEST_LOG_ERR")

  local joined
  joined="$(IFS=,; echo "${bits[*]}")"

  if (( rc & 2 )) && grep -qiE 'permission denied|operation not permitted' "$tmp_out"; then
    echo "BLOCKED|PERMISSION_DENIED|$joined"
  elif (( rc & (1|2|4|8|16) )); then
    echo "FAIL|SMART_CRITICAL_OR_CMD_ERROR|$joined"
  elif (( rc & (32|64|128) )); then
    echo "WARN|HISTORICAL_SMART_ATTRIBUTE_WARNING|$joined"
  else
    echo "FAIL|UNKNOWN_SMARTCTL_EXIT|$joined"
  fi
}

run_check() {
  local cid="$1"
  local desc="$2"
  local need_root="$3"
  local req_bin="$4"
  shift 4

  local ts
  ts="$(date -Iseconds)"
  log ""
  log "=== CHECK [$cid] $desc ==="
  log "TIMESTAMP=$ts"
  log "NEED_ROOT=$need_root"
  log "COMMAND=$*"

  if [ -n "$req_bin" ] && ! command -v "$req_bin" >/dev/null 2>&1; then
    log "EXIT_CODE=127"
    log "CATEGORY=TOOL_NOT_INSTALLED"
    log "STATUS=BLOCKED"
    log "DETAIL=Required binary '$req_bin' is not installed (not auto-installed by policy)."
    SUMMARY_BLOCKED=$((SUMMARY_BLOCKED + 1))
    return 0
  fi

  if [ "$need_root" = "yes" ] && [ "$SUDO_MODE" != "cached" ] && [ "$SUDO_MODE" != "tty" ]; then
    log "EXIT_CODE=126"
    log "CATEGORY=PERMISSION_DENIED"
    log "STATUS=BLOCKED"
    log "DETAIL=Requires root via sudo (mode=$SUDO_MODE; run with --interactive on a controlling terminal)."
    SUMMARY_BLOCKED=$((SUMMARY_BLOCKED + 1))
    return 0
  fi

  local tmp_out rc=0
  tmp_out="$(mktemp /tmp/arch_rebirth_audit_cmd.XXXXXX)"
  if [ "$need_root" = "yes" ]; then
    if [ "$SUDO_MODE" = "cached" ]; then
      sudo -n "$@" >"$tmp_out" 2>&1 || rc=$?
    else
      sudo "$@" >"$tmp_out" 2>&1 || rc=$?
    fi
  else
    "$@" >"$tmp_out" 2>&1 || rc=$?
  fi

  cat "$tmp_out" | tee -a "$OUT" >/dev/null
  local perm_hit=0
  if grep -qiE 'permission denied|operation not permitted|a password is required|must be root|efi variables are not supported|failed to connect to system scope bus' "$tmp_out"; then
    perm_hit=1
  fi

  log "EXIT_CODE=$rc"

  if [ "$req_bin" = "smartctl" ]; then
    local verdict status cat_name detail
    verdict="$(decode_smartctl_rc "$rc" "$tmp_out")"
    rm -f "$tmp_out"
    IFS='|' read -r status cat_name detail <<< "$verdict"
    log "CATEGORY=$cat_name"
    log "BITMASK_DETAIL=$detail"
    log "STATUS=$status"
    case "$status" in
      PASS) SUMMARY_PASS=$((SUMMARY_PASS + 1)) ;;
      WARN) SUMMARY_WARN=$((SUMMARY_WARN + 1)) ;;
      BLOCKED) SUMMARY_BLOCKED=$((SUMMARY_BLOCKED + 1)) ;;
      *) SUMMARY_FAIL=$((SUMMARY_FAIL + 1)) ;;
    esac
    return 0
  fi

  rm -f "$tmp_out"
  if [ "$rc" -eq 0 ]; then
    log "CATEGORY=CMD_OK"
    log "STATUS=PASS"
    SUMMARY_PASS=$((SUMMARY_PASS + 1))
  elif [ "$perm_hit" -eq 1 ]; then
    log "CATEGORY=PERMISSION_DENIED"
    log "STATUS=BLOCKED"
    SUMMARY_BLOCKED=$((SUMMARY_BLOCKED + 1))
  else
    log "CATEGORY=SYSTEM_OR_HARDWARE_ERROR"
    log "STATUS=FAIL"
    SUMMARY_FAIL=$((SUMMARY_FAIL + 1))
  fi
}

log "### ARCH REBIRTH READ-ONLY HOST AUDIT"
log "START_TIMESTAMP=$(date -Iseconds)"
log "HOST_EUID=$EUID SUDO_MODE=$SUDO_MODE"
log "TARGET_DISK_ID=$DISK_BY_ID"

run_check "AUD-01" "Block device topology" "no" "lsblk" \
  lsblk -o NAME,MODEL,SIZE,TYPE,TRAN,RM,HOTPLUG,MOUNTPOINTS

run_check "AUD-02" "SMART standard report (smartctl -a)" "yes" "smartctl" \
  smartctl -a "$DISK_BY_ID"

run_check "AUD-03" "SMART extended report (smartctl -x)" "yes" "smartctl" \
  smartctl -x "$DISK_BY_ID"

run_check "AUD-04" "GPT partition table dump (sfdisk -d)" "yes" "sfdisk" \
  sfdisk -d "$DISK_BY_ID"

run_check "AUD-05" "GPT consistency verification (sfdisk --verify)" "yes" "sfdisk" \
  sfdisk --verify "$DISK_BY_ID"

run_check "AUD-06" "GPT verification (sgdisk -v)" "yes" "sgdisk" \
  sgdisk -v "$DISK_BY_ID"

run_check "AUD-07" "Block UUID/FSTYPE inventory (blkid)" "yes" "blkid" \
  blkid

run_check "AUD-08" "Detailed lsblk -f on target disk" "no" "lsblk" \
  lsblk -f -o NAME,SIZE,FSTYPE,LABEL,UUID,PARTUUID,PARTTYPE,PARTFLAGS,MOUNTPOINTS "$DISK_BY_ID"

if [ -n "$ROOT_PART" ]; then
  run_check "AUD-09" "Root ext4 geometry & resize_inode feature check (dumpe2fs -h)" "yes" "dumpe2fs" \
    dumpe2fs -h "$ROOT_PART"
fi

run_check "AUD-10" "UEFI NVRAM boot entries (efibootmgr -v)" "no" "efibootmgr" \
  efibootmgr -v

run_check "AUD-11" "/boot usage, EFI binaries & SHA-256" "no" "sha256sum" \
  bash -c 'df -hT /boot; shopt -s globstar nullglob; files=(/boot/**/*.efi /boot/**/*.EFI); if [ ${#files[@]} -eq 0 ]; then echo "NO_EFI_FILES"; exit 1; fi; sha256sum "${files[@]}"'

run_check "AUD-12" "GRUB config menuentries & UUID references (/boot/grub/grub.cfg)" "no" "grep" \
  grep -E '^(menuentry|submenu)|search .*--fs-uuid|linux\s+/vmlinuz|chainloader' /boot/grub/grub.cfg

run_check "AUD-13" "UEFI SecureBoot efivar state" "no" "od" \
  od -An -t u1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c

run_check "AUD-14" "Systemd failed units & fstrim.timer" "no" "systemctl" \
  bash -c 'systemctl --failed --no-pager; echo "---"; systemctl is-enabled fstrim.timer; systemctl is-active fstrim.timer'

run_check "AUD-15" "Kernel error buffer (dmesg err..emerg)" "yes" "dmesg" \
  dmesg -T --level=err,crit,alert,emerg

run_check "AUD-16" "Arch package integrity check (pacman -Qk)" "yes" "pacman" \
  bash -c 'out=$(pacman -Qk 2>&1); rc=$?; printf "%s\n" "$out" | grep -v "0 missing files$" | head -n 80; cnt=$(printf "%s\n" "$out" | grep -Ec "[1-9][0-9]* missing files?$"); echo "REAL_MISSING_PKG_COUNT=$cnt"; exit $rc'

log ""
log "### AUDIT_SUMMARY"
log "END_TIMESTAMP=$(date -Iseconds)"
log "PASS=$SUMMARY_PASS WARN=$SUMMARY_WARN FAIL=$SUMMARY_FAIL BLOCKED=$SUMMARY_BLOCKED"
log "LOG_FILE=$OUT"
