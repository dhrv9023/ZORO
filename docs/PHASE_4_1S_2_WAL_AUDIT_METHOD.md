# Phase 4.1S.2: WAL-Aware Credential Audit Method

Date: 2026-12-13. **Verdict: CONDITIONAL PASS.**

The method found fabricated credentials held only in a WAL and left the synthetic originals byte-identical
(15/15 checks). **The condition:** it makes a temporary plaintext copy of the database. That departs from the
"no additional plaintext copies" rule of Phase 4.1S.1 and needs your explicit acceptance.

The real voice-validation database was not opened, read, listed or hashed in this phase. No application code
changed.

## 1. Why the previous method refuses a non-empty WAL

In WAL mode, committed changes sit in `zoro.db-wal` until a checkpoint moves them into `zoro.db`.
`strict_audit.py` opens with `immutable=1`, which tells SQLite the file cannot change: it takes no locks, creates
no side files and **ignores the WAL**. It would report "nothing found" while never seeing the data. In the test,
a 4,096-byte database with a 206,032-byte WAL showed **zero tables** this way. So the wrapper refuses instead.

A normal or `mode=ro` open does read the WAL, but touches the originals: `mode=ro` creates side files (Phase
4.1S.1), and closing a normal connection checkpoints and deletes the WAL (control check below).

## 2. Consistency considerations

| Point | Handling |
|---|---|
| Database and WAL copied at different moments can disagree | All files of the set are held open together while read |
| A running ZORO could write mid-copy | Opened with Windows share mode 0: refused if anyone has a file open, and nobody can open one while held |
| `-shm` | An index SQLite can rebuild. Read and hashed, **not copied** |
| Crash leftovers | SQLite's recovery, on the copy, keeps committed transactions and discards torn or uncommitted frames |
| Rollback journal present | Refused: not the expected state |

SQLite documents its online backup API for copying live databases. It is not used here because it requires
opening the original with SQLite.

## 3. Proposed procedure (`wal_audit.py`)

1. Refuse if the database is missing, has a `-journal`, or any file is in use.
2. Open `zoro.db`, `-wal` and `-shm` with share mode 0, read them, record size and SHA-256, close.
3. Write the database and WAL to a new `zoro-audit-*` folder under the user's temporary folder. Check the copies'
   SHA-256.
4. Scan **only the copy**, with `mode=ro`: integrity check, then the existing scanner.
5. Delete the temporary folder, whatever happened.
6. Re-read the originals and confirm the same files and SHA-256.

Output: paths, file sizes and hashes, table, record id, column, detection category, count. A failure prints only
the error type.

**Does the scanner modify its input or create side files?** Yes, beside its input: a `-shm`. That is why it is
only ever given the copy.

## 4. Synthetic test results

SQLite 3.49.1. Databases were built with the app's own migrations and fabricated values, by a writer that exits
without closing.

| Check | Result |
|---|---|
| Ignoring the WAL gives a false "nothing there" | Pass |
| WAL-backed potential credential detected | Pass |
| Normal memory and normal message not flagged | Pass |
| Originals identical: file names, SHA-256, size, modified time | Pass |
| Output holds no stored content | Pass |
| Temporary copy removed | Pass |
| Rows in the main file and rows only in the WAL both found | Pass |
| Uncommitted rows, already written to the WAL, not reported | Pass |
| Their bytes nevertheless remain in the WAL file | Confirmed (limitation) |
| Torn last frame: that commit lost, earlier ones found (2 matches before, 1 after) | Pass |
| Works with no `-shm`; creates none beside the original | Pass |
| Refuses while another process has the database open | Pass |
| A new connection cannot open the database while it is held | Pass |
| Scanner failure: only the error type printed, copy removed, originals unchanged | Pass |
| Control: a normal open changes the originals (`-wal`, `-shm` gone) | Confirmed |

The first torn-frame test passed without damaging any commit (it cut stale frames), so it was rewritten to
prove the last commit is lost.

### Hash comparison (synthetic database, one run)

| File | SHA-256 before | Same after |
|---|---|---|
| `zoro.db` | `42f67cde08aaa4db17432058fdd3521a7199a1dfd4afe740ca486d6b49226302` | Yes |
| `zoro.db-wal` | `7e496a7cdb287d1d72bf15a3673ce415b4c6c58e1e76ccd591e287cfbe1422bc` | Yes |
| `zoro.db-shm` | `86e1b5df0ffe3dc86f74e0ac46ba1d8909f92bede48ba84af51bf862b9f054fd` | Yes |

## 5. Limitations

- **The temporary copy holds whatever the database holds.** Deleting it is not secure erasure. Antivirus,
  indexing or backup tools could read it while it exists. If the run is killed, a `zoro-audit-*` folder may be
  left behind and must be deleted by hand.
- Only committed, live rows are read. Deleted or replaced rows, uncommitted frames and free space can still hold
  text that is not reported.
- A torn commit is not scanned.
- Detection is heuristic, with the limits in the Phase 4.1S.1 report. A plain word with no context is missed.
- Logs are outside this audit.
- Reading a file may update its last-access time. This was not tested.
- Another program holding a file (for example antivirus) causes a refusal; retry rather than work around it.
- Windows only.
- An older schema is fine: tables that do not exist are skipped.

Note on the real database: its WAL size, seen in an earlier listing, does not show how much it holds. A freshly
created synthetic database has a WAL of the same size.

## 6. Before auditing the real database

1. You review this and explicitly authorise the run, **including the temporary plaintext copy**.
2. Close every ZORO build, including the voice-validation one. The tool refuses otherwise.
3. Confirm the tools are unchanged, then rerun the synthetic checks and require 15/15:

   | File | SHA-256 |
   |---|---|
   | `wal_audit.py` | `a8440410b36820907b67948b234eaebbafc750ad0a9ec7e66b1c7bb0308e6ac7` |
   | `strict_audit.py` (categories) | `81cda667a74935bacab1e165b9dc4708996651f7329f2f4124ad80c42a92f76e` |
   | `credential_guard.py` | `359349974f1bbf726470ca0ee021e437a5207bacfa700cfbe8f5ded7d9800ed3` |

4. Run, once:
   `python wal_audit.py E:\zoro\ZORO-voice-validation-data\data\zoro.db` (with the Phase 4 backend environment).
5. Require: "source unchanged: True" and "temporary copy removed: True". Otherwise stop and report.
6. Confirm no `zoro-audit-*` folder remains, and record the result. Change nothing in the database.

The two tools and `wal_tests.py` are in the session's temporary scratch folder, not in the repository. If it is
cleared, they must be rebuilt and revalidated.

## 7. Authorised run on the real voice-validation database (2026-12-13)

Run once, after separate explicit authorisation that included the temporary plaintext copy.

**Result: 0 potential matches.** No record ids and no detection categories.

| Check | Result |
|---|---|
| Tool files matched the SHA-256 values in section 6 | Yes |
| Synthetic checks rerun immediately before | 15/15 |
| ZORO processes running | None, so none had to be closed |
| Exclusive lock obtained on all three files | Yes |
| SQLite integrity check on the copy | Passed |
| Originals unchanged (same files, same SHA-256) | Yes; names, sizes and modified times also identical |
| Temporary copy removed, no `zoro-audit-*` folder left | Yes |

| Original file | Bytes | SHA-256, identical before and after |
|---|---|---|
| `zoro.db` | 4,096 | `5c9dec1886cc01f5f2307ee1ea87f9b32a4cef0f8f9a2c68beebc558013bedab` |
| `zoro.db-wal` | 206,032 | `0acd85226589814862b2a39948f6e61a3e3bbe0b9537a7949a5dd4f8fc96040a` |
| `zoro.db-shm` | 32,768 | `df5ce0a7ef659336b37536c9c36d0b3593fd9f56b077c00f757a2fb02b8a3ff2` |

**The temporary copy was deleted, but that is not guaranteed secure erasure:** its blocks may remain on disk
until overwritten. The result has the limits in section 5; in particular it does not prove the database is free
of credentials, and logs were not scanned. No record was changed.
