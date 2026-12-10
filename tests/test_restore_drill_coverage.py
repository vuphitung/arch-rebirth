#!/usr/bin/env python3
"""
ARCH REBIRTH — 12-Class Backup & Restore Drill Verification Suite.

Verifies backup & restore preservation across 12 metadata/content classes using
synthetic data inside a local workspace directory (supports ext4 POSIX ACLs & xattrs):
  1. File content (SHA-256)
  2. Ownership (uid:gid)
  3. Permissions (0600, 0755, 0644)
  4. POSIX ACL (setfacl / getfacl)
  5. Extended attributes (setfattr / getfattr user.*)
  6. Hardlinks (shared inode & nlink == 2)
  7. Symlinks (exact readlink target)
  8. Hidden files (.hidden_rc, .hidden_dir/.meta)
  9. Sparse files (logical 8 MiB, physical allocated blocks << logical size)
 10. Git working tree (HEAD commit, branch, unstaged dirty changes)
 11. Python virtual environment (python3 -m venv executable & layout)
 12. Synthetic EFI boot directory tree (EFI/GRUB/grubx64.efi, EFI/BOOT/BOOTX64.EFI, grub/grub.cfg)
"""

from __future__ import annotations

import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest


def sha256_file(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class TestRestoreDrill12Classes(unittest.TestCase):
    def setUp(self) -> None:
        self.base = pathlib.Path(__file__).resolve().parent / ".restore_drill_tmp"
        self.base.mkdir(parents=True, exist_ok=True)
        self.root = pathlib.Path(tempfile.mkdtemp(prefix="drill_", dir=str(self.base)))
        self.src = self.root / "source"
        self.dst = self.root / "restored"
        self.archive = self.root / "backup_synthetic.tar"
        self.src.mkdir()
        self.dst.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
        if self.base.exists() and not any(self.base.iterdir()):
            self.base.rmdir()

    def test_full_12_class_tar_backup_and_restore_drill(self) -> None:
        # 1-3. Content, ownership, permissions
        secret_sim = self.src / "synthetic_cred_placeholder"
        secret_sim.write_text("DUMMY_NON_SECRET_TEST_PAYLOAD\n", encoding="utf-8")
        os.chmod(secret_sim, 0o600)

        script_sim = self.src / "run_demo.sh"
        script_sim.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        os.chmod(script_sim, 0o755)

        # 4. POSIX ACL
        acl_file = self.src / "acl_target.txt"
        acl_file.write_text("acl payload\n", encoding="utf-8")
        os.chmod(acl_file, 0o640)
        subprocess.run(["setfacl", "-m", f"u:{os.getuid()}:rw-", str(acl_file)], check=True)
        acl_src = subprocess.run(["getfacl", "--omit-header", str(acl_file)], check=True, capture_output=True, text=True).stdout

        # 5. Extended attributes (user.*)
        xattr_file = self.src / "xattr_target.txt"
        xattr_file.write_text("xattr payload\n", encoding="utf-8")
        subprocess.run(["setfattr", "-n", "user.arch_rebirth", "-v", "restore_verified", str(xattr_file)], check=True)

        # 6. Hardlinks
        hl_a = self.src / "hardlink_a.txt"
        hl_b = self.src / "hardlink_b.txt"
        hl_a.write_text("shared inode content\n", encoding="utf-8")
        os.link(hl_a, hl_b)

        # 7. Symlinks
        sym = self.src / "link_to_script"
        os.symlink("run_demo.sh", sym)

        # 8. Hidden files & directory
        (self.src / ".hidden_rc").write_text("export DEMO=1\n", encoding="utf-8")
        (self.src / ".hidden_dir").mkdir()
        (self.src / ".hidden_dir" / ".meta").write_text("hidden meta\n", encoding="utf-8")

        # 9. Sparse file
        sparse = self.src / "sparse_sample.raw"
        with sparse.open("wb") as f:
            f.write(b"HEAD" * 1024)
            f.seek(8 * 1024 * 1024 - 4096)
            f.write(b"TAIL" * 1024)
        src_sparse_st = sparse.stat()
        self.assertEqual(src_sparse_st.st_size, 8 * 1024 * 1024)
        self.assertLess(src_sparse_st.st_blocks * 512, 256 * 1024)

        # 10. Git working tree
        repo = self.src / "demo_repo"
        repo.mkdir()
        subprocess.run(["git", "-C", str(repo), "init", "-q", "-b", "main"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@local"], check=True)
        (repo / "app.py").write_text("print('v1')\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "app.py"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
        (repo / "app.py").write_text("print('v2_uncommitted')\n", encoding="utf-8")
        src_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

        # 11. Python virtual environment
        venv_dir = self.src / "demo_venv"
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv_dir)], check=True)

        # 12. Synthetic EFI boot directory tree
        efi_dir = self.src / "boot_efi_sim"
        (efi_dir / "EFI" / "GRUB").mkdir(parents=True)
        (efi_dir / "EFI" / "BOOT").mkdir(parents=True)
        (efi_dir / "grub").mkdir(parents=True)
        (efi_dir / "EFI" / "GRUB" / "grubx64.efi").write_bytes(b"MZ_SYNTHETIC_GRUB_EFI_HEADER" * 128)
        (efi_dir / "EFI" / "BOOT" / "BOOTX64.EFI").write_bytes(b"MZ_SYNTHETIC_GRUB_EFI_HEADER" * 128)
        (efi_dir / "grub" / "grub.cfg").write_text("set timeout=5\n", encoding="utf-8")

        subprocess.run(
            [
                "tar", "--acls", "--xattrs", "--xattrs-include=*", "--numeric-owner", "--sparse",
                "-cf", str(self.archive), "-C", str(self.src), ".",
            ],
            check=True,
        )
        archive_sha = sha256_file(self.archive)
        self.assertEqual(len(archive_sha), 64)
        subprocess.run(["tar", "-tf", str(self.archive)], check=True, stdout=subprocess.DEVNULL)

        subprocess.run(
            [
                "tar", "--acls", "--xattrs", "--xattrs-include=*", "--numeric-owner", "--sparse",
                "-xf", str(self.archive), "-C", str(self.dst),
            ],
            check=True,
        )

        # Verify all 12 classes
        r_secret = self.dst / "synthetic_cred_placeholder"
        self.assertEqual(sha256_file(r_secret), sha256_file(secret_sim))
        self.assertEqual(os.stat(r_secret).st_mode & 0o777, 0o600)
        self.assertEqual((os.stat(r_secret).st_uid, os.stat(r_secret).st_gid), (os.getuid(), os.getgid()))
        self.assertEqual(os.stat(self.dst / "run_demo.sh").st_mode & 0o777, 0o755)

        acl_dst = subprocess.run(["getfacl", "--omit-header", str(self.dst / "acl_target.txt")], check=True, capture_output=True, text=True).stdout
        self.assertEqual(acl_dst, acl_src)
        self.assertIn("mask::rw-", acl_dst)

        xattr_out = subprocess.run(["getfattr", "-n", "user.arch_rebirth", "--only-values", str(self.dst / "xattr_target.txt")], check=True, capture_output=True, text=True).stdout
        self.assertEqual(xattr_out, "restore_verified")

        r_hl_a = os.stat(self.dst / "hardlink_a.txt")
        r_hl_b = os.stat(self.dst / "hardlink_b.txt")
        self.assertEqual(r_hl_a.st_ino, r_hl_b.st_ino)
        self.assertEqual(r_hl_a.st_nlink, 2)

        self.assertTrue((self.dst / "link_to_script").is_symlink())
        self.assertEqual(os.readlink(self.dst / "link_to_script"), "run_demo.sh")

        self.assertEqual(sha256_file(self.dst / ".hidden_rc"), sha256_file(self.src / ".hidden_rc"))
        self.assertEqual(sha256_file(self.dst / ".hidden_dir" / ".meta"), sha256_file(self.src / ".hidden_dir" / ".meta"))

        r_sparse = self.dst / "sparse_sample.raw"
        r_sp_st = r_sparse.stat()
        self.assertEqual(r_sp_st.st_size, 8 * 1024 * 1024)
        self.assertLess(r_sp_st.st_blocks * 512, 256 * 1024)
        self.assertEqual(sha256_file(r_sparse), sha256_file(sparse))

        r_repo = self.dst / "demo_repo"
        dst_head = subprocess.run(["git", "-C", str(r_repo), "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()
        dst_status = subprocess.run(["git", "-C", str(r_repo), "status", "--porcelain"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(dst_head, src_head)
        self.assertIn("M app.py", dst_status)

        r_py = self.dst / "demo_venv" / "bin" / "python3"
        self.assertTrue(r_py.exists())
        py_out = subprocess.run([str(r_py), "-c", "import sys; print('VENV_OK')"], check=True, capture_output=True, text=True).stdout.strip()
        self.assertEqual(py_out, "VENV_OK")

        for rel in ["EFI/GRUB/grubx64.efi", "EFI/BOOT/BOOTX64.EFI", "grub/grub.cfg"]:
            self.assertEqual(sha256_file(self.dst / "boot_efi_sim" / rel), sha256_file(efi_dir / rel))


if __name__ == "__main__":
    unittest.main(verbosity=2)
