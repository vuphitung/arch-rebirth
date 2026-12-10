#!/usr/bin/env python3
"""
ARCH REBIRTH — Hardened Simulation-Only Storage Consolidation Engine (Revision 2: R01, R02, R03, R08).

STRICTLY SIMULATION-ONLY: NEVER converted to a live-disk writer.
Hard Safety Invariants:
- INV-01/09/10: Allowlist strictly requires regular file under /tmp/arch_rebirth_sim*, rejects /dev/*,
  path traversal ('..'), symlinks anywhere in path/workdir/output, hardlinks (st_nlink > 1), and
  mitigates TOCTOU via O_NOFOLLOW + pinned (st_dev, st_ino).
- INV-02/03/05 (R03): Validates ALL 7 partitions (start, end, size, parttype, partuuid, attrs),
  GPT disk GUID, GPT consistency, p6 EFI payload checksum, and p7 ext4 geometry/UUID/clean state.
  Preserves p6 & p7 exact start sector, parttype, partuuid, attrs, and filesystem UUID.
- INV-06 (R02): Cryptographically bound Backup Receipt v2 (10 mandatory bindings: source disk ID,
  distinct backup device ID, full manifest SHA-256, GPT dump SHA-256, EFI SHA-256, metadata verified,
  restore evidence SHA-256, non-stale timestamp, live ext4 geometry match, independent recovery test).
- INV-04/07 (R01): Operation Journal + 6-state Recovery State Machine. NEVER allows GPT rollback in
  S2_RESIZING_FS, S3_FS_RESIZED, S4_DATA_FORMATTED, S5_VERIFIED_COMPLETE, S_UNKNOWN_OR_CORRUPT, or
  whenever measured ext4 filesystem bytes > target backup partition bytes.
- INV-11 (R08): Strict e2fsck exit-code handling (read-only -n must be 0; >= 2 always aborts) and
  mandatory postcondition gate (never returns PASS if any invariant fails).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import re
import stat
import subprocess
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


SECTOR_SIZE = 512
ALIGN_SECTORS = 2048  # 1 MiB alignment
SIM_PREFIX = "/tmp/arch_rebirth_sim"

# Explicit Recovery State Machine states (R01)
STATE_PRE_GPT = "S0_PRE_GPT"
STATE_GPT_UPDATED_PRE_RESIZE = "S1_GPT_UPDATED_PRE_RESIZE"
STATE_RESIZING_FS = "S2_RESIZING_FS"
STATE_FS_RESIZED = "S3_FS_RESIZED"
STATE_DATA_FORMATTED = "S4_DATA_FORMATTED"
STATE_VERIFIED_COMPLETE = "S5_VERIFIED_COMPLETE"
STATE_UNKNOWN = "S_UNKNOWN_OR_CORRUPT"

VALID_STATES = {
    STATE_PRE_GPT,
    STATE_GPT_UPDATED_PRE_RESIZE,
    STATE_RESIZING_FS,
    STATE_FS_RESIZED,
    STATE_DATA_FORMATTED,
    STATE_VERIFIED_COMPLETE,
}

# States where automatic GPT rollback is HARD-FORBIDDEN
ROLLBACK_FORBIDDEN_STATES = {
    STATE_RESIZING_FS,
    STATE_FS_RESIZED,
    STATE_DATA_FORMATTED,
    STATE_VERIFIED_COMPLETE,
    STATE_UNKNOWN,
}

ALLOWED_TRANSITIONS = {
    STATE_PRE_GPT: {STATE_GPT_UPDATED_PRE_RESIZE},
    STATE_GPT_UPDATED_PRE_RESIZE: {STATE_RESIZING_FS},
    STATE_RESIZING_FS: {STATE_FS_RESIZED},
    STATE_FS_RESIZED: {STATE_DATA_FORMATTED},
    STATE_DATA_FORMATTED: {STATE_VERIFIED_COMPLETE},
    STATE_VERIFIED_COMPLETE: set(),
}


@dataclass(frozen=True)
class PartitionSpec:
    partnum: int
    start: int
    size: int
    partuuid: str
    parttype: str
    attrs: str = ""
    name: str = ""

    @property
    def end(self) -> int:
        return self.start + self.size - 1


@dataclass(frozen=True)
class BaselineDiskSpec:
    disk_guid: str
    total_sectors: int
    partitions: Dict[int, PartitionSpec]
    efi_sha256: str
    root_fs_uuid: str
    root_block_size: int
    root_block_count: int


@dataclass(frozen=True)
class PinnedFileIdentity:
    path: pathlib.Path
    st_dev: int
    st_ino: int
    st_size: int


class SafetyViolation(RuntimeError):
    """Fail-closed exception raised on any safety, precondition, or postcondition violation."""


def _assert_no_traversal_or_symlinks(raw_path: str, must_exist: bool = True, allow_dir: bool = False) -> pathlib.Path:
    """
    R08 Guard:
    - Rejects any '..' path component before resolution.
    - Rejects /dev/* paths unconditionally.
    - Rejects symlinks on the target OR any component under /tmp/arch_rebirth_sim*.
    - Requires canonical path to reside strictly under /tmp/arch_rebirth_sim*.
    """
    if not raw_path or "\x00" in raw_path:
        raise SafetyViolation("BLOCKED: Empty or NUL-containing path")

    p = pathlib.Path(raw_path)
    if ".." in p.parts:
        raise SafetyViolation(f"BLOCKED: Path traversal ('..') forbidden: {raw_path}")

    if not p.is_absolute():
        raise SafetyViolation(f"BLOCKED: Relative path forbidden: {raw_path}")

    if raw_path == "/dev" or raw_path.startswith("/dev/"):
        raise SafetyViolation(f"BLOCKED: Real device path forbidden: {raw_path}")

    if not raw_path.startswith(SIM_PREFIX):
        raise SafetyViolation(f"BLOCKED: Path outside simulation allowlist ({SIM_PREFIX}*): {raw_path}")

    # Walk every component from /tmp downward and reject ANY symlink (prevents workdir/parent symlink swap)
    cur = pathlib.Path("/")
    for part in p.parts[1:]:
        cur = cur / part
        if cur.is_symlink():
            raise SafetyViolation(f"BLOCKED: Symlink component forbidden in simulation path: {cur}")

    resolved = p.resolve(strict=False)
    if str(resolved).startswith("/dev/") or not str(resolved).startswith(SIM_PREFIX):
        raise SafetyViolation(f"BLOCKED: Resolved path escapes simulation allowlist: {raw_path} -> {resolved}")

    if must_exist:
        if not resolved.exists():
            raise SafetyViolation(f"BLOCKED: Path does not exist: {resolved}")
        st = os.lstat(resolved)
        if stat.S_ISLNK(st.st_mode):
            raise SafetyViolation(f"BLOCKED: Symlink forbidden: {resolved}")
        if allow_dir:
            if not stat.S_ISDIR(st.st_mode):
                raise SafetyViolation(f"BLOCKED: Expected directory, got mode={oct(st.st_mode)}: {resolved}")
        else:
            if not stat.S_ISREG(st.st_mode):
                raise SafetyViolation(f"BLOCKED: Expected regular file, got mode={oct(st.st_mode)}: {resolved}")
            if st.st_nlink > 1:
                raise SafetyViolation(f"BLOCKED: Hardlinked file (nlink={st.st_nlink}) forbidden: {resolved}")

    return resolved


def assert_simulation_target_allowlisted(image_path: str) -> PinnedFileIdentity:
    """R08 TOCTOU-hardened allowlist check using O_NOFOLLOW + fstat."""
    path = _assert_no_traversal_or_symlinks(image_path, must_exist=True, allow_dir=False)
    fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise SafetyViolation(f"BLOCKED: Target is not a regular file after O_NOFOLLOW: {path}")
        if st.st_nlink > 1:
            raise SafetyViolation(f"BLOCKED: Hardlinked simulation image forbidden (nlink={st.st_nlink}): {path}")
        return PinnedFileIdentity(path=path, st_dev=st.st_dev, st_ino=st.st_ino, st_size=st.st_size)
    finally:
        os.close(fd)


def verify_pinned_identity_unchanged(pinned: PinnedFileIdentity) -> None:
    """TOCTOU check: verify path still refers to exact same inode/device with nlink==1 and no symlink swap."""
    _assert_no_traversal_or_symlinks(str(pinned.path), must_exist=True, allow_dir=False)
    fd = os.open(str(pinned.path), os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise SafetyViolation(f"BLOCKED: TOCTOU violation (type/nlink changed) on {pinned.path}")
        if st.st_dev != pinned.st_dev or st.st_ino != pinned.st_ino or st.st_size != pinned.st_size:
            raise SafetyViolation(
                f"BLOCKED: TOCTOU violation (inode/device/size changed) on {pinned.path}"
            )
    finally:
        os.close(fd)


def assert_safe_output_path(out_path: str, workdir: pathlib.Path) -> pathlib.Path:
    """R08 Guard: output paths must stay strictly inside the validated simulation workdir, no symlinks/traversal."""
    wd = _assert_no_traversal_or_symlinks(str(workdir), must_exist=True, allow_dir=True)
    target = _assert_no_traversal_or_symlinks(out_path, must_exist=False, allow_dir=False)
    try:
        target.relative_to(wd)
    except ValueError as exc:
        raise SafetyViolation(f"BLOCKED: Arbitrary output path outside workdir {wd}: {target}") from exc
    if target.exists():
        st = os.lstat(target)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
            raise SafetyViolation(f"BLOCKED: Unsafe existing output file: {target}")
    return target


def parse_sfdisk_dump(dump_text: str) -> Tuple[Dict[str, str], Dict[int, PartitionSpec]]:
    """Parse `sfdisk -d` output capturing disk GUID, start, size, type, uuid, attrs, name."""
    headers: Dict[str, str] = {}
    parts: Dict[int, PartitionSpec] = {}
    for line in dump_text.splitlines():
        line = line.strip()
        if not line:
            continue
        if ":" in line and not re.search(r"start=\s*\d+", line):
            k, v = line.split(":", 1)
            headers[k.strip()] = v.strip()
            continue
        m_num = re.match(r"^.*?(\d+)\s*:\s*(.*)$", line)
        if not m_num:
            continue
        pnum = int(m_num.group(1))
        rest = m_num.group(2)
        m_start = re.search(r"start=\s*(\d+)", rest)
        m_size = re.search(r"size=\s*(\d+)", rest)
        m_type = re.search(r"type=([0-9A-Fa-f-]+)", rest)
        m_uuid = re.search(r"uuid=([0-9A-Fa-f-]+)", rest)
        m_name = re.search(r'name="([^"]*)"', rest)
        m_attrs = re.search(r'attrs="([^"]*)"', rest)
        if not (m_start and m_size and m_type and m_uuid):
            continue
        parts[pnum] = PartitionSpec(
            partnum=pnum,
            start=int(m_start.group(1)),
            size=int(m_size.group(1)),
            partuuid=m_uuid.group(1).lower(),
            parttype=m_type.group(1).upper(),
            attrs=(m_attrs.group(1) if m_attrs else ""),
            name=(m_name.group(1) if m_name else ""),
        )
    return headers, parts


def read_gpt_layout(image: pathlib.Path) -> Tuple[Dict[str, str], Dict[int, PartitionSpec], str]:
    proc = subprocess.run(["sfdisk", "-d", str(image)], check=True, capture_output=True, text=True)
    headers, parts = parse_sfdisk_dump(proc.stdout)
    return headers, parts, proc.stdout


def verify_gpt_consistency(headers: Dict[str, str], parts: Dict[int, PartitionSpec], total_sectors: int) -> None:
    """Verify GPT consistency: label==gpt, non-empty disk GUID, no overlaps, within LBA bounds."""
    if headers.get("label", "").lower() != "gpt":
        raise SafetyViolation(f"BLOCKED: Expected GPT label, got {headers.get('label')}")
    if not headers.get("label-id"):
        raise SafetyViolation("BLOCKED: Missing GPT disk GUID (label-id)")
    first_lba = int(headers.get("first-lba", "34"))
    last_lba = int(headers.get("last-lba", str(total_sectors - 34)))
    if last_lba > total_sectors - 34 or first_lba < 34:
        raise SafetyViolation(f"BLOCKED: Invalid GPT LBA bounds ({first_lba}..{last_lba}) for total={total_sectors}")

    ordered = sorted(parts.values(), key=lambda x: x.start)
    prev_end = first_lba - 1
    for p in ordered:
        if p.size <= 0:
            raise SafetyViolation(f"BLOCKED: Partition {p.partnum} has non-positive size {p.size}")
        if p.start < first_lba or p.end > last_lba:
            raise SafetyViolation(f"BLOCKED: Partition {p.partnum} ({p.start}..{p.end}) out of GPT bounds")
        if p.start <= prev_end:
            raise SafetyViolation(f"BLOCKED: Partition {p.partnum} overlaps previous partition ending at {prev_end}")
        prev_end = p.end


def read_ext4_geometry(fs_path: pathlib.Path) -> dict:
    """Read ext4 UUID, block size, block count, and filesystem state via dumpe2fs -h."""
    proc = subprocess.run(["dumpe2fs", "-h", str(fs_path)], check=True, capture_output=True, text=True)
    out = proc.stdout
    m_uuid = re.search(r"Filesystem UUID:\s+([0-9a-fA-F-]+)", out)
    m_bs = re.search(r"Block size:\s+(\d+)", out)
    m_bc = re.search(r"Block count:\s+(\d+)", out)
    m_state = re.search(r"Filesystem state:\s+(.+)", out)
    if not (m_uuid and m_bs and m_bc and m_state):
        raise SafetyViolation(f"BLOCKED: Unable to parse dumpe2fs metadata for {fs_path}")
    bs = int(m_bs.group(1))
    bc = int(m_bc.group(1))
    return {
        "uuid": m_uuid.group(1).lower(),
        "block_size": bs,
        "block_count": bc,
        "fs_bytes": bs * bc,
        "state": m_state.group(1).strip().lower(),
    }


def run_e2fsck_strict(fs_path: pathlib.Path, readonly: bool = True) -> int:
    """
    R08 Strict e2fsck exit code handling:
    - Exit 0: No errors (PASS)
    - Exit 1: Errors corrected (FORBIDDEN in readonly mode; raises SafetyViolation)
    - Exit >= 2: Uncorrected/operational/fatal error (ALWAYS raises SafetyViolation)
    """
    args = ["e2fsck", "-f", "-n", str(fs_path)] if readonly else ["e2fsck", "-f", "-p", str(fs_path)]
    proc = subprocess.run(args, capture_output=True, text=True)
    rc = proc.returncode
    if readonly:
        if rc != 0:
            raise SafetyViolation(
                f"BLOCKED: e2fsck -f -n exited {rc} (must be 0) on {fs_path}: {proc.stderr or proc.stdout}"
            )
    else:
        if rc not in (0, 1):
            raise SafetyViolation(
                f"BLOCKED: e2fsck -f -p exited {rc} (fatal/uncorrected) on {fs_path}: {proc.stderr or proc.stdout}"
            )
    return rc


def extract_slice(image: pathlib.Path, start_sector: int, size_sectors: int, out_file: pathlib.Path, workdir: pathlib.Path) -> pathlib.Path:
    safe_out = assert_safe_output_path(str(out_file), workdir)
    offset = start_sector * SECTOR_SIZE
    length = size_sectors * SECTOR_SIZE
    with image.open("rb") as src, safe_out.open("wb") as dst:
        src.seek(offset)
        remaining = length
        while remaining > 0:
            chunk = src.read(min(1024 * 1024, remaining))
            if not chunk:
                raise SafetyViolation("Unexpected EOF while extracting partition slice")
            dst.write(chunk)
            remaining -= len(chunk)
    return safe_out


def write_slice_back(image: pathlib.Path, start_sector: int, slice_file: pathlib.Path, max_sectors: int) -> None:
    safe_slice = _assert_no_traversal_or_symlinks(str(slice_file), must_exist=True, allow_dir=False)
    slice_bytes = safe_slice.stat().st_size
    if slice_bytes != max_sectors * SECTOR_SIZE:
        raise SafetyViolation(
            f"BLOCKED: Partition slice size mismatch ({slice_bytes} != {max_sectors * SECTOR_SIZE})"
        )
    offset = start_sector * SECTOR_SIZE
    with safe_slice.open("rb") as src, image.open("r+b") as dst:
        dst.seek(offset)
        while True:
            chunk = src.read(1024 * 1024)
            if not chunk:
                break
            dst.write(chunk)


def sha256_file(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def verify_backup_receipt_v2(
    receipt_path: str,
    baseline: BaselineDiskSpec,
    live_root_geo: dict,
    live_efi_sha256: str,
    max_age_hours: float = 24.0,
    now_utc: Optional[datetime.datetime] = None,
) -> dict:
    """
    R02 Cryptographically bound Backup Receipt v2 verifier (10 mandatory bindings).
    Refuses forged receipts, stale backups, same-disk backups, missing manifests, or mismatched geometry.
    """
    rpath = _assert_no_traversal_or_symlinks(receipt_path, must_exist=True, allow_dir=False)
    try:
        data = json.loads(rpath.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SafetyViolation(f"BLOCKED: Invalid backup receipt JSON: {exc}") from exc

    if data.get("schema_version") != "2.0" or data.get("status") != "VERIFIED":
        raise SafetyViolation("BLOCKED: Receipt schema_version!=2.0 or status!=VERIFIED")

    # 1. Source disk identity bound to live image/baseline
    src_id = data.get("source_disk_identity", {})
    if (
        src_id.get("disk_guid", "").lower() != baseline.disk_guid.lower()
        or int(src_id.get("total_sectors", -1)) != baseline.total_sectors
        or not src_id.get("disk_id")
    ):
        raise SafetyViolation("BLOCKED: Receipt source_disk_identity does not match live disk")

    # 2. Backup device identity must exist and strictly differ from source disk
    bkp_id = data.get("backup_device_identity", {})
    if not bkp_id.get("device_id") or not bkp_id.get("serial"):
        raise SafetyViolation("BLOCKED: Missing backup_device_identity")
    if bkp_id.get("device_id") == src_id.get("disk_id") or bkp_id.get("serial") == src_id.get("serial"):
        raise SafetyViolation("BLOCKED: Backup device is identical to source disk (not independent)")

    # 3. Full backup manifest checksum & non-empty entries
    manifest_info = data.get("full_backup_manifest", {})
    mpath = _assert_no_traversal_or_symlinks(manifest_info.get("path", ""), must_exist=True, allow_dir=False)
    if sha256_file(mpath) != manifest_info.get("sha256", ""):
        raise SafetyViolation("BLOCKED: Full backup manifest SHA-256 mismatch")
    manifest_obj = json.loads(mpath.read_text(encoding="utf-8"))
    if not isinstance(manifest_obj.get("files"), dict) or len(manifest_obj["files"]) == 0:
        raise SafetyViolation("BLOCKED: Backup manifest has no verified file entries")

    # 4. GPT checksum & disk GUID binding
    gpt_info = data.get("gpt_checksum", {})
    gpath = _assert_no_traversal_or_symlinks(gpt_info.get("path", ""), must_exist=True, allow_dir=False)
    if sha256_file(gpath) != gpt_info.get("sha256", ""):
        raise SafetyViolation("BLOCKED: GPT backup dump SHA-256 mismatch")
    g_hdrs, _ = parse_sfdisk_dump(gpath.read_text(encoding="utf-8"))
    if g_hdrs.get("label-id", "").lower() != baseline.disk_guid.lower():
        raise SafetyViolation("BLOCKED: GPT backup dump disk GUID does not match source disk")

    # 5. EFI checksum bound to live p6 EFI content
    efi_info = data.get("efi_checksum", {})
    epath = _assert_no_traversal_or_symlinks(efi_info.get("path", ""), must_exist=True, allow_dir=False)
    efi_bkp_sha = sha256_file(epath)
    if efi_bkp_sha != efi_info.get("sha256", "") or efi_bkp_sha != live_efi_sha256:
        raise SafetyViolation("BLOCKED: EFI backup checksum mismatch against receipt or live EFI partition")

    # 6. File content and metadata verification coverage
    meta = data.get("content_and_metadata_verification", {})
    required_meta_flags = [
        "content_sha256",
        "ownership",
        "permissions",
        "acl",
        "xattrs",
        "hardlinks",
        "symlinks",
        "hidden_files",
        "sparse_files",
        "git_working_tree",
        "python_venv",
        "efi_boot_files",
    ]
    if any(meta.get(k) is not True for k in required_meta_flags):
        raise SafetyViolation("BLOCKED: Incomplete content_and_metadata_verification coverage in receipt")

    # 7. Restore evidence report checksum & pass status
    rest = data.get("restore_evidence", {})
    rest_path = _assert_no_traversal_or_symlinks(rest.get("report_path", ""), must_exist=True, allow_dir=False)
    if sha256_file(rest_path) != rest.get("report_sha256", "") or rest.get("passed") is not True:
        raise SafetyViolation("BLOCKED: Restore drill evidence missing, failed, or hash mismatch")

    # 8. Backup timestamp freshness (neither stale nor in the future)
    ts_raw = data.get("backup_timestamp", "")
    try:
        ts = datetime.datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            raise ValueError("Timestamp must include timezone")
    except Exception as exc:
        raise SafetyViolation(f"BLOCKED: Invalid backup_timestamp: {exc}") from exc
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    age_sec = (now - ts.astimezone(datetime.timezone.utc)).total_seconds()
    if age_sec < -60:
        raise SafetyViolation(f"BLOCKED: Backup timestamp is in the future ({ts_raw})")
    if age_sec > max_age_hours * 3600:
        raise SafetyViolation(f"BLOCKED: Backup is stale ({age_sec/3600:.1f}h > {max_age_hours}h)")

    # 9. Filesystem geometry bound to live root ext4
    fg = data.get("filesystem_geometry", {})
    if (
        fg.get("root_fs_uuid", "").lower() != live_root_geo["uuid"]
        or int(fg.get("root_block_size", -1)) != live_root_geo["block_size"]
        or int(fg.get("root_block_count", -1)) != live_root_geo["block_count"]
    ):
        raise SafetyViolation("BLOCKED: Receipt filesystem_geometry does not match live root ext4")

    # 10. Independent recovery test confirmation
    ind = data.get("independent_recovery_test", {})
    if ind.get("live_media_verified") is not True or ind.get("independent_restore_passed") is not True:
        raise SafetyViolation("BLOCKED: Independent recovery test not passed in receipt")

    return data


def validate_full_baseline(
    headers: Dict[str, str],
    parts: Dict[int, PartitionSpec],
    total_sectors: int,
    baseline: BaselineDiskSpec,
    live_root_geo: dict,
    live_efi_sha256: str,
) -> None:
    """R03: Validate disk GUID, GPT consistency, ALL 7 partitions (start/end/size/type/PARTUUID/attrs), EFI, and ext4."""
    verify_gpt_consistency(headers, parts, total_sectors)

    if headers.get("label-id", "").lower() != baseline.disk_guid.lower():
        raise SafetyViolation(
            f"BLOCKED: Disk GUID mismatch: live={headers.get('label-id')} expected={baseline.disk_guid}"
        )
    if total_sectors != baseline.total_sectors:
        raise SafetyViolation(f"BLOCKED: Total sectors mismatch: live={total_sectors} expected={baseline.total_sectors}")
    if set(parts.keys()) != set(baseline.partitions.keys()):
        raise SafetyViolation(
            f"BLOCKED: Partition set mismatch: live={sorted(parts.keys())} expected={sorted(baseline.partitions.keys())}"
        )

    for pnum, exp in baseline.partitions.items():
        got = parts[pnum]
        if (
            got.start != exp.start
            or got.size != exp.size
            or got.end != exp.end
            or got.parttype.upper() != exp.parttype.upper()
            or got.partuuid.lower() != exp.partuuid.lower()
            or got.attrs != exp.attrs
        ):
            raise SafetyViolation(
                f"BLOCKED: Partition p{pnum} baseline mismatch: got={got} expected={exp}"
            )
        if got.start % ALIGN_SECTORS != 0:
            raise SafetyViolation(f"BLOCKED: Partition p{pnum} misaligned start={got.start}")

    if live_efi_sha256 != baseline.efi_sha256:
        raise SafetyViolation("BLOCKED: Live EFI partition content hash does not match baseline")

    if (
        live_root_geo["uuid"] != baseline.root_fs_uuid.lower()
        or live_root_geo["block_size"] != baseline.root_block_size
        or live_root_geo["block_count"] != baseline.root_block_count
    ):
        raise SafetyViolation("BLOCKED: Live root ext4 geometry/UUID does not match baseline")
    if "clean" not in live_root_geo["state"]:
        raise SafetyViolation(f"BLOCKED: Live root ext4 filesystem state is not clean: {live_root_geo['state']}")


def compute_micron_target_layout(
    total_sectors: int,
    efi_start: int,
    efi_size: int,
    root_start: int,
) -> Dict[str, Tuple[int, int, int]]:
    usable_last_lba = total_sectors - 34
    aligned_end = ((usable_last_lba + 1) // ALIGN_SECTORS) * ALIGN_SECTORS - 1

    data_start = ALIGN_SECTORS
    data_end = efi_start - 1
    data_size = data_end - data_start + 1

    efi_end = efi_start + efi_size - 1
    if root_start != efi_end + 1:
        raise SafetyViolation(f"Unexpected gap/overlap between EFI ({efi_end}) and root ({root_start})")

    root_end = aligned_end
    root_size = root_end - root_start + 1

    if data_start % ALIGN_SECTORS != 0 or efi_start % ALIGN_SECTORS != 0 or root_start % ALIGN_SECTORS != 0:
        raise SafetyViolation("Partition start sector is not 2048-sector aligned")
    if data_size <= 0 or root_size <= 0:
        raise SafetyViolation("Computed non-positive partition size")
    if data_end >= efi_start or efi_end >= root_start or root_end > usable_last_lba:
        raise SafetyViolation("Partition boundary overlap or GPT footer collision")

    return {
        "data_p1": (data_start, data_end, data_size),
        "efi_p6": (efi_start, efi_end, efi_size),
        "root_p7": (root_start, root_end, root_size),
    }


class OperationJournal:
    """Atomic state-transition journal preventing unsafe rollback (R01)."""

    def __init__(self, journal_path: pathlib.Path, workdir: pathlib.Path):
        self.path = assert_safe_output_path(str(journal_path), workdir)
        self.workdir = workdir

    def init(
        self,
        disk_guid: str,
        original_p7_size_sectors: int,
        original_p7_fs_bytes: int,
        gpt_backup_sha256: str,
    ) -> dict:
        payload = {
            "schema_version": "2.0",
            "state": STATE_PRE_GPT,
            "disk_guid": disk_guid.lower(),
            "original_p7_size_sectors": original_p7_size_sectors,
            "original_p7_fs_bytes": original_p7_fs_bytes,
            "current_p7_fs_bytes": original_p7_fs_bytes,
            "gpt_backup_sha256": gpt_backup_sha256,
            "history": [
                {
                    "from": None,
                    "to": STATE_PRE_GPT,
                    "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                    "note": "Initialized pre-GPT",
                }
            ],
        }
        self._atomic_write(payload)
        return payload

    def read(self) -> dict:
        if not self.path.exists():
            return {"state": STATE_UNKNOWN}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"state": STATE_UNKNOWN}
        if data.get("state") not in VALID_STATES:
            return {"state": STATE_UNKNOWN}
        return data

    def transition(self, new_state: str, note: str, current_p7_fs_bytes: Optional[int] = None) -> dict:
        data = self.read()
        cur = data.get("state", STATE_UNKNOWN)
        if cur not in ALLOWED_TRANSITIONS or new_state not in ALLOWED_TRANSITIONS[cur]:
            raise SafetyViolation(f"BLOCKED: Invalid journal transition {cur} -> {new_state}")
        data["state"] = new_state
        if current_p7_fs_bytes is not None:
            data["current_p7_fs_bytes"] = current_p7_fs_bytes
        data.setdefault("history", []).append(
            {
                "from": cur,
                "to": new_state,
                "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                "note": note,
            }
        )
        self._atomic_write(data)
        return data

    def _atomic_write(self, payload: dict) -> None:
        tmp = self.workdir / f".{self.path.name}.tmp"
        safe_tmp = assert_safe_output_path(str(tmp), self.workdir)
        fd = os.open(str(safe_tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        try:
            os.write(fd, json.dumps(payload, indent=2).encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(safe_tmp, self.path)


def _format_sfdisk_part_line(image: pathlib.Path, pnum: int, start: int, size: int, ptype: str, puuid: str, attrs: str, name: str) -> str:
    line = f'{image}{pnum} : start={start}, size={size}, type={ptype}, uuid={puuid.upper()}'
    if attrs:
        line += f', attrs="{attrs}"'
    if name:
        line += f', name="{name}"'
    return line


def consolidate_simulated_image(
    image_path: str,
    receipt_path: str,
    baseline: BaselineDiskSpec,
    workdir_str: str,
    journal_path_str: str,
    stop_after_state: Optional[str] = None,
) -> dict:
    """
    Execute hardened, state-journaled consolidation on an allowlisted simulation image.
    `stop_after_state` supports deterministic fault-injection testing at S1/S2/S3/S4.
    """
    workdir = _assert_no_traversal_or_symlinks(workdir_str, must_exist=True, allow_dir=True)
    pinned = assert_simulation_target_allowlisted(image_path)
    image = pinned.path

    headers, parts, _ = read_gpt_layout(image)
    total_sectors = pinned.st_size // SECTOR_SIZE

    # Extract live p6 EFI & p7 root slices for full precondition + receipt binding verification
    if 6 not in parts or 7 not in parts:
        raise SafetyViolation("BLOCKED: Protected partitions p6/p7 missing from GPT")
    p6_pre = parts[6]
    p7_pre = parts[7]

    p6_pre_slice = extract_slice(image, p6_pre.start, p6_pre.size, workdir / "p6_efi_pre.bin", workdir)
    live_efi_sha256 = sha256_file(p6_pre_slice)

    p7_slice = extract_slice(image, p7_pre.start, p7_pre.size, workdir / "p7_root.ext4", workdir)
    run_e2fsck_strict(p7_slice, readonly=True)
    live_root_geo = read_ext4_geometry(p7_slice)

    # R03: Validate ALL 7 partitions, disk GUID, EFI hash, and ext4 geometry/clean state
    validate_full_baseline(headers, parts, total_sectors, baseline, live_root_geo, live_efi_sha256)

    # R02: Validate cryptographically bound Backup Receipt v2
    receipt = verify_backup_receipt_v2(receipt_path, baseline, live_root_geo, live_efi_sha256)

    # Compute exact target layout
    target = compute_micron_target_layout(total_sectors, p6_pre.start, p6_pre.size, p7_pre.start)
    data_start, data_end, data_size = target["data_p1"]
    efi_start, efi_end, efi_size = target["efi_p6"]
    root_start, root_end, root_size = target["root_p7"]

    journal = OperationJournal(pathlib.Path(journal_path_str), workdir)
    journal.init(
        disk_guid=baseline.disk_guid,
        original_p7_size_sectors=p7_pre.size,
        original_p7_fs_bytes=live_root_geo["fs_bytes"],
        gpt_backup_sha256=receipt["gpt_checksum"]["sha256"],
    )

    # TOCTOU re-check immediately before GPT write
    verify_pinned_identity_unchanged(pinned)

    # Transition S0 -> S1: Rewrite GPT (remove p1..p5; preserve p6 & p7 start/type/PARTUUID/attrs; expand p7 end; create new p1)
    new_gpt_lines = [
        "label: gpt",
        f"label-id: {baseline.disk_guid.upper()}",
        "unit: sectors",
        "",
        f'{image}1 : start={data_start}, size={data_size}, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, name="Arch Data"',
        _format_sfdisk_part_line(image, 6, efi_start, efi_size, p6_pre.parttype, p6_pre.partuuid, p6_pre.attrs, p6_pre.name),
        _format_sfdisk_part_line(image, 7, root_start, root_size, p7_pre.parttype, p7_pre.partuuid, p7_pre.attrs, p7_pre.name),
        "",
    ]
    subprocess.run(["sfdisk", "--no-reread", str(image)], input="\n".join(new_gpt_lines), text=True, check=True, capture_output=True)
    journal.transition(STATE_GPT_UPDATED_PRE_RESIZE, "GPT rewritten; root ext4 not yet resized")
    if stop_after_state == STATE_GPT_UPDATED_PRE_RESIZE:
        return {"status": "STOPPED_AT_STATE", "state": STATE_GPT_UPDATED_PRE_RESIZE}

    # Transition S1 -> S2: Begin filesystem resize
    journal.transition(STATE_RESIZING_FS, "Starting offline e2fsck + resize2fs on p7")
    if stop_after_state == STATE_RESIZING_FS:
        return {"status": "STOPPED_AT_STATE", "state": STATE_RESIZING_FS}

    verify_pinned_identity_unchanged(pinned)
    subprocess.run(["truncate", "-s", str(root_size * SECTOR_SIZE), str(p7_slice)], check=True)
    run_e2fsck_strict(p7_slice, readonly=False)
    subprocess.run(["resize2fs", str(p7_slice)], check=True, capture_output=True, text=True)
    run_e2fsck_strict(p7_slice, readonly=True)
    post_root_geo = read_ext4_geometry(p7_slice)
    if post_root_geo["block_count"] <= live_root_geo["block_count"]:
        raise SafetyViolation("POSTCONDITION FAIL: Root block count did not increase after resize2fs")
    if post_root_geo["fs_bytes"] > root_size * SECTOR_SIZE:
        raise SafetyViolation("POSTCONDITION FAIL: Root filesystem exceeds partition size")
    write_slice_back(image, root_start, p7_slice, root_size)

    # Transition S2 -> S3: Root resize complete (GPT rollback NOW PERMANENTLY FORBIDDEN)
    journal.transition(STATE_FS_RESIZED, "Root ext4 expanded and verified clean", current_p7_fs_bytes=post_root_geo["fs_bytes"])
    if stop_after_state == STATE_FS_RESIZED:
        return {"status": "STOPPED_AT_STATE", "state": STATE_FS_RESIZED}

    # Transition S3 -> S4: Create /data ext4 on p1
    verify_pinned_identity_unchanged(pinned)
    p1_slice = assert_safe_output_path(str(workdir / "p1_data.ext4"), workdir)
    subprocess.run(["truncate", "-s", str(data_size * SECTOR_SIZE), str(p1_slice)], check=True)
    subprocess.run(["mkfs.ext4", "-F", "-L", "arch-data", str(p1_slice)], check=True, capture_output=True, text=True)
    run_e2fsck_strict(p1_slice, readonly=True)
    p1_geo = read_ext4_geometry(p1_slice)
    write_slice_back(image, data_start, p1_slice, data_size)
    journal.transition(STATE_DATA_FORMATTED, "Formatted /data ext4 on p1")
    if stop_after_state == STATE_DATA_FORMATTED:
        return {"status": "STOPPED_AT_STATE", "state": STATE_DATA_FORMATTED}

    # --- MANDATORY POSTCONDITION GATE (R08: never return PASS if ANY invariant fails) ---
    verify_pinned_identity_unchanged(pinned)
    post_hdrs, post_parts, _ = read_gpt_layout(image)
    verify_gpt_consistency(post_hdrs, post_parts, total_sectors)

    post_p6_slice = extract_slice(image, post_parts[6].start, post_parts[6].size, workdir / "p6_efi_post.bin", workdir)
    post_efi_sha = sha256_file(post_p6_slice)

    checks = {
        "disk_guid_preserved": post_hdrs.get("label-id", "").lower() == baseline.disk_guid.lower(),
        "post_partitions_exact": sorted(post_parts.keys()) == [1, 6, 7],
        "efi_geometry_preserved": (
            post_parts[6].start == efi_start
            and post_parts[6].end == efi_end
            and post_parts[6].size == efi_size
        ),
        "efi_identity_preserved": (
            post_parts[6].partuuid == p6_pre.partuuid
            and post_parts[6].parttype == p6_pre.parttype
            and post_parts[6].attrs == p6_pre.attrs
        ),
        "efi_bytes_unchanged": post_efi_sha == live_efi_sha256,
        "root_start_preserved": post_parts[7].start == root_start,
        "root_end_expanded_exact": post_parts[7].end == root_end and post_parts[7].size == root_size,
        "root_identity_preserved": (
            post_parts[7].partuuid == p7_pre.partuuid
            and post_parts[7].parttype == p7_pre.parttype
            and post_parts[7].attrs == p7_pre.attrs
        ),
        "root_fs_uuid_preserved": post_root_geo["uuid"] == baseline.root_fs_uuid.lower(),
        "root_fs_expanded": post_root_geo["block_count"] > live_root_geo["block_count"],
        "data_p1_geometry_exact": (
            post_parts[1].start == data_start
            and post_parts[1].end == data_end
            and post_parts[1].size == data_size
        ),
        "data_p1_distinct_uuid": bool(p1_geo["uuid"]) and p1_geo["uuid"] != baseline.root_fs_uuid.lower(),
    }
    failed = [k for k, v in checks.items() if not v]
    if failed:
        raise SafetyViolation(f"POSTCONDITION FAIL: Invariants failed: {failed}")

    journal.transition(STATE_VERIFIED_COMPLETE, "All postconditions passed")
    return {
        "status": "PASS",
        "state": STATE_VERIFIED_COMPLETE,
        "post_partitions": sorted(post_parts.keys()),
        "checks": checks,
        "root_blocks_before": live_root_geo["block_count"],
        "root_blocks_after": post_root_geo["block_count"],
        "data_p1_fs_uuid": p1_geo["uuid"],
        "data_p1_sectors": post_parts[1].size,
        "root_p7_sectors": post_parts[7].size,
    }


def rollback_gpt_from_backup(
    image_path: str,
    dump_path: str,
    journal_path: str,
    workdir_str: str,
) -> dict:
    """
    R01 Hardened GPT Rollback:
    ONLY permitted when:
    1. Journal exists, parses cleanly, and state == S1_GPT_UPDATED_PRE_RESIZE.
    2. Backup GPT dump SHA-256 matches journal.gpt_backup_sha256.
    3. Direct live ext4 measurement (`dumpe2fs -h` on live p7) proves
       `live_fs_bytes <= backup_p7_partition_bytes` (NEVER shrinks partition smaller than filesystem!).
    """
    workdir = _assert_no_traversal_or_symlinks(workdir_str, must_exist=True, allow_dir=True)
    pinned = assert_simulation_target_allowlisted(image_path)
    dump = _assert_no_traversal_or_symlinks(dump_path, must_exist=True, allow_dir=False)

    journal = OperationJournal(pathlib.Path(journal_path), workdir)
    jdata = journal.read()
    state = jdata.get("state", STATE_UNKNOWN)

    if state in ROLLBACK_FORBIDDEN_STATES or state != STATE_GPT_UPDATED_PRE_RESIZE:
        raise SafetyViolation(
            f"BLOCKED: GPT rollback forbidden in state={state}. "
            f"Automatic GPT rollback is ONLY permitted in {STATE_GPT_UPDATED_PRE_RESIZE}."
        )

    dump_sha = sha256_file(dump)
    if dump_sha != jdata.get("gpt_backup_sha256", ""):
        raise SafetyViolation("BLOCKED: GPT backup dump SHA-256 does not match operation journal")

    dump_text = dump.read_text(encoding="utf-8")
    bkp_hdrs, bkp_parts = parse_sfdisk_dump(dump_text)
    if 7 not in bkp_parts:
        raise SafetyViolation("BLOCKED: Backup GPT dump missing p7")
    bkp_p7 = bkp_parts[7]
    bkp_p7_bytes = bkp_p7.size * SECTOR_SIZE

    # Measure ACTUAL live ext4 filesystem size on disk (cannot be spoofed by journal alone!)
    _, live_parts, _ = read_gpt_layout(pinned.path)
    if 7 not in live_parts:
        # Check raw bytes at backup p7 start/size if table lost p7 before resize
        probe_start = bkp_p7.start
        probe_size = bkp_p7.size
    else:
        probe_start = live_parts[7].start
        probe_size = live_parts[7].size

    probe_slice = extract_slice(pinned.path, probe_start, probe_size, workdir / "p7_rollback_probe.ext4", workdir)
    live_geo = read_ext4_geometry(probe_slice)

    if live_geo["fs_bytes"] > bkp_p7_bytes:
        raise SafetyViolation(
            f"BLOCKED: Refusing GPT rollback because live root ext4 ({live_geo['fs_bytes']} B) "
            f"> backup p7 partition size ({bkp_p7_bytes} B)! Restoring old GPT would truncate filesystem."
        )

    verify_pinned_identity_unchanged(pinned)
    subprocess.run(
        ["sfdisk", "--no-reread", str(pinned.path)],
        input=dump_text,
        text=True,
        check=True,
        capture_output=True,
    )
    _, restored_parts, _ = read_gpt_layout(pinned.path)
    return {
        "status": "PASS",
        "rolled_back_from_state": state,
        "restored_partitions": sorted(restored_parts.keys()),
        "verified_fs_bytes": live_geo["fs_bytes"],
        "backup_p7_bytes": bkp_p7_bytes,
    }


if __name__ == "__main__":
    print("Hardened simulation engine. Run via tests/test_simulation_engine.py.")
