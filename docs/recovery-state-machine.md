# Recovery State Machine & Operation Journal

ARCH REBIRTH uses a durable JSON operation journal (`operation_journal.json`) and explicit state transitions to eliminate the most dangerous failure mode in partition consolidation: **rolling back an old GPT table after the root filesystem has begun or completed expansion, which would silently truncate the `ext4` filesystem**.

## State Transition Model

### Simulation & Recovery Reference Model (`scripts/simulation/consolidate_sim.py`)

```text
[S0_PRE_GPT]
     │  (Preconditions + 7-partition baseline + Backup Receipt v2 verified)
     ▼
[S1_GPT_UPDATED_PRE_RESIZE] ──(Error before resize2fs)──► SAFE GPT ROLLBACK ALLOWED
     │                                                    (Hard check: live fs_bytes <= old p7 bytes)
     │  (Durable fsync journal write BEFORE resize2fs)
     ▼
[S2_RESIZING_FS] ─────────────(Crash / interruption)────► GPT ROLLBACK FORBIDDEN
     │                                                    (Diagnose with smartctl + e2fsck -fn; restore backup)
     │  (resize2fs OK + e2fsck -fn OK + block count grew)
     ▼
[S3_FS_RESIZED] ──────────────(Post-resize failure)─────► GPT ROLLBACK FORBIDDEN
     │                                                    (Keep expanded GPT; fix downstream or restore backup)
     │  (mkfs.ext4 /data + e2fsck -fn OK)
     ▼
[S4_DATA_FORMATTED] ──────────(Verification failure)────► GPT ROLLBACK FORBIDDEN
     │
     │  (All postconditions verified)
     ▼
[S5_VERIFIED_COMPLETE]

[S_UNKNOWN_OR_CORRUPT] (Missing/invalid journal) ───────► GPT ROLLBACK FORBIDDEN (Fail-Closed)
```

### Real-World Staged PoC Flow (`scripts/prototype/`)

In the real-world online migration, `/data` creation and boot cleanup were executed **before** root expansion (separated by a controlled reboot), using fine-grained pending/hold states:

```text
S0_PRE_GPT
  → S1_GPT_WRITE_PENDING
  → S1_STAGE1_GPT_WRITTEN_PRE_KERNEL_SYNC
  → S1_DATA_FORMATTED_AND_MOUNTED
  → S1B_BOOT_CLEANUP_COMPLETE          (Controlled reboot verified here)
  → S2_ROOT_GPT_PENDING
  → S2_ROOT_GPT_WRITTEN_PRE_KERNEL
  → S2_RESIZING_FS                     (POINT OF NO GPT ROLLBACK)
  → S3_FS_RESIZED                      (Final reboot verified here)
```

If any readback, kernel synchronization (`partx` / `resizepart`), or geometry verification fails mid-stage, the scripts transition to an explicit `*_HOLD` state (for example `S1_POST_GPT_READBACK_MISMATCH_HOLD`, `S1_KERNEL_SYNC_FAILED_HOLD`, `S2_KERNEL_RESIZEPART_FAILED_HOLD`) and halt immediately without automatically formatting, resizing, or rolling back.

## Rollback Decision Matrix

| State | Physical Disk State | Old GPT Rollback Allowed? | Required Recovery Action |
|---|---|---|---|
| `S0_PRE_GPT` | No disk writes performed | Not needed | Abort cleanly; system unchanged |
| `S1_GPT_UPDATED_PRE_RESIZE` | GPT written, root `ext4` not yet resized | **YES — ONLY IF** journal confirms pre-resize **AND** direct `dumpe2fs -h` confirms `live_fs_bytes <= backup_p7_bytes` | Restore SHA-256-verified GPT backup and verify `e2fsck -fn` |
| `S2_RESIZING_FS` | `resize2fs` in progress or interrupted | **STRICTLY FORBIDDEN** | Stop immediately; check `smartctl` and `e2fsck -fn`; recover from independent backup if inconsistent |
| `S3_FS_RESIZED` | Root `ext4` expanded beyond old partition end | **STRICTLY FORBIDDEN** | Keep expanded GPT; fix mount/boot issues or restore from backup |
| `S4_DATA_FORMATTED` | Root expanded and `/data` formatted | **STRICTLY FORBIDDEN** | Keep new GPT; fix mount/UUID/GRUB or restore from backup |
| `S5_VERIFIED_COMPLETE` | Migration verified complete | **STRICTLY FORBIDDEN** | No automatic rollback |
| `S_UNKNOWN_OR_CORRUPT` | Missing, unreadable, or tampered journal | **STRICTLY FORBIDDEN** | Fail-closed; inspect manually via `sfdisk -d`, `dumpe2fs -h`, `smartctl -a` |

## Durable Journal Implementation

Every journal update uses crash-safe atomic replacement:

1. Open temporary file with `os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW` and mode `0600`.
2. Write serialized JSON and call `os.fsync(fd)`.
3. Atomically rename via `os.replace(tmp, journal_path)`.
4. Open the parent directory and call `os.fsync(dfd)` so directory metadata persists.

## Defense-in-Depth Against Journal Tampering

In `scripts/simulation/consolidate_sim.py`, `rollback_gpt_from_backup()` does **not** trust the journal alone. Even if the journal is manually tampered back to `S1_GPT_UPDATED_PRE_RESIZE` after `resize2fs`, the engine directly reads live `ext4` geometry via `dumpe2fs -h` and raises `SafetyViolation` whenever `live_fs_bytes > backup_p7_partition_bytes`. This behavior is covered by automated negative tests in [`tests/test_simulation_engine.py`](../tests/test_simulation_engine.py).
