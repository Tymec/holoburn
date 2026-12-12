# Assistants: keys, MCP endpoint and Activity log (M4.3)

Lets AI assistants (Claude Code and other MCP clients) and scripts drive HoloDisc Studio, and records what they did. Code: `app/assistants.py` (key store, activity log, redaction), `app/assistants_api.py` (REST routes, auth middleware, `/mcp` route), `app/mcp_server.py` (MCP protocol and tools). `server.py` wires them in with `install_assistants(app, module)` at the end of the file.

## 1. Threat model and what keys do (read first)

The app has **no login**. Anyone who can reach the UI can do everything, including burning discs and reading `/api/settings` (which returns the third-party API tokens). It is deployed behind Nginx Proxy Manager, so it may be reachable from outside the LAN. M4.3 does not change that, and it deliberately does not add a login system.

What keys do:

- **`/mcp` requires a key.** It is the only route that requires one. An assistant can only use the MCP tools listed below, and every call is attributed and logged.
- **On `/api/*`, a key is optional and only identifies the caller.** Requests without an `Authorization` header (the web UI) behave exactly as before. A request *with* a Bearer header must carry a valid, unrevoked Script key. Otherwise it gets a 401/403 rather than falling back to anonymous access, so a script with a broken key fails loudly. Keyed calls are logged. They also get two restrictions: real burns need the key's `may_burn`, and key management, activity, settings and backup are refused.
- So a key **does not stop** a script or assistant that drops the header and calls `/api` anonymously. Keys give attribution, a burn permission and a narrow tool surface for cooperative clients. They are not a security boundary while the UI itself is open.
- **Key management is as exposed as the rest of the UI.** That covers `/api/assistants*` (create, revoke, `may_burn`) and `/api/activity`. Anyone who can open the UI can mint a key with `may_burn: true`. Keyed requests cannot reach these routes, so an assistant cannot escalate its own key through its own channel. **Residual risk:** protect the whole site at the proxy (NPM access list / basic auth / VPN) if it is reachable from outside the LAN. Note that NPM basic auth would also cover `/mcp`, and MCP clients can only send one `Authorization` header. Exempt `/mcp` from the proxy auth (it has its own), or use an IP allow-list instead.

## 2. Data model: `/data/assistants.json`

Written atomically (tmp + rename), mode `0600`, guarded by a lock. Single uvicorn worker assumed.

```json
{ "version": 1, "keys": [ {
  "id": "key_3f9a1c2b7d10",
  "name": "Claude Code",            // required, 1-60 chars
  "where": "Claude Code on PC",     // "where it's used" note, 0-120 chars
  "type": "mcp",                    // "mcp" (Assistant) | "rest" (Script)
  "hash": "<sha256 hex of the full key>",
  "prefix": "hd_jNV5",              // "hd_" + first 4 random chars; display only
  "created_at": 1797114430,         // epoch seconds
  "last_used_at": 1797118030,       // null until first use
  "may_burn": false,
  "revoked": false,
  "revoked_at": null
} ] }
```

- At most 50 active keys. Revoking sets `revoked`, `revoked_at` and clears `may_burn`. A revoked key never authenticates again and cannot be edited. It can then be deleted (DELETE on an active key is a 409).
- `last_used_at` is updated in memory on every authenticated request. It is persisted on first use and then at most once per 60 s, so it can lag by up to a minute after a restart.
- If the file is unreadable, no key authenticates (fail closed) and key writes return 500 rather than overwrite it.

## 3. Key format, generation and verification

- Format: `hd_` + `secrets.token_urlsafe(32)` (43 chars, 256 bits): `^hd_[A-Za-z0-9_-]{43}$`.
- The secret is returned **once** in the create response and never stored or logged. Only `sha256(secret)` is kept. An unsalted fast hash is fine for 256-bit random tokens (no dictionary to attack). A slow KDF would only add latency to every MCP call.
- Verify: reject anything that does not match the format. Then compute sha256 and compare it with `hmac.compare_digest` against **every** stored hash, without breaking early.
- Key-type binding: `mcp` keys work only at `/mcp`, `rest` keys only on `/api/*` (a mismatch gets a 403 explaining where to use it).
- Activity args are scrubbed of anything that looks like a key (§6).

## 4. Auth rules

| Request | No `Authorization` | Valid key (right type) | Bad, revoked or wrong-type key |
|---|---|---|---|
| `POST /mcp` | 401 + `WWW-Authenticate: Bearer realm="holodisc"` | served, logged per tool call | 401 (bad/revoked) / 403 (rest key) |
| `/api/*` | unchanged (web UI) | served as before, logged, `may_burn` enforced on `/api/burn` | 401 / 403 |
| `/api/assistants*`, `/api/activity`, `/api/settings*`, `/api/backup*` | UI only | **403** | 401 / 403 |
| `/`, `/static/*`, other non-API paths | unchanged | header ignored | header ignored |

- `Authorization` must be `Bearer <key>`. Other schemes count as a bad key.
- `POST /api/burn` with a key: `dummy=false` requires `may_burn` (403 otherwise). The check lives in the endpoint (it reads `current_actor`), so it covers both MCP and REST. `force_override` is not reachable from MCP.
- `/mcp` also checks `Origin`: if the header is present and its host differs from `Host`/`X-Forwarded-Host`, the request gets a 403 (DNS-rebinding guard; CLI clients send no Origin).

## 5. REST endpoints

All JSON. Errors are `{"detail": "..."}` with 4xx.

### Keys (web UI only)

| Method & path | Body | Response |
|---|---|---|
| `GET /api/assistants` | | `{"keys": [Key], "mcp_url": "https://host/mcp"}` |
| `POST /api/assistants` → 201 | `{"name", "where"?, "type": "mcp"\|"rest", "may_burn"?: bool}` | `{"key": Key, "secret": "hd_…", "mcp_url", "setup_command"}` |
| `PATCH /api/assistants/{id}` | any of `{"name", "where", "may_burn"}` | `{"key": Key}` (409 if revoked, 400 on other fields) |
| `POST /api/assistants/{id}/revoke` | | `{"key": Key}` (idempotent) |
| `DELETE /api/assistants/{id}` | | `{"ok": true}` (409 unless revoked) |

`Key` (public shape; never contains the hash or the secret):

```json
{"id": "key_…", "name": "…", "where": "…", "type": "mcp", "prefix": "hd_jNV5", "display": "hd_jNV5…",
 "created_at": 1797114430, "last_used_at": null, "may_burn": false, "revoked": false, "revoked_at": null}
```

`mcp_url` is built from `HOLODISC_PUBLIC_URL` if set, else `X-Forwarded-Proto`/`X-Forwarded-Host`/`Host` (the same rule as the Sketchfab userscript).

### Activity

`GET /api/activity?key=&tool=&source=&destructive=&limit=&before=`

- `key`: key id. `tool`: exact tool string (e.g. `burn_iso`, `GET /api/jobs`, `job:generate-hologram`). `source`: `mcp` | `rest` | `ui`. `destructive`: `true`/`false`. `limit`: 1-500, default 50. `before`: return entries with `ts` strictly less than this (paging cursor).
- Response: `{"items": [Entry], "next_before": <ts or null>, "keys": [{"id","name","display","revoked"}], "tools": ["burn_iso", …]}`. `items` is newest first. `next_before` is null when there are no more entries. `keys` and `tools` are facets for the filter dropdowns (`tools` lists the MCP tool names; REST and UI entries use the strings shown above).

## 6. Activity log: `/data/activity.jsonl`

One JSON object per line:

```json
{"ts": 1797114430.224474, "source": "mcp", "key_id": "key_…", "key_name": "Claude Code",
 "tool": "burn_iso", "args": {"iso_id": "20261212-…", "dry_run": false, "confirm": true},
 "result": "ok", "job_id": "d65cf7e87d", "destructive": true, "duration_ms": 41,
 "error": "…only when result is error, max 300 chars"}
```

- `ts`: epoch seconds, strictly increasing within the process (the `before` cursor relies on this).
- What gets logged:
  - every MCP `tools/call` (`source: "mcp"`, `tool` = tool name);
  - every keyed `/api` request (`source: "rest"`, `tool` = `"METHOD /path"`, `args` = query parameters only, never bodies or uploads);
  - from the web UI (`source: "ui"`, `key_id: null`): every job start (`tool: "job:<kind>"`, `args.title`), every `DELETE /api/...` (destructive), and key create/update/revoke/delete (`assistants.*`).
  - Not logged: `initialize`, `tools/list`, failed authentication (so the log cannot be flooded anonymously).
  - Polling is collapsed: an identical read-only MCP call (same tool, same args and, for `job_status`, the same job status) from the same key within 10 minutes of the last logged one is not logged again. Status changes and any non-read-only call are always logged.
- `job_id`: the job a call started (from the result or the job-start hook).
- `destructive: true`:
  - real burns (MCP `burn_iso` that passed the gates, any non-dummy `burn` job, keyed REST burn);
  - all DELETE requests.
  - Simulated (laser-off) burns are not destructive.
- **Rotation:** size-based. Before appending a line that would push `activity.jsonl` past 1 MiB, the files shift: `activity.jsonl` becomes `.1`, `.1` becomes `.2` …, and `.4` is deleted. That keeps 5 files (≈5 MiB, tens of thousands of entries). The constructor parameters are `max_bytes` and `keep`.
- A failed log write never fails the user's action.
- **Args summary / redaction** (`summarize_args`):
  - any field whose name matches `key|token|secret|passw|auth|cookie|credential|session` becomes `"[redacted]"`;
  - strings that look like an `hd_` key are redacted;
  - URLs lose userinfo, query and fragment (signed download links);
  - strings are cut to 120 chars, lists to 5 items plus `"…+N"`, and nesting to 2 levels;
  - if the whole summary is over 1000 chars it is replaced by `{"_truncated": "…"}`.

## 7. MCP endpoint

- Transport: streamable HTTP at `POST /mcp`, **stateless** (no `Mcp-Session-Id`). Responses are plain `application/json` (no SSE). Notifications and client responses get `202`. `GET` and `DELETE /mcp` return `405`. JSON-RPC batches (arrays) are accepted for 2025-03-26 clients.
- Protocol versions: `2025-11-25` (latest), `2025-06-18`, `2025-03-26`. `initialize` echoes the client's version if supported, else answers `2025-11-25`. An `MCP-Protocol-Version` header with an unsupported value gets a 400.
- Methods: `initialize`, `ping`, `tools/list`, `tools/call`, and `notifications/*` (ignored). Anything else returns -32601. An unknown tool returns JSON-RPC error -32602.
- Tool failures (validation, refused, endpoint 4xx) are results with `isError: true` and the message as text. The tool did run and was logged.
- Success: `content: [{type: "text", text: <JSON>}]` plus `structuredContent` (same object).
- Why our own implementation instead of the `mcp` SDK: it needs no new dependencies. The SDK pulls in about 10 packages, including its own starlette/httpx/sse stack, which risks version conflicts with our pinned FastAPI/Starlette 1.x. It also needs no lifespan task group (the SDK's session manager has to run inside the app lifespan) and no session state, and auth stays in our code. The protocol surface we need is five methods. It was verified against the official `mcp` 2.3 Python client (initialize, tools/list, tools/call).
- Arguments are validated against each tool's `inputSchema`: required fields, types, enums, min/max, maxLength, maxItems. Unknown arguments are rejected.
- Queue guard: generate tools refuse to start when 3 generate jobs are already queued or running.

### Tools

All tools take an object. Bold arguments are required. Defaults follow the web UI and Settings.

| Tool | Arguments | Returns |
|---|---|---|
| `list_library` | `kind` (model, image, stereo, frames, video, tilt_set, sample, depth, hologram3d, tilt), `q`, `tag`, `limit` ≤200 (50) | `{total, items: [{id, name, kind, tags, builtin, has_depth, created_at, source, …}]}` |
| `get_asset` | **`id`** | `{item: <full library meta>}` |
| `import_asset_url` | **`url`**, `name`, `tags[]`, `notes`, `author`, `source_url` | `{ok, item}` |
| `estimate_depth` | **`id`**, `engine` (auto, local, hf_api), `contrast`, `near_clip`, `far_clip`, `smooth`, `invert` | `{ok, engine, cached, item}` |
| `list_presets` | | same as `GET /api/presets` |
| `generate_hologram` | **`library_item_id`**, `name`, `preset`, `views`, `turn`, `yaw`, `pitch`, `zoom`, `strength`, `focus`, `distance`, `width`, `large`, `move_x`, `move_y`, `copies`, `render_textured`, `grating_pair`, `mixtape_enabled` | Job |
| `generate_tilt` | **`library_item_ids`** (1-4 images in order, or one tilt_set), `name`, `preset`, `threshold`, `width`, `move_x`, `move_y`, `rotate`, `mixtape_enabled` | Job |
| `generate_art2d` | **`library_item_id`**, `name`, `preset`, `mixtape_enabled` | Job |
| `generate_zoetrope` | **`library_item_id`**, `name`, `preset`, `frames`, `invert`, `threshold`, `engine` (tilt, art2d), `mixtape_enabled` | Job |
| `job_status` | **`job_id`**, `log_lines` ≤200 (20) | Job + `logs[]` |
| `list_isos` | `limit` ≤200 (30) | `{total, items: [{id, name, kind, media_type, iso_name, size_bytes, mtime, library_item_id, …}]}` (only items that have an ISO) |
| `drive_info` | | same as `GET /api/drive/info` |
| `burn_iso` | **`iso_id`**, `dry_run` (true), `confirm` (false), `simulate` (false), `speed`, `engine` (growisofs, xorriso), `eject_after` | dry run: `{dry_run, would_burn, key_may_burn, drive, ready, problems[], next_step}`; otherwise Job |
| `log_batch_outcome` | **`outcome`** (good, void, calibration, bad), `label`, `entry_id`, `library_item_id` | `{ok, entry_id, batch: {id, name, total, burned_good, void_discs}}` |

Job = `{job_id, kind, title, status, returncode, created_at, started_at, finished_at, iso_id?, media_type?, dummy?}`. `iso_id` (the output folder) is what `burn_iso` takes once `status == "done"`.

How tools call the app:

- Generate, library, preset, drive, depth and batch tools call the existing FastAPI endpoint functions directly. They go through `call_endpoint`, which fills each omitted `Form(...)` default from the signature, so validation and generator logic stay in one place.
- Inputs come from the library only: no uploads over MCP. Built-in samples are library items.
- `import_asset_url` refuses hosts that resolve to non-global addresses (loopback, RFC 1918, link-local, etc.).
- `import_asset_url` runs the blocking download in a worker thread.

### Burn safety

1. `dry_run` defaults to **true**. A dry run touches nothing. It resolves the ISO and reads the drive snapshot and guardrail. It reports `problems`: no drive, busy, empty, guardrail block, format mismatch, key lacks `may_burn`.
2. Any drive job needs `dry_run: false` **and** `confirm: true` (exactly the boolean).
3. A real burn (not `simulate`) also needs the key's `may_burn` (owner-only toggle in the UI). The `/api/burn` endpoint enforces this again for any keyed request.
4. The media guardrails always apply (`force_override` is never passed).
5. Real burns are logged with `destructive: true`. Refused attempts are logged with `result: "error"`.

The server `instructions` tell the assistant to show the dry run to the user and get explicit approval before a real burn.

## 8. UI contract (Settings → Assistants, Activity)

For the UI worker. Follow `ui-style.md` (§5 for burn-related confirmations).

**Settings → Assistants section**

- Load with `GET /api/assistants`.
- List the keys that are not revoked first. Each row shows:
  - `name` (bold) and `where` (muted);
  - the line "Used 40 min ago · made 24 Nov", from `last_used_at` ("Never used" when null) and `created_at`, both epoch seconds;
  - the masked `display` (`hd_jNV5…`) in monospace;
  - a type chip: "Assistant (MCP)" / "Script (REST)";
  - a **May burn** toggle: `PATCH {may_burn}`. Switching it on needs a confirmation that says the assistant will be able to burn discs without asking you.
  - A **Revoke** button: `POST …/revoke`, behind a confirm. Revoked keys are greyed out, show "Revoked", and offer **Delete** (`DELETE`).
- Link: "See what assistants did in Activity", which opens the Activity view filtered to nothing.
- **"+ New key"** modal:
  - Name * (≤60);
  - "Where it's used, like 'Claude Code on PC'" (≤120);
  - type segmented control: Assistant (MCP) / Script (REST);
  - optional "May burn discs" checkbox, off by default.
  - Submit with `POST /api/assistants` and show `detail` on 4xx.
- **Shown once** after create, in the same modal, replacing the form:
  - `secret` in a read-only monospace field with a Copy button;
  - the warning "Copy it now. You won't be able to see it again.";
  - `setup_command` with its own Copy button. For MCP keys that is `claude mcp add --transport http holodisc <mcp_url> --header "Authorization: Bearer <secret>"`. For Script keys it is a `curl -H "Authorization: Bearer <secret>" <origin>/api/library` example.
  - Closing the modal discards the secret from memory and refreshes the list. Never put the secret in localStorage, the URL or console logs.

**Activity view**

- `GET /api/activity` (limit 50). Filters:
  - key: a dropdown built from the `keys` facet, plus "Web UI", which maps to `source=ui`;
  - tool: a dropdown from the `tools` facet, or free text;
  - a "Destructive only" checkbox, which maps to `destructive=true`.
- "Load more" passes `before=<next_before>`. Hide it when `next_before` is null.
- Each row shows:
  - relative time (exact time in a tooltip);
  - key name with the masked prefix, or "Web UI";
  - tool;
  - compact `args` (JSON, one line, ellipsized);
  - result: an ok/error badge, with `error` as a tooltip;
  - a link to the job when `job_id` is set (the job may no longer exist after a restart).
- `destructive: true` rows are highlighted (danger tint and icon).

**Help tab (later):** `curl`, Python and `claude mcp add` examples can reuse the `setup_command` format.

## 9. Known gaps

- `compose_disc` and `generate_iso` from the original backlog wording are covered by the four `generate_*` tools. There is no multi-layer composer yet (M2.x).
- No `cancel_job`, `delete_*` or Mixtape staging tools (deliberately read-mostly). No uploads over MCP: assets enter through `import_asset_url` or the UI.
- Jobs live in memory (last 50). `job_status` for a job from before a restart returns "not found".
- `import_asset_url` resolves the host before the download, but urllib then resolves it again and follows redirects. A DNS-rebinding or redirect-to-LAN trick could still reach an internal URL. The fetched bytes must also parse as an asset to be stored.
