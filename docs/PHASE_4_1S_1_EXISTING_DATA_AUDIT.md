# Phase 4.1S.1: Existing Credential Exposure Audit

Date: 2026-12-13. **Status: completed for the two databases in scope. 0 potential matches.**

A zero result means the scanner's patterns matched nothing. **It does not show these databases are free of
credentials** (see Limitations). The application log was not part of this audit.

## Results

| Database | Size, last changed | Potential matches | Record ids | Categories |
|---|---|---|---|---|
| `C:\Users\dhruv\AppData\Local\ZORO\data\zoro.db` | 81,920 bytes, 2026-12-04 | **0** | none | none |
| `C:\Users\dhruv\AppData\Local\ZORO\backups\zoro-before-v3-20261204-204448.db` | 73,728 bytes, 2026-12-04 | **0** | none | none |

Confirmed matches: 0. Possible matches: 0. Databases that could not be inspected: none.
No record was changed, and no credential content was displayed, logged or copied.

## Methodology

**Scanner:** `backend/zoro/security/credential_guard.py`, uncommitted on top of `91d2a8c`, SHA-1
`6a4a061e0b4b04305901e74cdf7add5ec8aabdb4`, run through `strict_audit.py` (a wrapper in the session scratch
folder, outside the application code). The wrapper opens every connection with `mode=ro&immutable=1`, prints
only paths, record ids, categories and counts, reports only an error type on failure, and refuses a database
with unwritten `-wal` changes.

**Checked before touching your data,** on a synthetic WAL database: every open used those settings; no write was
attempted (a SQLite authorizer denied anything but reads); the database and folder were identical afterwards,
including modification times; no `-shm` or `-wal` file was created; the planted value was found.

**During the scan:** no ZORO process was running. Names, sizes, modification times and SHA-256 of every file in
the `data` and `backups` folders were identical before and after. Neither database had side files.

An earlier attempt the same day stopped before scanning, because the scanner run on its own creates `-shm` and
`-wal` files beside a database. The Phase 4.1S report called that command read-only without saying so.

## Limitations

- Detection is heuristic. A plain word with no label or context, a secret split across records, spelled out or
  obfuscated, or described in a language other than English can be missed.
- Only memories, chat messages, conversation titles and action records were read, in the columns that hold text.
- Not read: settings, the search index's internal tables, deleted rows still sitting in free space, and
  `%LOCALAPPDATA%\ZORO\logs\zoro.log`.
- Both databases were last changed on 2026-12-04, so anything typed into ZORO after that with another data
  folder is not in them.

## Not covered: other data folders

Listed by file name only; none was opened in this audit.

- `E:\zoro\ZORO-voice-validation-data\data\zoro.db` (2026-12-12) has a **206 KB `-wal` file**, so it holds data.
  If you typed or spoke to that build, it is worth auditing. The wrapper refuses it as it stands, because it
  ignores a `-wal`; scanning it needs a different, separately approved method.
- `E:\zoro\ZORO-phase4-validation-data\`: test databases with synthetic data. The Phase 4.1V one is known to hold
  the fake test passwords.

**Update, same day:** the voice-validation database was later audited with separate authorisation, using the
method in `PHASE_4_1S_2_WAL_AUDIT_METHOD.md`: 0 potential matches.

## Recommended manual remediation

1. No action is indicated by this scan for the two databases.
2. If you remember typing a real password or key into ZORO, change it anyway.
3. Look through saved memories in Settings and old chats in History; delete anything that holds a credential.

Nothing was deleted, cleaned, redacted, staged, committed or pushed. No application code changed. Phase 4.2 was
not started.
