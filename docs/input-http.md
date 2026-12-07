# GET/XML playback callbacks

The daemon always serves this API; the `input.exe` / `hm-input` transport has been removed. The driver and web service must run under the same Windows account, with the same local `HM_INPUT_HTTP_DIR` (default `%LOCALAPPDATA%\HeroMiner\input-http`). Use a private **local** directory, not the shared game drive. Keep the recorder on the same host. Use `http://127.0.0.1/api/v1/input` directly (port 80 by default); do not proxy this namespace. The session claim trusts local processes running on that machine. The app checks the peer address and Host and suppresses callback URLs in its Werkzeug access log.

## First step of each top-level recording

1. Clear `run_token`. GET `/api/v1/input/session` with **no parameters**. Read `/session/token/text()` into `run_token` and `/session/directory/text()` into `run_dir`. If no token is returned, stop. The claim is single-use; a second claim returns HTTP 409. Embedded helpers inherit the captured variables.
2. Perform callbacks using this playback's token and a URL-safe call ID. Use a different ID for each logical call, including different iterations of a loop. When retrying a completed non-terminal call, reuse the same ID, parameters, and immutable slot file. A different parameter list with the same ID is rejected.
3. As the **last action** in the top-level recording, GET `/api/v1/input/action?run={#get run_token}&call=end&value=0` (or `1`). The response for `0` is `<callback><ok>1</ok><operation>action</operation><value>0</value></callback>`. `/callback/ok/text()` indicates delivery; `/callback/value/text()` holds the game outcome. The server acknowledges after writing the Redis key and publishing the existing `macro_result` event. Never send both the GET and the old executable callback for the same operation.

One active playback owns the player, regardless of PID or script filename. Another start returns `False` and logs `busy`; it does not enqueue. The next launch gets a different token. On timeout or interrupted playback the driver revokes the claim, terminates and waits for the `-play` process **and** any resident executable at the configured recorder path before releasing the player. If stop confirmation fails, or the driver crashes, the on-disk reservation deliberately blocks new playbacks. For manual recovery, stop the daemon/workers and confirm Macro Recorder has exited. Only then remove the private `input-http` state directory and restart.

## Operation parameters

Every operation below is a GET with `run` and `call`; `call` is 1–48 ASCII letters, digits, hyphens or underscores. No JSON or special request headers are required. Inline values must already consist entirely of `A–Z a–z 0–9 . _ ~ -` (up to 256 characters, including the empty string). The recorder inserts variables verbatim: **do not put arbitrary strings in URLs**, even if they usually look safe. A `#` fragment is lost before the server sees it. Use slots for such values.

| Path under `/api/v1/input` | Additional parameters |
|---|---|
| `action` | `value` or `slot`; numeric text becomes an integer. This final call retires the token. |
| `out` | `name=is_on_main_screen`, and `value` or `slot` (kept as text). |
| `incr` | `name`, optional `amount` (unsigned decimal, default 1), optional `set`. |
| `complete` | `name`, optional `set`. |
| `append` | `name`, optional `set`, and `value` or `slot`. Supply the whole text to append, including any desired spaces. The Redis event has one appended argument. |
| `day`, `stats` | Optional `set` and 1–16 consecutive pairs: `k1=tower-level&v1=01` etc. Replace `v1` with `s1=1` to supply its value from slot 1. Duplicate keys and missing partners are rejected. |
| `file` | Same indexed pairs with approved cache filenames as keys. Writes regular text even for `captured_image.png`, as in the legacy implementation. |

`set` defaults to `status`; allowed hashes are `status`, `hero`, `player`, and `menu` (dated for `day`, `incr`, and `complete`). Field names use 1–80 ASCII letters, digits, hyphens or underscores. Numeric conversion accepts up to 18 decimal digits. File destinations are `adventure_lvl_position.txt`, `event-great-storm-position.txt`, `soulstone-hero-ban.txt`, `captured_image.png`, `onefile.txt`, and `twofile.txt`. `daily`, `menu` and `file_b64` are not API operations; see the [inventory rationale](input-callbacks.md). Validate the deployed pack before extending these lists.

### Text slots

For call `hero2`, slot `1`, write the variable to `{#get run_dir}\slot-hero2-1.txt`, finish/close the write, then GET:

```text
/api/v1/input/append?run={#get run_token}&call=hero2&set=hero&name=skins&slot=1
```

The query contains no text and no filesystem path. Slot numbers are 1–16. Use a **fresh** file for each call/slot. The server reads at most 64 KiB per slot, as UTF-8 (with or without BOM) or UTF-16 with BOM, preserving spaces, backslashes and line endings. It does not apply the CLI's `unicode_escape` decoder. Destination writes for `file` still use the legacy cache text writer, including its platform encoding and empty-value behavior. Slot files are private and discarded at release. If the recorder writes another encoding, select a supported encoding or keep the affected calls on the legacy transport until that encoding is verified.

### Errors and retries

Responses are uncached XML. Example: `<callback><ok>0</ok><error>expired_run</error></callback>`. Bad parameters/slots return 400, nonlocal requests 403, unknown/disabled operations 404, `HEAD` 405 without dispatch or body, expired tokens/conflicts 409, oversized slots 413 and oversized queries 414 (4 KiB limit). Treat an unreadable/error response as a failed or uncertain delivery. A request that reached Redis or the cache may have partially applied its effects. On `delivery_uncertain`, **do not** resend under a new ID. The per-playback call ledger prevents re-execution of a reserved ID. A completed terminal call rejects subsequent requests instead of replaying its acknowledgement.

## Migrating the deployed recording pack

Recordings are not part of the application release; each machine keeps its pack under `HM_DATA_DIR/<HM_RESOLUTION>` and applies its own overrides. Convert that pack in place after stopping playback:

1. Fingerprint the effective pack and compare it with the pre-migration baseline: `python scripts/inventory-input.py "<deployed-actions-dir>" --write <new-dir>`, then diff the new directory against `docs/macro-inventory/v1`. Resolve the `daily` call shapes and every `cli.path` / `cli.exe result …` site before editing.
2. Convert the shared helpers (`return.mrf`, `output.mrf`, `set_complete.mrf`, `config.mrf`) and any direct executable calls. Each top-level playback claims `/session` once, passes the token and slot directory to nested recordings, and sends exactly one terminal `/action` as its last callback. Replace forwarded command strings with named operations and use slots for arbitrary text.
3. Run a representative task cycle on the machine. Acceptance requires that `action=0` unblocks the driver with integer `0`, text and file outputs match, a late or duplicate callback cannot complete another playback, and no recording launches `input.exe` or `hm-input`. The HTTP API is always on, so no flag needs to be set.

Roll back the daemon and the recording pack together. Never retry an uncertain HTTP call through the removed executable.

## Verification

`python -m unittest -v tests.test_input_http` runs Flask contract tests. For the real Redis and `MacroRecorderDriver.play_action()` round trip, start a fresh **disposable standalone Redis instance** (Pub/Sub channels are shared across logical databases). In a fresh shell set `HM_REDIS` and `HM_CALLBACK_TEST_REDIS` to its URL, and `HM_DISABLE_REDIS_LOGGING=1`; run the same command. The test replaces the recorder launch, uses a temporary local session directory and a nonexistent player executable path, and requires an initially empty database. Destroy the instance afterwards.

**Windows recorder pilot (manual gate before changing shared `.mrf` files):** use a disposable recording and isolated daemon/Redis. Claim both XPath variables, write a slot containing `A&B + 50% #1`, Unicode, a literal `\n` and a real newline. Submit `append`, inspect the stored value, and report `action=0` as the final step. Confirm the client's handling of a non-2xx XML error. Repeat with the same idle player and same recording; verify different tokens. Force a timeout after claiming: verify the configured player has exited, a late GET gets `expired_run`, and the next run receives only its own completion. Do not cut over `return.mrf` or `output.mrf` until this pilot passes on the deployed recorder version.
