#!/usr/bin/env python3
"""
ARCH REBIRTH — Isolated Simulation Engine Verification Suite.

Tests safety invariants, Recovery State Machine rollback prohibitions,
Backup Receipt v2 verification, full 7-partition baseline validation,
path/TOCTOU hardening, and end-to-end consolidation on synthetic sparse
disk images under /tmp/arch_rebirth_sim_* (ZERO real-disk access).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "simulation"))
import consolidate_sim as cs  # noqa: E402


SIM_TOTAL_SECTORS = 524288  # 256 MiB sparse image
EXAMPLE_256G_TOTAL_SECTORS = 500118192
EXAMPLE_256G_EFI_START = 193779712
EXAMPLE_256G_EFI_SIZE = 1048576
EXAMPLE_256G_ROOT_START = 194828288

# Synthetic RFC 4122-style placeholder UUIDs (not from any real machine)
DISK_GUID = "11111111-2222-4333-8444-555555555555"
EFI_PARTUUID = "00000006-0000-4000-8000-000000000006"
ROOT_PARTUUID = "00000007-0000-4000-8000-000000000007"
ROOT_FS_UUID = "11111111-1111-4111-8111-111111111117"

# Standard UEFI / GPT specification partition type GUIDs
TYPE_EFI = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
TYPE_MSR = "E3C9E316-0B5C-4DB8-817D-F92DF00215AE"
TYPE_MS_DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
TYPE_WINRE = "DE94BBA4-06D1-4D40-A16A-BFD50179D6AC"
TYPE_ARCH_ROOT = "4F68BCE3-E8CD-4DB1-96E7-FBCAF984B709"


def build_sim_environment(workdir: pathlib.Path) -> dict:
    """Build synthetic 256 MiB sparse dual-boot GPT image + cryptographically bound Receipt v2."""
    img = workdir / "dualboot_sim.img"
    subprocess.run(["truncate", "-s", str(SIM_TOTAL_SECTORS * cs.SECTOR_SIZE), str(img)], check=True)

    part_specs = {
        1: cs.PartitionSpec(1, 2048, 4096, "00000001-0000-4000-8000-000000000001", TYPE_EFI, "GUID:63", "EFI system partition"),
        2: cs.PartitionSpec(2, 6144, 2048, "00000002-0000-4000-8000-000000000002", TYPE_MSR, "GUID:63", "Microsoft reserved partition"),
        3: cs.PartitionSpec(3, 8192, 184320, "00000003-0000-4000-8000-000000000003", TYPE_MS_DATA, "GUID:63", "Basic data partition"),
        6: cs.PartitionSpec(6, 192512, 16384, EFI_PARTUUID, TYPE_EFI, "", "Linux EFI"),
        7: cs.PartitionSpec(7, 208896, 102400, ROOT_PARTUUID, TYPE_ARCH_ROOT, "", "Linux Root"),
        4: cs.PartitionSpec(4, 311296, 4096, "00000004-0000-4000-8000-000000000004", TYPE_WINRE, "RequiredPartition GUID:63", "WinRE"),
        5: cs.PartitionSpec(5, 315392, 206848, "00000005-0000-4000-8000-000000000005", TYPE_MS_DATA, "", "Basic data partition"),
    }

    lines = ["label: gpt", f"label-id: {DISK_GUID}", "unit: sectors", ""]
    for pnum in [1, 2, 3, 6, 7, 4, 5]:
        sp = part_specs[pnum]
        lines.append(cs._format_sfdisk_part_line(img, sp.partnum, sp.start, sp.size, sp.parttype, sp.partuuid, sp.attrs, sp.name))
    lines.append("")
    subprocess.run(["sfdisk", "--no-reread", str(img)], input="\n".join(lines), text=True, check=True, capture_output=True)

    _, parsed_parts, dump_text = cs.read_gpt_layout(img)

    # Write deterministic synthetic EFI bytes into p6 (byte-integrity only; NOT proof of UEFI boot)
    efi_bytes = b"SYNTHETIC-EFI-PAYLOAD-FOR-BYTE-INTEGRITY-ONLY\n" * 1024
    efi_padded = efi_bytes + b"\x00" * (16384 * cs.SECTOR_SIZE - len(efi_bytes))
    efi_bkp = workdir / "efi_backup.bin"
    efi_bkp.write_bytes(efi_padded)
    efi_sha256 = cs.sha256_file(efi_bkp)
    cs.write_slice_back(img, 192512, efi_bkp, 16384)

    # Seed real ext4 on p7
    seed_dir = workdir / "seed_root"
    (seed_dir / "etc").mkdir(parents=True)
    (seed_dir / "home" / "linuxuser" / "project_sim").mkdir(parents=True)
    fstab_txt = f"UUID={ROOT_FS_UUID} / ext4 rw,relatime 0 1\nUUID=BBBB-0006 /boot vfat rw 0 2\n"
    payload_txt = "SYNTHETIC_ARCH_REBIRTH_TEST_DATA\n" * 512
    (seed_dir / "etc" / "fstab").write_text(fstab_txt, encoding="utf-8")
    (seed_dir / "home" / "linuxuser" / "project_sim" / "config.json").write_text(payload_txt, encoding="utf-8")
    os.chmod(seed_dir / "home" / "linuxuser" / "project_sim" / "config.json", 0o600)
    os.symlink("config.json", seed_dir / "home" / "linuxuser" / "project_sim" / "latest.json")

    expected_hashes = {
        "/etc/fstab": hashlib.sha256(fstab_txt.encode()).hexdigest(),
        "/home/linuxuser/project_sim/config.json": hashlib.sha256(payload_txt.encode()).hexdigest(),
    }

    p7_init = workdir / "p7_init.ext4"
    subprocess.run(["truncate", "-s", str(102400 * cs.SECTOR_SIZE), str(p7_init)], check=True)
    subprocess.run(["mkfs.ext4", "-F", "-U", ROOT_FS_UUID, "-d", str(seed_dir), str(p7_init)], check=True, capture_output=True, text=True)
    root_geo = cs.read_ext4_geometry(p7_init)
    cs.write_slice_back(img, 208896, p7_init, 102400)

    gpt_dump = workdir / "gpt_backup.sfdisk"
    gpt_dump.write_text(dump_text, encoding="utf-8")

    manifest_path = workdir / "backup_manifest.json"
    manifest_path.write_text(json.dumps({"files": expected_hashes}, indent=2), encoding="utf-8")

    restore_report = workdir / "restore_drill_report.json"
    restore_report.write_text(json.dumps({"passed": True, "checked_classes": 12}, indent=2), encoding="utf-8")

    receipt_data = {
        "schema_version": "2.0",
        "status": "VERIFIED",
        "backup_timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "source_disk_identity": {
            "disk_id": "sim-sata-ssd-source",
            "serial": "SIM-SRC-000000000001",
            "disk_guid": DISK_GUID,
            "total_sectors": SIM_TOTAL_SECTORS,
        },
        "backup_device_identity": {
            "device_id": "sim-usb-external-backup-01",
            "serial": "SIM-BKP-000000000002",
        },
        "full_backup_manifest": {
            "path": str(manifest_path),
            "sha256": cs.sha256_file(manifest_path),
        },
        "gpt_checksum": {
            "path": str(gpt_dump),
            "sha256": cs.sha256_file(gpt_dump),
        },
        "efi_checksum": {
            "path": str(efi_bkp),
            "sha256": efi_sha256,
        },
        "content_and_metadata_verification": {
            "content_sha256": True,
            "ownership": True,
            "permissions": True,
            "acl": True,
            "xattrs": True,
            "hardlinks": True,
            "symlinks": True,
            "hidden_files": True,
            "sparse_files": True,
            "git_working_tree": True,
            "python_venv": True,
            "efi_boot_files": True,
        },
        "restore_evidence": {
            "report_path": str(restore_report),
            "report_sha256": cs.sha256_file(restore_report),
            "passed": True,
        },
        "filesystem_geometry": {
            "root_fs_uuid": root_geo["uuid"],
            "root_block_size": root_geo["block_size"],
            "root_block_count": root_geo["block_count"],
        },
        "independent_recovery_test": {
            "live_media_verified": True,
            "independent_restore_passed": True,
        },
    }
    receipt_path = workdir / "backup_receipt_v2.json"
    receipt_path.write_text(json.dumps(receipt_data, indent=2), encoding="utf-8")

    baseline = cs.BaselineDiskSpec(
        disk_guid=DISK_GUID,
        total_sectors=SIM_TOTAL_SECTORS,
        partitions=parsed_parts,
        efi_sha256=efi_sha256,
        root_fs_uuid=ROOT_FS_UUID,
        root_block_size=root_geo["block_size"],
        root_block_count=root_geo["block_count"],
    )

    return {
        "image": img,
        "gpt_dump": gpt_dump,
        "receipt_path": receipt_path,
        "receipt_data": receipt_data,
        "journal_path": workdir / "operation_journal.json",
        "baseline": baseline,
        "expected_hashes": expected_hashes,
        "efi_sha256": efi_sha256,
    }


class TestArchRebirthSimulationEngine(unittest.TestCase):
    def setUp(self) -> None:
        self.workdir = pathlib.Path(tempfile.mkdtemp(prefix="arch_rebirth_sim_", dir="/tmp"))

    def tearDown(self) -> None:
        shutil.rmtree(self.workdir, ignore_errors=True)

    # ================= UNIT TESTS =================
    def test_unit_256gb_exact_sector_math(self) -> None:
        layout = cs.compute_micron_target_layout(
            EXAMPLE_256G_TOTAL_SECTORS, EXAMPLE_256G_EFI_START, EXAMPLE_256G_EFI_SIZE, EXAMPLE_256G_ROOT_START
        )
        self.assertEqual(layout["data_p1"], (2048, 193779711, 193777664))
        self.assertEqual(layout["efi_p6"], (193779712, 194828287, 1048576))
        self.assertEqual(layout["root_p7"], (194828288, 500117503, 305289216))

    # ================= SAFE ROLLBACK STATE MACHINE TESTS =================
    def test_safe_rollback_allowed_in_S1_pre_resize(self) -> None:
        env = build_sim_environment(self.workdir)
        r = cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
            stop_after_state=cs.STATE_GPT_UPDATED_PRE_RESIZE,
        )
        self.assertEqual(r["state"], cs.STATE_GPT_UPDATED_PRE_RESIZE)
        rb = cs.rollback_gpt_from_backup(
            str(env["image"]), str(env["gpt_dump"]), str(env["journal_path"]), str(self.workdir)
        )
        self.assertEqual(rb["status"], "PASS")
        self.assertEqual(rb["restored_partitions"], [1, 2, 3, 4, 5, 6, 7])

    def test_rollback_forbidden_in_S2_resizing_fs(self) -> None:
        env = build_sim_environment(self.workdir)
        cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
            stop_after_state=cs.STATE_RESIZING_FS,
        )
        with self.assertRaises(cs.SafetyViolation):
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(env["journal_path"]), str(self.workdir)
            )

    def test_rollback_forbidden_in_S3_after_root_expanded(self) -> None:
        env = build_sim_environment(self.workdir)
        cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
            stop_after_state=cs.STATE_FS_RESIZED,
        )
        with self.assertRaises(cs.SafetyViolation):
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(env["journal_path"]), str(self.workdir)
            )

    def test_rollback_forbidden_in_S4_data_formatted(self) -> None:
        env = build_sim_environment(self.workdir)
        cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
            stop_after_state=cs.STATE_DATA_FORMATTED,
        )
        with self.assertRaises(cs.SafetyViolation):
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(env["journal_path"]), str(self.workdir)
            )

    def test_rollback_forbidden_when_journal_missing_or_corrupt(self) -> None:
        env = build_sim_environment(self.workdir)
        with self.assertRaises(cs.SafetyViolation):
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(self.workdir / "missing_journal.json"), str(self.workdir)
            )
        bad_j = self.workdir / "corrupt_journal.json"
        bad_j.write_text("{not-valid-json", encoding="utf-8")
        with self.assertRaises(cs.SafetyViolation):
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(bad_j), str(self.workdir)
            )

    def test_rollback_forbidden_even_with_spoofed_S1_if_ext4_already_expanded(self) -> None:
        """Defense in depth: even if journal is tampered back to S1 after resize, live dumpe2fs size blocks truncation."""
        env = build_sim_environment(self.workdir)
        cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
            stop_after_state=cs.STATE_FS_RESIZED,
        )
        j = json.loads(env["journal_path"].read_text(encoding="utf-8"))
        j["state"] = cs.STATE_GPT_UPDATED_PRE_RESIZE
        env["journal_path"].write_text(json.dumps(j), encoding="utf-8")

        with self.assertRaises(cs.SafetyViolation) as ctx:
            cs.rollback_gpt_from_backup(
                str(env["image"]), str(env["gpt_dump"]), str(env["journal_path"]), str(self.workdir)
            )
        self.assertIn("truncate filesystem", str(ctx.exception))

    # ================= BACKUP RECEIPT V2 NEGATIVE TESTS =================
    def test_rejects_forged_bare_verified_receipt(self) -> None:
        env = build_sim_environment(self.workdir)
        forged = self.workdir / "forged.json"
        forged.write_text(json.dumps({"status": "VERIFIED"}), encoding="utf-8")
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(
                str(env["image"]), str(forged), env["baseline"], str(self.workdir), str(env["journal_path"])
            )

    def test_rejects_stale_backup_receipt(self) -> None:
        env = build_sim_environment(self.workdir)
        stale = dict(env["receipt_data"])
        stale["backup_timestamp"] = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=48)).isoformat()
        p = self.workdir / "stale.json"
        p.write_text(json.dumps(stale), encoding="utf-8")
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(
                str(env["image"]), str(p), env["baseline"], str(self.workdir), str(env["journal_path"])
            )

    def test_rejects_same_disk_backup_device(self) -> None:
        env = build_sim_environment(self.workdir)
        same = json.loads(json.dumps(env["receipt_data"]))
        same["backup_device_identity"]["serial"] = same["source_disk_identity"]["serial"]
        p = self.workdir / "same_disk.json"
        p.write_text(json.dumps(same), encoding="utf-8")
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(
                str(env["image"]), str(p), env["baseline"], str(self.workdir), str(env["journal_path"])
            )

    def test_rejects_mismatched_geometry_in_receipt(self) -> None:
        env = build_sim_environment(self.workdir)
        bad_geo = json.loads(json.dumps(env["receipt_data"]))
        bad_geo["filesystem_geometry"]["root_block_count"] += 1
        p = self.workdir / "bad_geo.json"
        p.write_text(json.dumps(bad_geo), encoding="utf-8")
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(
                str(env["image"]), str(p), env["baseline"], str(self.workdir), str(env["journal_path"])
            )

    # ================= FULL 7-PARTITION VALIDATION NEGATIVE TESTS =================
    def test_rejects_wrong_parttype_size_uuid_diskguid_and_attrs(self) -> None:
        env = build_sim_environment(self.workdir)
        base = env["baseline"]

        b_guid = cs.BaselineDiskSpec(
            "99999999-2222-4333-8444-555555555555", base.total_sectors, base.partitions,
            base.efi_sha256, base.root_fs_uuid, base.root_block_size, base.root_block_count,
        )
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(str(env["image"]), str(env["receipt_path"]), b_guid, str(self.workdir), str(env["journal_path"]))

        bad_parts_type = dict(base.partitions)
        p3 = bad_parts_type[3]
        bad_parts_type[3] = cs.PartitionSpec(p3.partnum, p3.start, p3.size, p3.partuuid, TYPE_ARCH_ROOT, p3.attrs, p3.name)
        b_type = cs.BaselineDiskSpec(base.disk_guid, base.total_sectors, bad_parts_type, base.efi_sha256, base.root_fs_uuid, base.root_block_size, base.root_block_count)
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(str(env["image"]), str(env["receipt_path"]), b_type, str(self.workdir), str(env["journal_path"]))

        bad_parts_sz = dict(base.partitions)
        p5 = bad_parts_sz[5]
        bad_parts_sz[5] = cs.PartitionSpec(p5.partnum, p5.start, p5.size - 2048, p5.partuuid, p5.parttype, p5.attrs, p5.name)
        b_sz = cs.BaselineDiskSpec(base.disk_guid, base.total_sectors, bad_parts_sz, base.efi_sha256, base.root_fs_uuid, base.root_block_size, base.root_block_count)
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(str(env["image"]), str(env["receipt_path"]), b_sz, str(self.workdir), str(env["journal_path"]))

        b_uuid = cs.BaselineDiskSpec(base.disk_guid, base.total_sectors, base.partitions, base.efi_sha256, "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee", base.root_block_size, base.root_block_count)
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(str(env["image"]), str(env["receipt_path"]), b_uuid, str(self.workdir), str(env["journal_path"]))

        bad_parts_attr = dict(base.partitions)
        p4 = bad_parts_attr[4]
        bad_parts_attr[4] = cs.PartitionSpec(p4.partnum, p4.start, p4.size, p4.partuuid, p4.parttype, "WRONG_ATTR", p4.name)
        b_attr = cs.BaselineDiskSpec(base.disk_guid, base.total_sectors, bad_parts_attr, base.efi_sha256, base.root_fs_uuid, base.root_block_size, base.root_block_count)
        with self.assertRaises(cs.SafetyViolation):
            cs.consolidate_simulated_image(str(env["image"]), str(env["receipt_path"]), b_attr, str(self.workdir), str(env["journal_path"]))

    def test_rejects_inconsistent_overlapping_gpt(self) -> None:
        hdrs = {"label": "gpt", "label-id": DISK_GUID, "first-lba": "34", "last-lba": "524254"}
        overlap = {
            1: cs.PartitionSpec(1, 2048, 10000, "a", TYPE_EFI),
            2: cs.PartitionSpec(2, 8000, 10000, "b", TYPE_MSR),
        }
        with self.assertRaises(cs.SafetyViolation):
            cs.verify_gpt_consistency(hdrs, overlap, SIM_TOTAL_SECTORS)

    # ================= HARDENING NEGATIVE TESTS =================
    def test_rejects_dev_traversal_symlink_hardlink_arbitrary_output_and_toctou(self) -> None:
        env = build_sim_environment(self.workdir)

        for dev in ["/dev/sda", "/dev/sda7", "/dev/nvme0n1"]:
            with self.assertRaises(cs.SafetyViolation):
                cs.assert_simulation_target_allowlisted(dev)

        with self.assertRaises(cs.SafetyViolation):
            cs.assert_simulation_target_allowlisted(f"{self.workdir}/../etc/passwd")

        sym_dev = self.workdir / "sym_dev.img"
        os.symlink("/dev/sda", sym_dev)
        with self.assertRaises(cs.SafetyViolation):
            cs.assert_simulation_target_allowlisted(str(sym_dev))

        sym_dir = self.workdir / "sym_sub"
        os.symlink("/tmp", sym_dir)
        with self.assertRaises(cs.SafetyViolation):
            cs.assert_safe_output_path(str(sym_dir / "out.bin"), self.workdir)

        hl = self.workdir / "hardlink.img"
        os.link(env["image"], hl)
        with self.assertRaises(cs.SafetyViolation):
            cs.assert_simulation_target_allowlisted(str(env["image"]))
        hl.unlink()

        with self.assertRaises(cs.SafetyViolation):
            cs.assert_safe_output_path("/home/linuxuser/outside.bin", self.workdir)

        pinned = cs.assert_simulation_target_allowlisted(str(env["image"]))
        alt = self.workdir / "alt.img"
        alt.write_bytes(b"\x00" * 4096)
        os.replace(alt, env["image"])
        with self.assertRaises(cs.SafetyViolation):
            cs.verify_pinned_identity_unchanged(pinned)

    def test_strict_e2fsck_rejects_corrupt_filesystem(self) -> None:
        bad_fs = self.workdir / "corrupt.ext4"
        bad_fs.write_bytes(b"\x00" * (2 * 1024 * 1024))
        with self.assertRaises(cs.SafetyViolation):
            cs.run_e2fsck_strict(bad_fs, readonly=True)

    # ================= FULL INTEGRATION TEST =================
    def test_integration_full_consolidation(self) -> None:
        env = build_sim_environment(self.workdir)
        res = cs.consolidate_simulated_image(
            str(env["image"]), str(env["receipt_path"]), env["baseline"],
            str(self.workdir), str(env["journal_path"]),
        )
        self.assertEqual(res["status"], "PASS")
        self.assertEqual(res["state"], cs.STATE_VERIFIED_COMPLETE)
        self.assertEqual(res["post_partitions"], [1, 6, 7])
        self.assertTrue(all(res["checks"].values()))

        j = json.loads(env["journal_path"].read_text(encoding="utf-8"))
        self.assertEqual(j["state"], cs.STATE_VERIFIED_COMPLETE)
        self.assertEqual([h["to"] for h in j["history"]], [
            cs.STATE_PRE_GPT,
            cs.STATE_GPT_UPDATED_PRE_RESIZE,
            cs.STATE_RESIZING_FS,
            cs.STATE_FS_RESIZED,
            cs.STATE_DATA_FORMATTED,
            cs.STATE_VERIFIED_COMPLETE,
        ])

        p7_after = cs.extract_slice(env["image"], 208896, res["root_p7_sectors"], self.workdir / "p7_verify.ext4", self.workdir)
        for vpath, exp_sha in env["expected_hashes"].items():
            out = subprocess.run(["debugfs", "-R", f"cat {vpath}", str(p7_after)], check=True, capture_output=True).stdout
            self.assertEqual(hashlib.sha256(out).hexdigest(), exp_sha)

        stat_out = subprocess.run(["debugfs", "-R", "stat /home/linuxuser/project_sim/config.json", str(p7_after)], check=True, capture_output=True, text=True).stdout
        self.assertIn("Mode:  0600", stat_out)
        link_out = subprocess.run(["debugfs", "-R", "stat /home/linuxuser/project_sim/latest.json", str(p7_after)], check=True, capture_output=True, text=True).stdout
        self.assertIn("Type: symlink", link_out)


if __name__ == "__main__":
    unittest.main(verbosity=2)
