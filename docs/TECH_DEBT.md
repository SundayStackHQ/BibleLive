# Tech Debt
Serious, confirmed, deferred issues only. See `AGENTS.md` for logging rules.
A fixed entry is removed in the change that fixes it; git history and
`CHANGELOG.md` keep the record.

Entry format:

### Short title
- **Where:** `path` (`function`)
- **Problem:** What is wrong
- **Impact:** What breaks, and when
- **Evidence:** How it was confirmed
- **Logged:** YYYY-MM-DD

## Open

### A peer that stops reading holds its TCP connection open and blocks graceful shutdown
- **Where:** `backend/core/server/connections.py` (`_close_socket`) and uvicorn's
  connection handling; the server is run from `backend/core/server/app.py`.
- **Problem:** Ending the endpoint of a pruned, unclosable socket (the PR #82
  fix, which cancels its endpoint task) does not end its TCP connection: uvicorn's `transport.close()` waits to
  flush buffered data the peer never reads, so uvicorn still counts the connection.
- **Impact:** On a graceful stop uvicorn waits at "Waiting for connections to
  close" until that peer goes away, so the server needs a second Ctrl+C or a kill.
- **Evidence:** Real-uvicorn harness in the review of the pruned-socket fix
  (2026-11-16): a display with a 4 KB receive buffer that never reads, sent 40 ×
  200 KB broadcasts; after the endpoint ended, shutdown hung for more than 20 s on
  both the old and the fixed code until the client disconnected.
- **Logged:** 2026-11-16

### Language control server port-conflict detection is best-effort on Windows
- **Where:** `backend/audio/control.py`
  (`LanguageControlServer._port_has_live_listener`) against `backend/tests/test_control_server.py`
  (the port-conflict tests).
- **Problem:** `_ControlHTTPServer` inherits `allow_reuse_address = 1` from
  `http.server`, which on Windows sets `SO_REUSEADDR` and lets a second socket bind the
  same address and port, so a conflicting listener never makes `bind()` fail there.
  `start()` therefore probes for a live listener first, but the probe is best-effort:
  a failed connection does not prove the port is free (timeout, filtering, saturated
  backlog), wildcard bind hosts such as `0.0.0.0` cannot be reliably probed as written,
  and the probe-bind race remains.
- **Impact:** A conflicting listener is detected in the normal loopback case (covered by
  `test_control_port_conflict_raises_on_start` and
  `test_control_port_held_by_foreign_socket_raises_on_start`, which pass), but an exotic
  conflict that defeats both the probe and `bind()` would still start a second server
  with undefined traffic ownership.
- **Evidence:** Pre-fix reproduction on Windows 2026-10-11: a second `start()` logged
  `listening` on the occupied port and the test failed with `DID NOT RAISE OSError`;
  a raw `ThreadingHTTPServer` double-bind confirmed `SO_REUSEADDR` as the cause.
  Post-fix full suite: `337 passed`.
- **Logged:** 2026-10-10

### "nuo penktos eilutės iki devintos eilutės" is not read as a range
- **Where:** `backend/core/verse_parser.py` (`ReferenceParser`, Lithuanian ranges)
- **Problem:** With "eilutės" said after both numbers, the range is split into its two ends.
- **Impact:** "Jono šeštas skyrius nuo penktos eilutės iki devintos eilutės" gives John 6:5
  (high) and John 6:9 (low), so the screen shows one verse instead of 6:5-9. An early pass
  can read 6:5-9 before the last word, and the final then replaces it with 6:5.
- **Evidence:** Reproduced with `StreamingParser.feed` (2027-01-02); without either
  "eilutės" the same sentence gives John 6:5-9.
- **Logged:** 2027-01-02
