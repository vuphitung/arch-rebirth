#!/usr/bin/env bash
# =============================================================================
# ARCH REBIRTH — HISTORICAL PROOF-OF-CONCEPT PROTOTYPE (REFERENCE ONLY)
# Stage 1B: Separate UEFI/GRUB Boot Cleanup
# =============================================================================
# WARNING:
# - This script is a sanitized historical prototype from the v0.0.1-poc test.
# - Live and destructive execution is HARD-DISABLED in this public release.
# - All UUIDs, PARTUUIDs, hashes, and paths are anonymized placeholders.
#
# Preserved technical patterns for reference:
# - Private root-owned temp dir (`sudo mktemp -d` + `chmod 0700`) so
#   `grub-mkconfig -o` complies cleanly with Linux `fs.protected_regular=1`
#   without weakening kernel sysctl settings.
# - Idempotent resume if Windows UEFI Boot0000 was already removed.
# - Pre-install and post-install `grub-script-check` + content validation
#   (EFI/root UUIDs, kernels, initramfs, microcode, theme, zero Windows entries).
# - FAT32-safe atomic replacement (`cp --no-preserve=mode,ownership` + `sync` + `mv`).
# - Controlling-TTY interactive sudo auth BEFORE stdout tee redirection.
# =============================================================================

set -euo pipefail

# HARD SAFETY LOCK: Public reference prototype — execution disabled.
echo "ERROR: Historical PoC prototype (reference-only). Direct execution is disabled in this public release." >&2
echo "This script was authored for a single tested UEFI/GRUB layout and must NOT be run on real systems." >&2
echo "See README.md and SECURITY.md for details." >&2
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
REC_DIR="${ARCH_REBIRTH_WORKDIR:-./local-recovery}"
JOURNAL="${REC_DIR}/operation_journal.json"
LOCKFILE="${REC_DIR}/.stage1_boot_cleanup.lock"
EFI_UUID_EXPECTED="BBBB-0006"
WIN_EFI_UUID_REMOVED="AAAA-0001"
ROOT_UUID_EXPECTED="11111111-1111-4111-8111-111111111117"
EFI_PARTUUID_EXPECTED="00000006-0000-4000-8000-000000000006"
WIN_EFI_PARTUUID_REMOVED="00000001-0000-4000-8000-000000000001"
NEW_DATA_PARTUUID="00000008-0000-4000-8000-000000000008"
EFI_EXPECTED_SHA256="REPLACE_WITH_VERIFIED_GRUBX64_EFI_SHA256"
LOG="${REC_DIR}/stage1_boot_cleanup_${MODE}_$(date +%Y%m%d_%H%M%S).log"

if [ -L "$REC_DIR" ] || [ -L "$JOURNAL" ] || [ -L "$LOCKFILE" ]; then
  echo "ABORT: Refusing symlink in recovery paths." >&2
  exit 2
fi
mkdir -p "$REC_DIR"

exec 9>"$LOCKFILE"
if ! flock -n 9; then
  echo "ABORT: Another stage1_boot_cleanup instance holds ${LOCKFILE}." >&2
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

if [ "$MODE" = "apply" ]; then
  ensure_sudo
fi

exec > >(tee -a "$LOG") 2>&1

run_sudo() {
  if ! sudo -n true 2>/dev/null; then
    ensure_sudo
  fi
  sudo -n "$@"
}

TMP_DIR=""
cleanup_tmp() {
  if [ -n "${TMP_DIR:-}" ]; then
    case "$TMP_DIR" in
      /tmp/arch_rebirth_grub.*)
        sudo -n rm -rf -- "$TMP_DIR" 2>/dev/null || true
        ;;
    esac
  fi
}
trap cleanup_tmp EXIT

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
dfd = os.open(str(jpath.parent), os.O_RDONLY)
try:
    os.fsync(dfd)
finally:
    os.close(dfd)
PY
}

verify_grub_file() {
  local cfg="$1"
  local use_sudo="${2:-0}"
  local _grep=(grep)
  local _check=(grub-script-check)
  if [ "$use_sudo" -eq 1 ]; then
    _grep=(run_sudo grep)
    _check=(run_sudo grub-script-check)
  fi

  "${_check[@]}" "$cfg" || { echo "ABORT: grub-script-check failed on ${cfg}!" >&2; return 1; }

  "${_grep[@]}" -qF "$EFI_UUID_EXPECTED" "$cfg" || { echo "ABORT: EFI UUID missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF "$ROOT_UUID_EXPECTED" "$cfg" || { echo "ABORT: Root UUID missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF '/vmlinuz-linux-zen' "$cfg" || { echo "ABORT: /vmlinuz-linux-zen missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF '/initramfs-linux-zen.img' "$cfg" || { echo "ABORT: /initramfs-linux-zen.img missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF '/intel-ucode.img' "$cfg" || { echo "ABORT: /intel-ucode.img missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF '/vmlinuz-linux ' "$cfg" || { echo "ABORT: /vmlinuz-linux fallback kernel missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF '/initramfs-linux.img' "$cfg" || { echo "ABORT: /initramfs-linux.img fallback initrd missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF 'set theme=($root)/grub/themes/fallout/theme.txt' "$cfg" || {
    echo "ABORT: Configured GRUB theme directive missing in ${cfg}!" >&2
    return 1
  }
  "${_grep[@]}" -qF 'insmod gfxmenu' "$cfg" || { echo "ABORT: insmod gfxmenu missing in ${cfg}!" >&2; return 1; }
  "${_grep[@]}" -qF 'terminal_output gfxterm' "$cfg" || { echo "ABORT: terminal_output gfxterm missing in ${cfg}!" >&2; return 1; }

  # Ensure all stale Windows / Boot0000 entries are gone
  if "${_grep[@]}" -qiE "${WIN_EFI_UUID_REMOVED}|bootmgfw\.efi|Windows Boot Manager|efi-bootnext-0000" "$cfg"; then
    echo "ABORT: Stale Windows / Boot0000 entry still present in ${cfg}!" >&2
    return 1
  fi
}

echo "=== STAGE 1B BOOT CLEANUP PROTOTYPE (MODE=${MODE}) — $(date -Iseconds) ==="

[ "$(findmnt -rn --mountpoint /boot -o SOURCE)" = "/dev/sda6" ] || { echo "ABORT: /boot is not /dev/sda6" >&2; exit 1; }
[ "$(findmnt -rn --mountpoint / -o SOURCE)" = "/dev/sda7" ] || { echo "ABORT: / is not /dev/sda7" >&2; exit 1; }

EFI_OUT="$(efibootmgr -v)"
echo "$EFI_OUT" | grep -qiE "^Boot0001\* GRUB[[:space:]].*HD\(6,GPT,${EFI_PARTUUID_EXPECTED},0xb8cd800,0x100000\)/\\\\EFI\\\\GRUB\\\\grubx64\.efi" || {
  echo "ABORT: Boot0001 GRUB does not explicitly point to sda6 PARTUUID + grubx64.efi!" >&2
  exit 1
}
echo "$EFI_OUT" | grep -qiE "^Boot0002\* .*HD\(6,GPT,${EFI_PARTUUID_EXPECTED},0xb8cd800,0x100000\)/EFI\\\\boot\\\\bootx64\.efi" || {
  echo "ABORT: Boot0002 UEFI fallback does not explicitly point to sda6 PARTUUID + bootx64.efi!" >&2
  exit 1
}

[ "$(sha256sum /boot/EFI/GRUB/grubx64.efi | awk '{print $1}')" = "$EFI_EXPECTED_SHA256" ] || { echo "ABORT: grubx64.efi hash changed!" >&2; exit 1; }
[ "$(sha256sum /boot/EFI/BOOT/BOOTX64.EFI | awk '{print $1}')" = "$EFI_EXPECTED_SHA256" ] || { echo "ABORT: BOOTX64.EFI hash changed!" >&2; exit 1; }

for req_file in \
  /boot/vmlinuz-linux-zen \
  /boot/initramfs-linux-zen.img \
  /boot/vmlinuz-linux \
  /boot/initramfs-linux.img \
  /boot/intel-ucode.img \
  /boot/grub/themes/fallout/theme.txt \
  /etc/default/grub; do
  [ -f "$req_file" ] || { echo "ABORT: Required boot asset missing: ${req_file}" >&2; exit 1; }
done

BOOT0000_STATE="ABSENT"
if echo "$EFI_OUT" | grep -qiE "^Boot0000\* Windows Boot Manager[[:space:]].*HD\(1,GPT,${WIN_EFI_PARTUUID_REMOVED}"; then
  BOOT0000_STATE="PRESENT_WINDOWS_SDA1"
elif echo "$EFI_OUT" | grep -qE '^Boot0000'; then
  echo "ABORT: Boot0000 exists with unexpected target (refusing to delete unknown Boot0000)!" >&2
  exit 1
fi
echo "BOOT0000_STATE=${BOOT0000_STATE}"

CUR_STATE="$(read_journal_state)"
echo "JOURNAL_STATE=${CUR_STATE}"

if [ "$MODE" != "apply" ]; then
  echo "DRY-RUN COMPLETE (0 writes performed)."
  exit 0
fi

# Secondary safety lock before any destructive phase
echo "ABORT: Destructive execution is permanently disabled in this public prototype." >&2
exit 125

[ "$CUR_STATE" = "S1_DATA_FORMATTED_AND_MOUNTED" ] || {
  echo "ABORT: Boot Cleanup --apply ONLY allowed from S1_DATA_FORMATTED_AND_MOUNTED (current=${CUR_STATE})." >&2
  exit 1
}
for n in 2 3 4 5; do
  [ ! -e "/sys/block/sda/sda${n}" ] || { echo "ABORT: sda${n} still exists; Stage 1 incomplete." >&2; exit 1; }
done
MNT_PUUID="$(findmnt -rn --mountpoint /data -o PARTUUID 2>/dev/null | tr '[:upper:]' '[:lower:]' || true)"
[ "$MNT_PUUID" = "$NEW_DATA_PARTUUID" ] || { echo "ABORT: /data not mounted with expected Stage 1 PARTUUID." >&2; exit 1; }

# Remove Windows Boot Manager Boot0000 if still present; resume cleanly if already absent
if [ "$BOOT0000_STATE" = "PRESENT_WINDOWS_SDA1" ]; then
  run_sudo efibootmgr -b 0000 -B
  echo "BOOT0000_ACTION=REMOVED"
else
  echo "BOOT0000_ACTION=ALREADY_ABSENT_RESUMED"
fi

# Generate grub.cfg inside a private root-owned temp dir (0700 root:root)
# Complies cleanly with fs.protected_regular=1 without weakening sysctl or using chmod 777.
command -v grub-script-check >/dev/null 2>&1 || { echo "ABORT: grub-script-check not found!" >&2; exit 1; }
TMP_DIR="$(run_sudo mktemp -d /tmp/arch_rebirth_grub.XXXXXX)"
run_sudo chmod 0700 "$TMP_DIR"
TMP_GRUB="${TMP_DIR}/grub.cfg"

run_sudo grub-mkconfig -o "$TMP_GRUB"
verify_grub_file "$TMP_GRUB" 1
echo "STAGED_GRUB_VERIFICATION=PASS"

if [ ! -f "${REC_DIR}/grub.cfg.pre_cleanup.bak" ]; then
  cp /boot/grub/grub.cfg "${REC_DIR}/grub.cfg.pre_cleanup.bak"
fi
run_sudo cp --no-preserve=mode,ownership "$TMP_GRUB" /boot/grub/grub.cfg.new
run_sudo sync /boot/grub/grub.cfg.new
run_sudo mv -f /boot/grub/grub.cfg.new /boot/grub/grub.cfg
run_sudo sync /boot/grub/grub.cfg

verify_grub_file /boot/grub/grub.cfg 0
echo "INSTALLED_GRUB_VERIFICATION=PASS"

update_journal "S1B_BOOT_CLEANUP_COMPLETE" "Boot0000 absent/removed; verified grub.cfg installed via root mktemp -d"
efibootmgr -v
echo "=== STAGE 1B BOOT CLEANUP COMPLETE ==="
