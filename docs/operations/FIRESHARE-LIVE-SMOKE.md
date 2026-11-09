# Fireshare live smoke runner

This is a narrowly scoped operational tool for one synthetic video. It is not part of normal Clipper processing.

## Safety and invocation

From `cli/`, dry-run and help are offline and never log in:

```sh
uv run python tools/fireshare_live_smoke.py --help
uv run python tools/fireshare_live_smoke.py
```

Only the explicitly approved HTTPS host is accepted by the runner. A relative `--config` path is resolved from the repository root, not the current directory; for example, from `cli/`, `.private/legacy/originale/config.yaml` refers to the existing private config. Credentials are loaded in memory and never copied. For the approved one-off execution, opt in explicitly:

```sh
uv run python tools/fireshare_live_smoke.py --config .private/legacy/originale/config.yaml --execute
```

The runner overrides the config URL in memory. It requires a normal TLS-validating `requests` session, a successful internal login, and the Fireshare v1.9.0 `/api/loggedin` schema: `authenticated: true`, boolean `admin`, and a string-list `permissions`. For a non-admin, the list must contain `upload` and either `delete_own` or `delete_any`; upstream admins bypass these route permission checks. The runner fails closed on unknown/malformed fields. This shape is verified against the tagged upstream `app/server/fireshare/auth.py` and `permissions.py`, and was observed in one read-only authenticated probe (HTTP 200 for login and `/api/loggedin`, authenticated/admin true; only whitelisted permission names were emitted). An unambiguous 404 for the generated `xxh3_128` ID is still required before upload. Unknown permission schema, 401/403/5xx, collision, or network error fails closed. It creates only a short synthetic clip and an atomic, fsynced private journal under `.private/clipper-live-smoke-<nonce>/`. Journal records contain no credentials or session tokens.

The upload is invoked once through `FireshareClient`; the runner durably records `upload_attempt_started` before invocation. Separately, immediately before calling the underlying HTTP transport for the exact `/api/uploadChunked` route, it fsyncs `upload_post_started`. Cleanup and recovery require this POST-may-have-started marker as well as the verified pre-upload absence; an intent-only journal cannot authorize DELETE. If local code fails or returns an unsuccessful outcome before any chunk POST, the runner reports `LOCAL_UPLOAD_NOT_STARTED`, performs no remote DELETE, and removes only its own staging. A recovery never uploads. Game linking is deliberately omitted. It verifies indexed media and title/date read-back, then reruns the same identity/journal and requires no extra chunk POST and monotonic finalization.

## Cleanup and recovery

Cleanup is attempted in `finally` only when a chunk POST was durably marked as possibly started, and only for the generated ID after pre-upload absence was verified. It uses bounded GET reconciliation, then the documented delete-by-ID route and bounded GET absence checks. A 404 before indexing is ambiguous; absence after deletion is only bounded evidence, not a guarantee that a delayed scanner cannot later surface the asset. Any ambiguous provenance, failed DELETE, or uncertain GET leaves the private journal and synthetic staging for operator reconciliation; it is never retried as an upload.

After an interrupted/uncertain run, use the `recovery.json` inside the exact private attempt directory:

```sh
uv run python tools/fireshare_live_smoke.py --config .private/legacy/originale/config.yaml --recover ../.private/clipper-live-smoke-<nonce>/recovery.json
```

Recovery validates the journal (including durable `upload_post_started` proof), local nonce marker, file size and recomputed hash, then performs only GET/DELETE. It removes only that attempt directory after bounded cleanup verification. SIGINT attempts best-effort cleanup; `kill -9`, machine failure, network partition, delayed indexing beyond the bounded window, and any later server-side processing cannot be guaranteed. Inspect retained recovery state before deciding on manual cleanup; never delete by guessed ID.

## Evidence status

The runner and focused offline fake-session tests were validated before live use. Failures print only stable stage/error categories, not exception text, IDs or credentials. `PASS` requires accepted and indexed status, metadata read-back, finalized rerun without another chunk POST, and bounded delete/absence verification; `PARTIAL` or `POSSIBLE_RESIDUAL` is not success. On 2026-11-09 the owner reported one controlled smoke with `PASS`: HTTP 201 accepted, indexed, title/date read-back verified, rerun without another upload POST, bounded absence verified, and local staging removed. Game linking was skipped. This is reported live evidence, distinct from offline tests; bounded GET absence is not an indefinite guarantee against delayed server processing. No further live run is part of this closure. See `docs/STATUS.md` for the project state.

Fireshare v1.9.0 strips timezone metadata while preserving the submitted datetime components. Client read-back therefore compares those components in the server's naive ISO representation; this remains an exact date/time comparison (a different date or time fails), not a timezone-insensitive day-level match.
