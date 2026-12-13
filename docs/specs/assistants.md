# Assistants: keys, MCP endpoint and Activity log (M4.3)

Lets AI assistants (Claude Code and other MCP clients) and scripts drive HoloDisc Studio, and records what they did. Code: `app/assistants.py` (key store, activity log, redaction), `app/assistants_api.py` (REST routes, auth middleware, `/mcp` route), `app/mcp_server.py` (MCP protocol and tools). `server.py` wires them in with `install_assistants(app, module)` at the end of the file.

## 1. Threat model and what keys do (read first)

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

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

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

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

> **M4.5 extends this list to 32 tools.** See §10.2.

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

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

1. `dry_run` defaults to **true**. A dry run touches nothing. It resolves the ISO and reads the drive snapshot and guardrail. It reports `problems`: no drive, busy, empty, guardrail block, format mismatch, key lacks `may_burn`.
2. Any drive job needs `dry_run: false` **and** `confirm: true` (exactly the boolean).
3. A real burn (not `simulate`) also needs the key's `may_burn` (owner-only toggle in the UI). The `/api/burn` endpoint enforces this again for any keyed request.
4. The media guardrails always apply (`force_override` is never passed).
5. Real burns are logged with `destructive: true`. Refused attempts are logged with `result: "error"`.

The server `instructions` tell the assistant to show the dry run to the user and get explicit approval before a real burn.

## 8. UI contract (Settings → Assistants, Activity)

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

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

> M4.5 (§10) closes most of these: it adds `cancel_job`, `delete`, Mixtape tools and base64 uploads.

- `compose_disc` and `generate_iso` from the original backlog wording are covered by the four `generate_*` tools. There is no multi-layer composer yet (M2.x).
- No `cancel_job`, `delete_*` or Mixtape staging tools (deliberately read-mostly). No uploads over MCP: assets enter through `import_asset_url` or the UI.
- Jobs live in memory (last 50). `job_status` for a job from before a restart returns "not found".
- ~~`import_asset_url` resolves the host before the download, but urllib then resolves it again.~~ Fixed in M4.5: every server-side fetch of a user- or agent-supplied URL (MCP uploads and `POST /api/library/import-url`) connects to the address it validated (§10.2.2).

---

## 10. M4.5: MCP parity, approved burns, agent setup, worker image

The owner approved these goals, and the decisions in this section are final:

1. MCP replaces the UI completely. An agent can view and edit everything the UI can, apart from the exclusions listed in §10.1.
2. Burning is never automatic. A real burn needs a human to click Approve in the Studio.
3. The "+ New key" dialog builds a setup snippet for each kind of agent.
4. The render worker ships as a GHCR image, and the Studio shows copy-paste `docker run` and Compose snippets for it.

Constraints for the whole section:

- The app runs in a 1.5 GiB LXC container.
- It runs a single uvicorn worker.
- M4.5 adds no new background tasks.
- Every new tool calls an existing endpoint function through `call_endpoint`. No generator, library or file logic is duplicated in `mcp_*.py`.

### 10.1 Parity table (every route → tool)

`server.py`, `render_worker.py` and `assistants_api.py` routes as of `a1d2953`, plus the routes M4.5 adds (marked *new*). Tool names in **bold** are new in M4.5, and `tool(x)` means action or target `x` of that tool. Package B keeps this mapping in code as `PARITY` (§10.9 B). A test then fails whenever a route has no mapping.

| Route | MCP | Notes |
|---|---|---|
| `GET /` | excluded | The HTML page. |
| `GET /api/drive/info` | `drive_info` | |
| `POST /api/drive/{eject,close}` | **`drive_tray`** | |
| `GET /api/bluray/carriers` | **`lookup(bluray_carriers)`** | |
| `GET /api/settings` | **`lookup(settings)`** | Safe allow-list only (§10.2.4). Never returns tokens or keys. |
| `POST /api/settings` | **`update_settings`** | Allow-list only. AI, HF and worker fields are not accepted. |
| `POST /api/settings/lr-pair` | **`preset(set_lr_pair)`** | |
| `GET /api/batches` · `GET /api/batch` | **`lookup(batches)`** · **`lookup(batch)`** | |
| `POST /api/batches` · `POST /api/batches/select` | **`batch(create)`** · **`batch(select)`** | |
| `POST /api/batch` | **`batch(update\|count)`**, `log_batch_outcome` | `action=reset` goes through **`delete(batch_reset)`**. |
| `POST /api/batches/entry/{id}` | `log_batch_outcome(entry_id)` | |
| `DELETE /api/batches/entry/{id}` | **`delete(batch_entry)`** | |
| `GET /api/presets` | `list_presets` | |
| `POST /api/presets/upload` · `assign` · `rename` | **`preset(upload\|assign\|rename)`** | |
| `DELETE /api/presets/{id}` | **`delete(preset)`** | |
| `GET /api/backup/download` | excluded | It contains settings with API tokens. |
| `GET /api/samples`, `GET /api/samples/file/{n}` | excluded (covered) | Samples are library items: use `list_library kind=sample` and `view(asset_image)`. |
| `GET /api/calibrate/status` | **`lookup(calibration)`** | |
| `POST /api/calibrate/{random,timing,geo,export}` | **`calibrate(make_random_iso\|timing\|geo\|export_preset)`** | Timing and geo only read the disc. Burning `random.iso` uses `burn_iso iso_id=__calibration_random__` and needs approval. |
| `POST /api/generate/diffraction-test` | **`calibrate(diffraction_test)`** | |
| `POST /api/generate/{hologram,tilt,art2d,zoetrope}` | `generate_*` (extended) | Gets the missing form fields (§10.2.3). |
| `POST /api/preview/zoetrope` | **`view(zoetrope_preview)`** | Returns an image. |
| `GET /api/outputs` | `list_isos` | Adds `all` and `previews[]`. |
| `GET /api/outputs/{id}/file/{f}` | **`view(output_preview)`** | PNG previews only. The ISO and other binaries are excluded: `burn_iso` takes the id. |
| `POST /api/outputs/{id}/rename` | **`output(rename)`** | |
| `DELETE /api/outputs/{id}` | **`delete(output)`** | |
| `POST /api/outputs/{id}/apply-mixtape` · `GET …/mixtape` | **`output(apply_mixtape)`** · **`lookup(output_mixtape)`** | |
| `GET /api/outputs/{id}/project` | **`lookup(output_project)`**, **`project(save_from_output\|regenerate)`** | These are the "Reopen" actions. |
| `GET /api/outputs/{id}/export-project` | **`project(export, output_id)`** | Returns a download URL (§10.2.4). |
| `POST /api/burn` | `burn_iso` | Now creates a pending request (§10.3). |
| `GET /api/jobs`, `GET /api/jobs/{id}` | `job_status` | `job_id` is now optional. Without it, the tool lists jobs. |
| `POST /api/jobs/{id}/cancel` | **`cancel_job`** | Destructive. |
| `GET /api/jobs/{id}/stream` | excluded | SSE. `job_status log_lines` covers it. |
| `GET /api/library` · `GET /api/library/{id}` | `list_library` · `get_asset` | |
| `POST /api/library/import` · `import-url` | **`import_asset`** (replaces `import_asset_url`) | Accepts a URL or base64. |
| `PATCH /api/library/{id}` | **`edit_asset`** | Covers metadata, pose, hidden parts, shader, front yaw/pitch/roll and `crop_box`. |
| `POST /api/library/{id}/auto-level` | **`edit_asset(level_floor)`** | The floor straightener. |
| `POST /api/library/{id}/optimize` | **`edit_asset(optimize_faces)`** | |
| `POST /api/library/{id}/profiles` | **`edit_asset(save_profile)`** | |
| `DELETE /api/library/{id}/profiles/{pid}` | **`delete(asset_profile)`** | |
| `DELETE /api/library/{id}` | **`delete(asset)`** | |
| `GET /api/library/{id}/thumb` · `/asset` · `/file/{p}` | **`view(asset_thumb\|asset_image\|asset_file)`** | Images only. Model and video binaries are excluded. |
| `POST /api/library/{id}/depth` | **`set_depth_map`** | |
| `POST /api/library/{id}/depth/generate` | `estimate_depth` | |
| `DELETE /api/library/{id}/depth` | **`delete(asset_depth)`** | |
| `POST /api/library/create-compound` | **`create_compound_asset`** | Built from existing library items. To use new files, import them first. |
| `POST /api/library/{id}/preview`, `POST /api/preview/mesh`, `POST …/pose_vertices` | excluded | These are WebGL vertex payloads (MBs of JSON) that an LLM cannot use. `view(asset_thumb)` shows the re-rendered model instead. |
| `GET /holodisc-sketchfab.user.js`, `GET /api/library/userscript` | excluded | A browser userscript installer for humans. |
| `GET /api/shaders` | **`lookup(shaders\|shader)`** | |
| `POST /api/shaders` · `/import` | **`shader(save\|import)`** | |
| `DELETE /api/shaders/{id}` | **`delete(shader)`** | |
| `GET /api/projects` · `/{id}` | **`lookup(projects\|project)`** | |
| `POST /api/projects` · `PATCH /{id}` | **`project(save\|update)`** | |
| `DELETE /api/projects/{id}` | **`delete(project)`** | |
| `GET /api/projects/{id}/thumbnail` | **`view(project_thumb)`** | |
| `GET /api/projects/{id}/export` · `POST /api/projects/import` | **`project(export\|import)`** | |
| `GET /api/depth/status`, `GET /api/ai/status` | **`lookup(status)`** | Sanitized: booleans and provider names only. |
| `POST /api/depth/estimate` | excluded (covered) | It is a preview-only variant. `estimate_depth` followed by `view(depth_map)` does the same. |
| `POST /api/ai/test` | excluded | Settings diagnostics that exercise the stored keys. |
| `POST /api/ai/generate-art` · `generate-3d` | **`ai_generate(art\|model3d)`** | Spends the owner's paid credits. Marked open-world. |
| `GET /api/mixtape/staging` | **`lookup(mixtape)`** | |
| `POST /api/mixtape/staging/config` · `upload` · `from-library`, `PATCH …/file/{id}` | **`mixtape(config\|add_file\|add_from_library\|update_file)`** | |
| `DELETE /api/mixtape/staging/file/{id}` · `DELETE /api/mixtape/staging` | **`delete(mixtape_file\|mixtape_staging)`** | |
| `GET`, `POST /api/render-worker/config`, `POST …/test`, *new* `GET …/setup` | excluded | They carry the worker token, and pointing the URL at another host would send user inputs there. `lookup(status)` shows `enabled` and the host only. |
| `/api/assistants*`, `/api/activity` | excluded | Key management and audit must stay human-only. |
| *new* `POST /api/burn-requests`, `GET /api/burn-requests/{id}` | `burn_iso`, **`burn_request_status`** | The REST equivalent for Script keys. |
| *new* `/api/assistants/burn-requests*` (list, approve, deny) | excluded | Approval is human-only, by design. |
| `POST`, `GET`, `DELETE /mcp` | n/a | |

Two things stay UI-only:

- **Hologram simulation.** The WebGL "Physical LED" preview runs in the browser. Agents see the disc-layout PNGs and asset thumbnails instead. A server-side simulator render is listed under optional extras.
- **Mixtape drag-and-drop ordering.** The order is a client affordance. Agents set `folder` and `name`.

### 10.2 Tools

#### 10.2.1 Grouping and annotations

The design gives one tool per UI area, with an `action` (or `target`, `what` or `type`) enum where a resource has several operations. That makes 32 tools: 13 existing ones, one renamed, and 19 new. Tools are split by risk level as well as by resource:

- **Read-only (9):** `list_library`, `get_asset`, `list_presets`, `list_isos`, `job_status`, `drive_info`, `burn_request_status`, `lookup` and `view`. These have `readOnlyHint: true`, so clients can auto-allow them, and the polling collapse in §6 applies to them.
- **Write (20):** `import_asset`, `create_compound_asset`, `edit_asset`, `set_depth_map`, `estimate_depth`, `ai_generate`, `generate_hologram`, `generate_tilt`, `generate_art2d`, `generate_zoetrope`, `project`, `shader`, `preset`, `output`, `mixtape`, `batch`, `log_batch_outcome`, `calibrate`, `update_settings` and `drive_tray`. These have `readOnlyHint: false` and `destructiveHint: false`.
- **Destructive (3):** `burn_iso`, `cancel_job` and `delete`. These have `destructiveHint: true`. Every call to them is logged with `destructive: true`, apart from dry runs and burn *requests*. **Every deletion goes through the one `delete` tool.**

Why this split:

- MCP annotations are per tool. A `shader` tool that also deleted would have to be marked destructive as a whole, and clients would then prompt for every save. Keeping all deletion in one tool makes the hints truthful and lets owners gate one tool.
- Reads gathered into `lookup` keep the read-only set small, and still give the LLM one obvious place to look.
- The four `generate_*` tools stay separate because their schemas share little. A single merged schema would hide which fields apply to which disc type.

Other rules for all tools:

- `openWorldHint: true` applies to `import_asset`, `set_depth_map`, `project`, `ai_generate`, `preset` and `mixtape`. They can fetch URLs or call paid third-party APIs. `Tool.__init__` gains `open_world: bool = False`, which replaces the hard-coded name check.
- **Budget:** the `tools/list` JSON must stay ≤ 48 KB, and a test asserts it. Keep descriptions to one or two sentences. An action-enum tool's description lists which arguments each action needs.
- **Validation:** `validate_args` stays flat. Per-action required arguments are checked in the tool function and raise a `ToolError` such as `"action 'rename' needs: id, name"`. Nested objects (`crop_box`, `params`, `save_profile`, `overrides`) are validated in the tool function, and their JSON size is capped (8 KB).

#### 10.2.2 Shared infrastructure (in `mcp_server.py` / new `mcp_media.py`)

- **`call_endpoint`** must also call plain `def` endpoints. `get_library_thumb`, `get_library_asset_file` and `get_library_subfile` are sync. When `not inspect.iscoroutinefunction(fn)`, run `await asyncio.to_thread(fn, **call)`.
- **Response bytes:** `response_bytes(resp) -> (bytes|Path, mime)`. A `FileResponse` gives `resp.path`. A `Response` gives `resp.body`. This is how `view` reuses the file-serving endpoints and `preview_zoetrope`.
- **`ToolResult(data: dict, images: list[Image])`**, where `Image = (mime, bytes, meta)`. A tool function may return one instead of a dict. `call_tool` then emits:
  - `content`: `[{"type": "text", "text": json(data)}]`, followed by one `{"type": "image", "data": <base64>, "mimeType": "image/png"|"image/jpeg"}` block per image;
  - `structuredContent`: `data`.

  `data.images` lists `{name, mime, width, height, bytes, url}` for clients that drop image blocks. `url` is the Studio path, for a human to open. Image bytes are never logged.
- **`encode_image(src, max_px)`** runs in `asyncio.to_thread`, guarded by a module-level `asyncio.Semaphore(1)` so only one decode happens at a time (RAM). The steps:
  1. Refuse sources over 25 MP (checked from the header, before decoding), with a `ToolError`. JPEGs are decoded with `Image.draft` so the decoder scales down by up to 1/8.
  2. Apply `exif_transpose`.
  3. Map 16-bit (`I;16`/`I`) depth maps linearly to `L`. Convert P/LA/CMYK.
  4. Call `thumbnail((max_px, max_px), LANCZOS)`.
  5. Encode PNG. If the PNG is over 1.5 MB, encode JPEG q85 (alpha flattened on white). If that is still over 1.5 MB, halve the size, at most twice.

  `max_px` ranges 128-1568, default 1024 (1568 is the largest edge Claude uses without rescaling).
- **Uploads:**
  - `upload_from_args(args, cap_bytes, allowed_ext) -> UploadFile`. It accepts exactly one of `url`, or `data_base64` plus `filename`.
  - Base64 is decoded to a `SpooledTemporaryFile(max_size=1 MiB)`. The decoded size cap is `MCP_BASE64_MAX = 8 MiB`. The schema says `maxLength: 11184812`, and bigger files must use `url`.
  - URL downloads use `fetch_public_url(url, cap_bytes)`, run in a thread:
    - http(s) only, and the host is checked on the first URL **and on every redirect** (custom `HTTPRedirectHandler`, ≤ 5 redirects);
    - **pinned connections:** custom `HTTPConnection`/`HTTPSConnection` resolve the host once, refuse it unless every address is public (`_ip_allowed`: `is_global`, also for IPv4 embedded in IPv6), and connect to that address. TLS keeps the host name for SNI and certificate checks, and the `Host` header is unchanged. A second DNS answer (rebinding) is never used. Environment proxies are ignored (`ProxyHandler({})`);
    - connect/receive timeout 30 s; total time 10 min, enforced by a watchdog that shuts the sockets down (a slow-drip server cannot hold a fetch open), and the body is read with `read1`;
    - checks `Content-Length` before downloading and caps the streamed bytes;
    - streams to `DATA_DIR/tmp/mcp/<uuid>`, which is deleted in `finally`, so nothing is held in RAM.
  - The result is wrapped as a Starlette `UploadFile` (filename sanitized with `Path(...).name`) and passed to the existing endpoint.
  - Caps per target:

    | Target | Cap |
    |---|---|
    | library asset | 250 MB (URL) |
    | texture, depth map | 32 MiB |
    | preset JSON | 1 MiB |
    | shader import JSON | 256 KB (as an inline string) |
    | project bundle | 200 MiB (the bundle importer holds it in RAM; documented risk) |
    | mixtape file | 1 GiB (URL; streamed to disk) |
- **`/mcp` body cap** (package A, in `assistants_api.mcp_post`). Reject `Content-Length > 12 MiB` with 413. Also count bytes while reading and abort past 12 MiB. Bodies over 1 MiB (declared, or counted while reading) need one of 2 slots (`asyncio.Semaphore(2)`), held until the reply. A third waits up to 10 s, then gets 503 with `Retry-After: 5`. The body is parsed from the read buffer without another copy.
- **Queue guard.** `_check_queue` (3 pending generate jobs) also applies to `ai_generate`, `calibrate(diffraction_test)` and `project(regenerate)`.
- **Destructive logging.** `call_tool` sets `actor.destructive = True` before running any tool with `destructive=True`. The exceptions are `burn_iso`, which manages its own flag, and a `delete` that failed validation.
- **Request id in Activity.** `call_tool` passes `request_id=result["request_id"]` to `activity.append` when the result dict has one, and only then (it stays backwards-compatible until package A lands).

#### 10.2.3 Changed existing tools

- **`import_asset_url` is renamed `import_asset`** and takes either `url` or `data_base64` plus `filename`. Its other arguments are `texture_url` / `texture_base64` plus `texture_filename`, `name`, `tags[]`, `notes`, `author` and `source_url`. The old name is dropped, because clients re-run `tools/list` and the server is stateless.
- **`generate_hologram`** gains every remaining form field:
  - booleans: `invert_depth`, `squeezed`, `cross_eyed`, `upright_bottom`, `swap`, `no_test`;
  - `patterns` (`classic`|`ladder`), `off_mode`, `seam_feather`, `detail`;
  - `depth_map_library_item_id`, `sbs_library_item_id`, `left_library_item_id`, `right_library_item_id`;
  - `shader_mode` (an id from `lookup(shaders)`), `splat_render_mode`, `bdr_carrier`, `bdr_dark_carrier`, `bdr_band_mode`;
  - `mode` (`auto`|`test-patches`, default `auto`, which means the endpoint infers it).

  `library_item_id` is no longer required in the schema. The tool requires it unless `mode=test-patches` or both `left_library_item_id` and `right_library_item_id` are set. Copy the enums from the endpoint and UI validation. Where the endpoint takes free text, use string + `maxLength`.
- **`generate_tilt`** gains `gratings`, `bdr_dark_carrier` and `bdr_band_mode`. **`generate_art2d`** and **`generate_zoetrope`** gain `bdr_carrier`, `bdr_dark_carrier` and `bdr_band_mode`.
- **`job_status`:** `job_id` becomes optional. Without it, the tool returns `{jobs: [Job…]}`, newest first, at most 20.
- **`list_isos`** gains `all` (bool, default false), which also lists outputs without an ISO. Its items gain `preset` and `previews: [filename]`.
- **`burn_iso`** is owned by package A; see §10.3.4.

#### 10.2.4 New tools: input schemas

Argument types: s = string, i = integer, n = number, b = boolean, a = array, o = object. **Bold** arguments are always required. "Per action" lists what the tool function enforces.

| Tool | Arguments | Per action / returns |
|---|---|---|
| `lookup` (RO) | **`what`** s enum: status, settings, shaders, shader, projects, project, output, output_project, output_mixtape, batches, batch, calibration, mixtape, bluray_carriers; `id` s≤200; `preset` s≤80; `verify` b | `id` is needed for shader, project, output, output_project and output_mixtape. `output` returns the full `list_outputs` entry (previews, `key_text`, mixtape, `lr_test`, `has_project`). `status` returns `{version, depth: <depth status>, ai: {enabled, image_provider, model3d_provider, image_configured, model3d_configured}, render_worker: {enabled, host}, jobs: {queued, running}}`. `settings` returns the §10.2.4 allow-list only. |
| `view` (RO) | **`target`** s enum: asset_thumb, asset_image, asset_file, depth_map, output_preview, project_thumb, zoetrope_preview; `id` s; `file` s≤200; `max_images` i 1-4 (1); `max_px` i 128-1568 (1024); `frames` i 2-120; `invert` b; `threshold` n 0-1 | `id` is always needed. `asset_file` needs `file` (for example `depth.png` or `frame_3.png`). `output_preview` takes `file`, or else returns the first `max_images` PNGs. `zoetrope_preview` treats `id` as the library item. Returns a `ToolResult` with image blocks and `{images: [...], available: [filenames]}`. |
| `edit_asset` | **`id`**; `name`, `notes`, `author` s; `tags` a[s]≤12; `squeezed`, `cross_eyed`, `depth_invert` b; `pose_index` i≥0; `pose_time` n 0-1; `hidden_parts` a[s]≤128; `shader_mode` s; `front_yaw` n -180..180; `front_pitch` n -90..90; `front_roll` n -180..180; `crop_box` o{x_min,x_max,y_min,y_max,z_min,z_max: 0..1}; `level_floor` b; `optimize_faces` i 10000-250000; `save_profile` o{id?, name, target_tab: hologram\|tilt\|art2d\|zoetrope, mode, params o}; `preview` b | The order is: PATCH (`update_library_item`), then auto-level, then optimize, then save profile. Each step is skipped if its argument is absent. Returns `{item, thumb_updated, level?, optimize?, profile?}`. With `preview: true` it also returns `asset_thumb` as an image, so the agent sees the framing it just changed. |
| `import_asset` | `url` s≤2000 \| `data_base64` s + `filename` s≤200; texture as above; `name`, `notes`, `author`, `source_url`; `tags` a | `{ok, item}` |
| `create_compound_asset` | **`kind`** s enum: stereo, frames, tilt_set, video; **`source_item_ids`** a[s] 1-120; `name`, `notes` s; `tags` a; `stereo_layout` s enum: sbs, lr; `squeezed`, `cross_eyed` b; `fps` n 1-60 | `{ok, item}` |
| `set_depth_map` | **`id`**; one of `source_library_item_id` s \| `url` \| `data_base64` + `filename` | `{ok, item}` |
| `ai_generate` | **`kind`** s enum: art, model3d; **`prompt`** s≤2000; `name` s; `tags` a; `optimize_for_holo`, `auto_depth` b; `ref_library_item_id` s | The description says it uses the owner's paid credits and to ask first. Returns `{ok, item}` or a Job. |
| `project` | **`action`** s enum: save, update, save_from_output, export, import, regenerate; `id` s; `output_id` s; `name` s≤120; `kind` s enum: hologram, tilt, art2d, zoetrope; `mode`, `preset`, `library_item_id`, `shader_id` s; `params`, `shader_params`, `overrides` o; `url` \| `data_base64` + `filename` | `update` needs `id`. `save_from_output` needs `output_id`: it loads that output's `project.json` and saves it as a project. `export` needs `id` or `output_id`, and returns `{download_url, filename}` using the public origin. It does not build the bundle. The URL is anonymous UI access, so it fails behind proxy auth, which is documented. `import` takes a bundle by URL or base64. `regenerate` needs `id` or `output_id` (see below). |
| `shader` | **`action`** s enum: save, import; `id`, `label` s≤64; `description` s≤180; `params` o; `import_json` s≤262144 | `save` needs `label`. `import` needs `import_json`, the file the UI exports. |
| `preset` | **`action`** s enum: upload, assign, rename, set_lr_pair; `preset_id` s; `new_name` s; `assign_action` s enum: toggle_shared, make_shared, make_batch, duplicate; `target_batch_id` s; `scope` s enum: batch, shared; `pair` s≤10; `url` \| `data_base64` + `filename` | `upload` takes a `.json` file (≤ 1 MiB). `set_lr_pair` needs `preset_id` and `pair` (empty clears it). |
| `output` | **`action`** s enum: rename, apply_mixtape; **`id`**; `name` s; `in_place`, `include_guide` b; `volume_label` s≤32; `zone` s enum: outer, inner | |
| `mixtape` | **`action`** s enum: config, add_from_library, add_file, update_file; `preset` s (default: the Settings `default_preset`); `enabled`, `include_guide` b; `volume_label` s; `zone` s enum: outer, inner; `library_item_id`, `file_id`, `folder`, `name` s; `url` \| `data_base64` + `filename` | |
| `batch` | **`action`** s enum: create, select, update, count; `batch_id`, `name`, `code`, `notes`, `label` s; `total`, `burned_good`, `void_discs` i≥0; `in_drive` b; `counter` s enum: add_good, add_void, add_calibration, add_bad, sub_good, sub_void | `select` needs `batch_id`. `count` needs `counter`. `reset` is deliberately absent: it goes through `delete(batch_reset)`. |
| `calibrate` | **`action`** s enum: make_random_iso, timing, geo, export_preset, diffraction_test; `speed` s≤8; `preset_name` s≤80; `sectors` i; `quadratic` b; `name`, `preset`, `bdr_band_mode` s | Returns a Job. `timing` and `geo` read a burned calibration disc. The description says so. |
| `update_settings` | Optional typed fields, all from the allow-list: `burn_engine`, `burn_speed`, `cal_burn_speed`, `burn_eject`, `show_all_presets`, `cal_timing_speed`, `cal_geo_speed`, `cal_preset_name`, `cal_quadratic`, `default_preset`, `default_patterns`, `default_off_mode`, `default_detail`, `default_distance`, `default_coverage`, `default_views`, `default_turn`, `default_no_test`, `disc_grid_mm`, `preview_quality`, `model_optimize_budget`, `depth_engine`, `ui_theme`, `ui_scheme` | Calls `post_settings` with only the fields given. Returns the allow-listed view. `burn_dummy` (the owner's "simulate burns by default") is readable through `lookup(settings)` but not writable. The allow-list is never extended to `hf_api_token`, any `ai_*` field (keys, endpoints, providers, models, the enable switch: a changed endpoint would send the stored key to another host), `render_worker_*`, assistants or backup. |
| `drive_tray` | **`action`** s enum: eject, close | |
| `cancel_job` (D) | **`job_id`** s≤40 | The description warns that cancelling a running burn voids the disc. |
| `delete` (D) | **`type`** s enum: asset, asset_depth, asset_profile, output, project, shader, preset, batch_entry, batch_reset, mixtape_file, mixtape_staging; `id` s; `profile_id` s; `preset` s; **`confirm`** b | `confirm` must be exactly `true`. `id` is needed for every type except `batch_reset` and `mixtape_staging`. `asset_profile` also needs `profile_id`. Each type maps to exactly one endpoint from §10.1, and the endpoint decides whether built-in items can be deleted. Returns the endpoint result. |
| `burn_request_status` (RO) | `request_id` s≤40 | Owned by package A; see §10.3.4. |

**`project(regenerate)` (the agent's "Reopen and render"):**

1. Load the project, from a saved project or the output's `project.json`.
2. Pick the endpoint by `kind`: `generate_hologram`, `generate_tilt`, `generate_art2d` or `generate_zoetrope`.
3. Build the call as `{**project.params, preset, library_item_id, name, **overrides}`.
4. Keep only names that are `Form(...)` parameters of that endpoint (drop `File` parameters and unknown keys).
5. Coerce each value to the parameter's annotation (`bool`, `int`, `float` or `str`), and drop `None`.
6. Run the queue guard, then call `call_endpoint`.

The result is what the UI does when you open a project and press Generate.

#### 10.2.5 Server `instructions` (replace `SERVER_INSTRUCTIONS` verbatim)

> HoloDisc Studio turns 3D models and images into holographic CD/DVD/BD-R disc images (ISOs) and burns them. Typical flow: list_library or import_asset -> optionally edit_asset / estimate_depth -> generate_hologram / generate_tilt / generate_art2d / generate_zoetrope (returns job_id) -> job_status until done -> view target=output_preview to check the disc layout -> burn_iso. Use lookup for settings, projects, shaders, batches and Mixtape, and view to see images. burn_iso is a dry run by default. With dry_run:false it only REQUESTS a burn: the owner must approve it in the HoloDisc Studio window, and then it starts. Poll burn_request_status and never try to work around the approval. delete and cancel_job cannot be undone, and ai_generate spends the owner's paid AI credits: ask the user first. After the user inspects a burned disc, record it with log_batch_outcome.

### 10.3 Burn approval

#### 10.3.1 What changes

- **`may_burn` is gone.** No key can burn on its own. The "May burn" toggle and the create checkbox are removed from the UI.
- **KeyStore migration** (`assistants.py`):
  - `_load` drops `may_burn` from each record, and the next `_save` writes `"version": 2`. The loader accepts versions 1 and 2.
  - `KeyStore.public()` no longer contains `may_burn`.
  - `create(name, where="", type_="mcp")` drops the parameter.
  - `update()` rejects `may_burn` with a 400: "May burn was removed in M4.5: real burns now need your approval in the Studio".
  - `POST /api/assistants` with `may_burn: true` gets the same 400. `false` or absent is ignored, so a cached old UI still works.
  - `Actor.may_burn` is deleted.
- **`Actor`** gains `approved_burn: Optional[dict] = None` (`{request_id, iso_id}`). Only the approve handler sets it, and never from client input.
- **`POST /api/burn` gate** (`server.py`, replacing the current `may_burn` check):
  - with any key and `force_override=true`: 403 "Keys cannot override the media guardrail";
  - with any key, `dummy=false` and no `approved_burn`, or one whose `iso_id` differs from `item_id`: 403 "Real burns requested with a key need your approval: use burn_iso (MCP) or POST /api/burn-requests, then approve it in HoloDisc Studio";
  - without a key (the web UI): unchanged.
- **Simulated (laser-off) burns stay free.** `simulate: true` over MCP, or `dummy=true` over REST, starts immediately and needs no approval. It writes nothing. "Dry run" over MCP (no drive access) is also free.

#### 10.3.2 State machine

States: `pending` → `starting` (transient, under lock), which ends in one of:

- `approved`: the burn job started, and `job_id` is set;
- back to `pending`, with `last_error` set: the endpoint refused (no disc, guardrail block, drive busy or format mismatch), so the human can fix it and click Approve again;
- `denied`.

Other transitions:

- `pending` → `denied`: the human clicked Deny, or the approve handler found the key revoked or the ISO changed or deleted. `deny_reason` is set.
- `pending` → `expired`: 30 min after creation (`BURN_REQUEST_TTL_S = 1800`).
- `pending` → `superseded`: the same key made a newer request.

Terminal states are `approved`, `denied`, `expired` and `superseded`.

Rules:

- **One pending request per key.** A new request supersedes that key's older pending one.
- **Rate limit.** A key can create at most one request per 30 s. Earlier attempts get a `ToolError` or a 429: "This key requested a burn 10 s ago (one request per 30 s). Wait 20 s and ask the user before requesting again; …". Refused attempts do not count and supersede nothing.
- **At most 5 pending requests in total.** A sixth gets a `ToolError` or a 429: "5 burn requests are already waiting for the owner".
- There is no per-drive limit (one drive). Approving a request while another burn runs gets "drive is busy", and the request stays pending.
- **ISO busy rule (any burn, UI or approved).** `POST /api/burn` and approve refuse (409; the request stays pending) while a queued or running job writes that ISO: a job whose `meta.iso`/`meta.iso_path` is the ISO's full path, whose `meta.output_dir` is its output folder (generators, Mixtape splices), or `calibrate-random` for the calibration ISO. `/api/burn` checks again right before `start_job`, after its drive probe. The other way round, an in-place `apply-mixtape` and `POST /api/calibrate/random` refuse (409) while a queued or running burn uses that ISO; burn jobs store the full path in `meta.iso_path`. The dry run lists a writer job under `problems`.
- **Deny cooldown.** The same key and `iso_id` cannot re-request within 60 s of a deny ("The owner denied this burn 40 s ago; ask the user before requesting again").
- **Expiry is lazy.** Every store access (create, get, list, approve, deny) first expires overdue requests and logs each one. There is no timer task.
- **Storage is in memory** (`BurnRequestStore` in `assistants.py`, stdlib only, behind a `threading.Lock`). It keeps every pending request plus the newest 100 terminal ones, and drops terminal ones after 24 h. **A restart drops everything.** `burn_request_status` then says "not found (the Studio restarted or it expired); request again", the same as jobs today.
- **The request snapshots the ISO.** It stores `iso_id`, `iso_path`, `size_bytes`, `mtime`, `media_type`, the output name, the library item name, `speed`/`engine`/`eject_after` (defaults from Settings as today) and the agent's `note` (≤ 200 chars). It also stores the dry-run `problems[]` at request time. **Approval is immutable:** the human approves exactly these parameters.

**Approve handler** (`POST /api/assistants/burn-requests/{id}/approve`):

1. Under the lock: expire overdue requests, require `pending` (else 409 "Request is <status>"), then set `starting`.
2. Load the key record. If the key is revoked or gone, set `denied` ("key revoked") and return 409.
3. `_resolve_iso(iso_id)` must exist with the same size and mtime. Otherwise set `denied` ("ISO changed or deleted since the request") and return 409.
4. Set `current_actor` to `Actor(source=req.source, key=rec, approved_burn={request_id, iso_id})`, then `call_endpoint(srv.burn_iso, item_id=…, speed, engine, dummy=False, eject_after, force_override=False)`. Look up `srv.burn_iso` at call time, not at import, so tests can monkeypatch it. Reset the actor in `finally`. The job-start hook attributes the job to the key, so no duplicate `job:burn` UI entry is written.
5. On success, set `approved` with `job_id` and `decided_at`, and return 200 `{request, job}`.
6. On `HTTPException`, go back to `pending` with `last_error=detail`, and return 409 `{detail, request}`. On any other exception, do the same with a short message.

#### 10.3.3 REST endpoints

| Method & path | Who | Body | Response |
|---|---|---|---|
| `POST /api/burn-requests` | Script key required (401 without one) | `{iso_id, speed?, engine?, eject_after?, note?}` | 202 `{request}` · 404 bad ISO · 429 limit · 409 cooldown |
| `GET /api/burn-requests/{id}` | A key sees only its own requests (404 otherwise). The UI sees any. | | `{request, job?}` |
| `GET /api/assistants/burn-requests?status=pending\|all&limit=1-100` | UI only (keyed requests are already refused for `/api/assistants*`) | | `{items, pending_count, server_time}` |
| `POST /api/assistants/burn-requests/{id}/approve` | UI only | `{}` | 200 `{request, job}` · 409 `{detail, request}` |
| `POST /api/assistants/burn-requests/{id}/deny` | UI only | `{reason?: ≤200}` | 200 `{request}` · 409 if not pending |

Public `BurnRequest` shape:

```json
{"id": "br_3f9a1c2b7d", "status": "pending", "created_at": 1797114430, "expires_at": 1797116230, "decided_at": null,
 "key_id": "key_…", "key_name": "Claude Code", "key_display": "hd_jNV5…", "source": "mcp",
 "iso_id": "20261212-…", "iso_name": "x.iso", "output_name": "x", "library_item_name": "…", "size_bytes": 4700000000,
 "media_type": "dvd", "speed": 4, "engine": "growisofs", "eject_after": true, "note": "…",
 "problems": ["no disc in the drive"], "last_error": null, "deny_reason": null, "job_id": null}
```

The path and mtime are internal and never returned. Approve and deny live under `/api/assistants/`, so the existing `KEYED_DENY_PREFIXES` covers them without changes.

#### 10.3.4 MCP tools (package A, new module `app/mcp_burn.py`)

`install_assistants` builds them and adds them with `ctx.mcp.tools.update(build_burn_tools(srv, ctx))`. The old `t_burn_iso` block is deleted from `mcp_server.py`.

**`burn_iso` (destructive).** Arguments:

- **`iso_id`** s≤200;
- `dry_run` b (default true);
- `simulate` b;
- `speed` i 1-16;
- `engine` s enum: growisofs, xorriso;
- `eject_after` b;
- `note` s≤200, which is shown to the human in the approval prompt.

`confirm` is removed. Old clients get "unknown argument 'confirm'", which tells them clearly what to change.

Its results:

- **Dry run:** as today, minus `key_may_burn`, plus `approval_required: !simulate`. `next_step` reads: "Show this to the user. To burn, call burn_iso with dry_run:false; the owner then approves it in HoloDisc Studio".
- **`dry_run:false`, `simulate:true`:** the burn starts at once and returns a Job.
- **`dry_run:false`, real burn:** creates the request and returns `{request_id, status: "pending", expires_at, expires_in_s, problems, next_step}`. `next_step` reads: "Ask the user to approve the burn in HoloDisc Studio (a prompt appears at the top of the window). Poll burn_request_status every 15-30 s".

**`burn_request_status` (read-only).** `request_id` is optional. With it, the tool returns the `BurnRequest` plus `expires_in_s`, and `job: {status, returncode}` once the burn has started. Without it, it returns this key's last 10 requests. A key cannot see another key's requests ("not found").

#### 10.3.5 Activity

| Event | source | tool | key | destructive |
|---|---|---|---|---|
| MCP `burn_iso` creating a request | mcp | `burn_iso` (`request_id` field set) | requesting key | false |
| REST create | rest | `POST /api/burn-requests` (via the middleware) | requesting key | false |
| Approve and start | ui | `burn_request.approve`, args `{request_id, iso, speed, engine}`, `job_id` | **requesting key** (`key_id` and `key_name`, so the key filter shows it) | **true** |
| Approve refused (stays pending, or auto-denied) | ui | `burn_request.approve`, `result: "error"` | requesting key | false |
| Deny | ui | `burn_request.deny`, args `{request_id, reason}` | requesting key | false |
| Expire | **system** (a new source value) | `burn_request.expire` | requesting key | false |
| Superseded | not logged; the newer request's entry is enough | | | |

`ActivityLog.append` gains `request_id: Optional[str] = None`, which is stored only when it is set. The Activity source filter gains "System".

#### 10.3.6 UI (Studio-wide, not only Settings)

- **Polling.** `GET /api/assistants/burn-requests?status=pending` runs every 5 s while `document.visibilityState === "visible"`, every 30 s otherwise, and immediately on `visibilitychange`. The response is tiny, and anonymous UI GETs are not logged.
- **Pill.** A `#br-pill` sits in the topbar next to `#drive-pill`, reading "1 burn request" or "N burn requests". It uses the danger accent, is hidden when the count is 0, and its click opens the modal for the oldest pending request.
- **Toast.** A request id the UI has not seen before raises `toast("Claude Code wants to burn “x.iso”. Review", "warn")`. Ids are kept in a `Set` in memory. The toast is clickable and opens the modal. **The modal never opens by itself**, so a stray click or keypress cannot approve.
- **Modal `#br-modal`** (follow ui-style §4 for physical disc writes):
  - **Title:** "Approve burn?"
  - **Body, top to bottom:**
    - the requesting key's name and `display` with an "Assistant (MCP)" or "Script (REST)" chip;
    - the agent's `note` in a quote style, plain text and never rendered as HTML;
    - ISO name, output name and library item, size, media type, speed, engine and eject;
    - the first output preview PNG as a thumbnail (`/api/outputs/{iso_id}/file/<first preview>`), when there is one;
    - a **live drive check**: on open and every 5 s while open, call `GET /api/drive/info` and show the media, blank state and guardrail verdict, plus any `last_error`;
    - a countdown to `expires_at`, computed from `server_time`.
  - **Pager:** "1 of N" with prev/next when several requests are pending.
  - **Buttons:** Deny (secondary), which opens an optional reason field and then confirms; and **Approve & burn** (danger). Approve is disabled for 1.5 s after opening, while a live check shows no disc, a guardrail block or a format mismatch (the tooltip says why), and while the request is in flight.
  - **On 409** the modal shows the `detail` inline and stays open.
  - **On success** it closes, shows the toast "Burn started", and calls `attachJob(job.job_id)` so the burn console opens.
  - Esc and a backdrop click close the modal without deciding.
- **Settings → Assistants:** the "May burn" toggle is removed (package C). The section hint reads: "Assistants can prepare and *request* burns. Every real burn waits for you to approve it here."

### 10.4 "+ New key" agent picker (contract)

**Server** (new module `app/agent_setup.py`, plus the `api_create_assistant_key` function):

- `POST /api/assistants` accepts `agent` ∈ `claude_code | codex | gemini_cli | cursor | vscode | antigravity | other`, default `claude_code`. It only applies to `type: "mcp"`, and an unknown value gets a 400. **The agent is not stored on the key.** It is presentation only, so the KeyStore does not change.
- The 201 response adds:
  - `setup`: the block for the chosen agent;
  - `setups`: all seven MCP blocks, so the user can switch agents in the shown-once panel without a new key. Script keys get one `curl` block.
  - `setup_command` stays as it is today (the Claude Code command for MCP, `curl` for REST), for backwards compatibility and the existing test.
- `SetupBlock`:

  ```json
  {"agent": "cursor", "label": "Cursor", "kind": "command|file|info", "language": "shell|json|toml|text",
   "path": "~/.cursor/mcp.json" | null, "text": "<snippet with URL and secret filled in>",
   "notes": ["Merge the holodisc entry into mcpServers if the file already exists."], "docs_url": "https://…" | null}
  ```

  - `command`: one shell command to run.
  - `file`: content to put in or merge into `path`.
  - `info`: values to type into an agent's settings screen.
- **Rendering:**
  - Templates are plain strings with the tokens `{{URL}}`, `{{SECRET}}` and `{{SERVER}}` (`holodisc`), filled with `str.replace`. Do not use `str.format`, because it clashes with JSON braces.
  - The secret alphabet (`[A-Za-z0-9_-]`) is safe in shell double quotes, JSON and TOML.
  - **`mcp_url` must match `^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/mcp$`.** It comes from `Host` and `X-Forwarded-*`, so a crafted header could otherwise inject shell syntax into a command the owner pastes. If it does not match, every block becomes `kind: "info"` with the note "Set HOLODISC_PUBLIC_URL to this Studio's https URL to get a ready-made command", and the secret is still shown.
- **Templates.** Researched 2026-12-13 against each agent's official docs. All seven support streamable HTTP with a static header natively (no `mcp-remote` fallback needed).

  | agent | kind (expected) | language | path | text |
  |---|---|---|---|---|
  | `claude_code` | command | shell | — | `claude mcp add --transport http {{SERVER}} {{URL}} --header "Authorization: Bearer {{SECRET}}"` (unchanged) |
  | `codex` | file | toml | `~/.codex/config.toml` | `[mcp_servers.{{SERVER}}]\nurl = "{{URL}}"\nhttp_headers = { "Authorization" = "Bearer {{SECRET}}" }`. Notes: "`codex mcp add` has no header flag, so edit the file." and "To keep the key out of the file, use `bearer_token_env_var = \"HOLODISC_KEY\"` and `export HOLODISC_KEY=…` instead." Docs: https://developers.openai.com/codex/mcp |
  | `gemini_cli` | command | shell | — | `gemini mcp add -s user -t http -H "Authorization: Bearer {{SECRET}}" {{SERVER}} {{URL}}`. Note: "Drop `-s user` to add it to this project only (`.gemini/settings.json`)." Docs: https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md |
  | `cursor` | file | json | `~/.cursor/mcp.json` | `{"mcpServers": {"{{SERVER}}": {"url": "{{URL}}", "headers": {"Authorization": "Bearer {{SECRET}}"}}}}` (pretty-printed). Note: "Use `.cursor/mcp.json` for one project. Merge into `mcpServers` if the file exists." Docs: https://cursor.com/docs/context/mcp |
  | `vscode` | file | json | `.vscode/mcp.json` | `{"servers": {"{{SERVER}}": {"type": "http", "url": "{{URL}}", "headers": {"Authorization": "Bearer {{SECRET}}"}}}}` (pretty-printed). Note: "Or run *MCP: Open User Configuration* to add it for all workspaces. Merge into `servers` if the file exists." Docs: https://code.visualstudio.com/docs/copilot/customization/mcp-servers |
  | `antigravity` | file | json | `~/.gemini/config/mcp_config.json` | `{"mcpServers": {"{{SERVER}}": {"serverUrl": "{{URL}}", "headers": {"Authorization": "Bearer {{SECRET}}"}}}}` (pretty-printed). Notes: "Antigravity uses `serverUrl`, not `url`." and "Per workspace: `<workspace>/.agents/mcp_config.json`." Docs: https://antigravity.google/docs/mcp |
  | `other` | info | text | — | `MCP URL: {{URL}}\nTransport: Streamable HTTP (POST only, JSON responses, no SSE, no session)\nHeader: Authorization: Bearer {{SECRET}}`, with the note "Follow your agent's guide for adding a remote HTTP MCP server with a custom header." |

**UI** (`#ak-modal`):

- **Form:**
  - An **Agent** dropdown `#ak-agent` with the seven labels "Claude Code", "Codex", "Gemini CLI", "Cursor", "VS Code", "Antigravity" and "Other". It uses the custom select styling from ui-style §2.
  - It shows only while the type is Assistant (MCP). It defaults to the last choice, kept in `localStorage["hd.ak.agent"]` (the agent id only, never a secret).
  - The "May burn discs" checkbox is removed.
- **Shown once:**
  - the secret field, as today;
  - a second dropdown `#ak-setup-agent`, pre-set to the chosen agent, that switches between the `setups` blocks on the client;
  - a heading built from `kind`: "Run this in a terminal" (command), "Add this to `<path>`" (file) or "Use these settings in your agent" (info);
  - a read-only monospace `textarea` with Copy, a notes list, and a "Setup guide" link when `docs_url` is set.
- Closing the modal drops `setups` and the secret from memory, as today.
- Key rows lose the May burn toggle.

### 10.5 Render worker image and setup snippets

**Image.** `ghcr.io/tymec/holodisc-studio-worker`, built from `Dockerfile.worker`, linux/amd64 only (the CLIs are published `-r linux-x64`). It gets the same tags as the Studio image: `{{version}}`, `{{major}}.{{minor}}`, and `latest` on non-prerelease tags.

**`release.yml`:**

- Add a `worker-release` job in parallel with `docker-release`. It uses the same checkout, buildx and login steps, then:
  - `docker/metadata-action` with `images: ghcr.io/${{ github.repository }}-worker`, which the action lowercases;
  - the same `tags:` block;
  - `labels` adding `org.opencontainers.image.title=holodisc-worker`;
  - `docker/build-push-action` with `file: Dockerfile.worker`, `platforms: linux/amd64`, `cache-from: type=gha,scope=worker` and `cache-to: type=gha,mode=max,scope=worker`. The separate scope keeps the two images from evicting each other's cache.
- `github-release` gets `needs: [docker-release, worker-release]` and appends `docker pull ghcr.io/<repo>-worker:<tag>` to the notes.
- **One-time manual step for the owner:** GHCR creates new user-owned packages as **private**. After the first release, open GitHub → Packages → `holodisc-studio-worker` → Package settings, and set visibility to **Public**. Check it with an anonymous `docker pull`.

**Studio side** (`render_worker.py`):

- **New `GET /api/render-worker/setup?name=desktop`**, UI only. `/api/render-worker` is added to `KEYED_DENY_PREFIXES`. That also closes an existing gap: today a Script key can rewrite the worker URL.
- The image repo comes from `HOLODISC_WORKER_IMAGE`, default `ghcr.io/tymec/holodisc-studio-worker`.
- The tag comes from `HOLODISC_WORKER_TAG`, defaulting to `<major>.<minor>` of `app.version`. That gets patch updates while keeping the Studio↔worker protocol in step.
- `name` must match `^[A-Za-z0-9._-]{1,40}$`, default `desktop`.
- The host port is the port of the saved worker URL, or else 8766. The container port is always 8766.
- The response:

  ```json
  {"image": "ghcr.io/tymec/holodisc-studio-worker:1.1", "token_set": true, "port": 8766, "name": "desktop",
   "docker_run": "…", "compose": "…", "notes": ["…"]}
  ```

- With no token saved: `token_set: false`, and the snippets contain the placeholder `PASTE_TOKEN`. It is shorter than the worker's 16-character minimum, so a pasted snippet fails to start instead of running with a known token, and it has no shell metacharacters. The UI then points the user to "Generate token".
- Every call is logged as `source: "ui"`, `tool: "render_worker.setup_viewed"`. The response contains the full token, consistent with `/api/settings` under the threat model in §1.

**The snippets** (values are quoted: `shlex.quote` in `docker run`, JSON-style double quotes in compose with `$` doubled so Compose does not interpolate; a hex token and a plain image name come out exactly as below):

```
docker run -d --name holodisc-worker --restart unless-stopped -p {PORT}:8766 -e HOLODISC_WORKER_TOKEN={TOKEN} -e HOLODISC_WORKER_NAME={NAME} {IMAGE}
```

The command is one line, so it works unchanged in bash, zsh, PowerShell and cmd.

```yaml
services:
  holodisc-worker:
    image: "{IMAGE}"
    container_name: holodisc-worker
    restart: unless-stopped
    ports:
      - "{PORT}:8766"
    environment:
      HOLODISC_WORKER_TOKEN: "{TOKEN}"
      HOLODISC_WORKER_NAME: "{NAME}"
      # Optional upload caps (MB):
      # HOLODISC_WORKER_MAX_FILE_MB: "2048"
      # HOLODISC_WORKER_MAX_TOTAL_MB: "4096"
```

`notes`:

- "Run it on a trusted LAN or VPN only (plain HTTP)."
- "x86-64 only: on Apple Silicon or ARM it runs slowly under emulation."
- "Update: `docker pull {IMAGE}` and recreate (`docker compose pull && docker compose up -d`)."
- "Then set the worker URL to `http://<this PC's IP>:{PORT}` and press Test connection."

`HOLODISC_WORKER_PORT`, `HOST`, `DIR` and `TOKEN_FILE` are left out on purpose. Defaults inside the container are fine, and a named volume for the work dir would be root-owned while the image runs as `worker`.

**UI** (Settings → Render worker):

- A "Set up the worker" disclosure under the existing fields holds:
  - a name input (default "desktop");
  - a segmented control: `docker run` / `docker-compose.yml`;
  - a read-only monospace textarea with Copy, plus the notes.
- The snippet is fetched only when the disclosure opens, so the token never appears on page load. It is re-fetched after "Generate token", after saving a new token, and after a URL change.
- `worker/README.md` changes: "Run with Docker" now leads with the GHCR image and the snippets above. The local build is kept as "Build it yourself".

### 10.6 Memory and safety notes (1.5 GiB)

- **No new long-lived tasks.** Burn requests are in memory, with at most 5 pending and 100 terminal.
- **Images:** one decode at a time, a 25 MP source cap (JPEGs drafted down before decoding), and at most 1.5 MB per image and 4 images per call.
- **`/mcp` bodies over 1 MiB:** at most 2 at a time (§10.2.2).
- **Uploads:** base64 is ≤ 8 MiB, spooled to disk above 1 MiB. URL downloads stream to `DATA_DIR/tmp/mcp` and are deleted afterwards.
- **Known RAM risk:** the project bundle import (an existing endpoint) holds the whole bundle in RAM. MCP caps bundles at 200 MiB.
- **Residual risk (unchanged class):** the UI has no login. An agent that also has shell access to the LAN could call `/api/burn` or `…/approve` anonymously. Approval protects against a *cooperative* agent acting on its own, which is the stated goal. It is not a security boundary while the UI is open. Proxy auth (§1) is still the recommendation. The optional extra "Burn PIN" would make approval a real boundary.

### 10.7 Optional extras (owner to decide; not specified in detail)

- **Burn PIN.** The owner sets a PIN in Settings, stored as a hash and never returned. Approve, and optionally every UI burn, requires it, with a rate limit. This turns approval into a real boundary even against an agent that has shell access.
- **Worker auto-discovery.** The worker announces itself via mDNS (`_holodisc-worker._tcp`) or a UDP broadcast. Settings would list the workers it finds and fill in the URL. The token still has to be pasted.
- **MCP resources and prompts.** These would expose library items, outputs and previews as `resources` (with `resources/read` returning blobs, which saves base64 in tool results), plus `prompts` such as "make a hologram from this image" or "calibrate a new spindle".
- **Per-key read-only scope.** A key flag `scope: "read" | "full"`. Read keys see only the 9 read-only tools, and keyed REST is limited to GET.
- **Activity approve/deny inbox.** A "Requests" tab in the Activity modal listing pending and recent requests with inline Approve and Deny. It would reuse the same endpoints and modal.
- **Server-side hologram simulation render** for `view`, so that agents can see the "Physical LED" look.
- **Pin the HoloStudio3D commit** in both Dockerfiles (`ARG HOLOSTUDIO3D_REF`). Today `git clone --depth 1` of HEAD makes the images non-reproducible.

### 10.8 Test plan

Tests run locally in Docker with the app image, **never on the production server**. One-time setup: build a test image on top of the local app image.

```bash
docker build -t holodisc-local .                       # if not built yet
printf 'FROM holodisc-local\nRUN pip install --no-cache-dir pytest httpx\n' | docker build -t holodisc-test -
docker run --rm -v "$PWD":/w -w /w -e HOLODISC_DATA_DIR=/tmp/hd-test holodisc-test \
  python -m pytest -q -p no:cacheprovider tests/
```

- `-p no:cacheprovider` avoids the root-owned `.pytest_cache` that earlier runs left behind.
- The tests put `/w/app` on `sys.path`, so they run the mounted code, not the image's copy.
- The container has no `/dev/sr0`. A real burn therefore stops at "not available", which is the expected result.
- Tests that need a successful burn monkeypatch `server.burn_iso` or `server.start_job`.

Manual checks after merge:

- **Playwright**, light and dark themes, at 1080 px and 800 px:
  - the key dialog for each of the seven agents;
  - the burn request pill, toast and modal (approve with no disc → inline error; deny; expiry countdown);
  - the worker setup snippets.
- **`mcp` 2.3 Python client:** `tools/list` returns 32 tools, and `view` returns a decodable image block.
- **Real end-to-end burn:** request over MCP, approve in the UI, the disc burns, then `log_batch_outcome`.

### 10.9 Implementation breakdown (4 parallel packages)

Each package runs in its own git worktree, branched from **local `main` including this spec commit**. Per the last handoff, worktrees branch from `origin/main`: push first, or fast-forward the worktree. **Nobody edits `CHANGELOG.md`;** the integrator adds the entries at merge. The merge order is A → B → C → D, and any order works for conflicts, since the shared files are split by region below.

**Shared-file regions**

| File | A | B | C | D |
|---|---|---|---|---|
| `app/assistants.py` | owns | | | |
| `app/assistants_api.py` | all except the two items to the right (new routes appended at the end of `install_assistants`, `mcp_post` body cap, burn tools registration) | — | `api_create_assistant_key` only | `KEYED_DENY_PREFIXES` line only |
| `app/mcp_server.py` | delete the `t_burn_iso` block only | owns everything else, including `SERVER_INSTRUCTIONS` | | |
| `app/server.py` | `burn_iso` gate (the `actor` check at the top of `burn_iso`) only | — | | |
| `app/static/app.js` | new `initBurnRequests()` IIFE **appended at EOF**; `#act-source` "System" option handling, if any | — | inside `initAssistants`: key-row render (May burn toggle removal) and the new-key modal/create code | render worker block (`loadRenderWorkerSettings` … `bindRenderWorkerSettings`) only |
| `app/static/index.html` | `#br-pill` in the topbar after `#drive-pill`; `#br-modal` after `#activity-modal`; "System" option in `#act-source` | — | `#ak-modal` markup and the Assistants section hint | Render worker section only |
| `app/static/style.css` | new rules **appended at EOF** | — | after the last `.ak-` rule | reuse `.ak-copy` (no new CSS, or after the render-worker rules) |
| `tests/test_assistants.py` | owns (updates `may_burn` tests) | | | |

**Package A: approved burns and the `may_burn` removal** (security core; use an Opus-level review)

- **Files:** `app/assistants.py` (`BurnRequestStore`, KeyStore migration, `Actor.approved_burn`, `ActivityLog.append(request_id=…)`), `app/assistants_api.py` (regions above), new `app/mcp_burn.py`, the `server.py` gate, the UI regions above, `tests/test_assistants.py`, new `tests/test_burn_requests.py`.
- **Acceptance** (`tests/test_burn_requests.py` plus the updated `test_assistants.py`):
  - **Store unit tests:** create → pending; a second request from the same key supersedes the first; the global limit of 5; the deny cooldown of 60 s (use a monkeypatched clock); lazy expiry after the TTL logs `burn_request.expire` with `source: "system"`; terminal requests are pruned; no path or mtime in `public()`.
  - **MCP:**
    - `burn_iso` dry run has `approval_required` and no `key_may_burn`;
    - `dry_run:false` returns `pending` and creates no job (`len(JOBS)` unchanged);
    - `confirm` gets "unknown argument";
    - `simulate:true` reaches the endpoint (the 400 "not available" proves it was not gated);
    - `burn_request_status` without an id lists only this key's requests, and another key's id returns not found.
  - **Approve:**
    - with no drive: 409, the request stays `pending` with `last_error`;
    - with `server.burn_iso` monkeypatched to record `current_actor.get().approved_burn` and return a fake job: 200, `approved`, `job_id`, and one Activity entry `burn_request.approve` with `destructive: true`, the requesting `key_id` and `request_id`;
    - a second approve → 409;
    - revoked key → `denied`;
    - ISO touched (mtime changed) → `denied`.
  - **Deny** → `denied` with the reason, and logged.
  - **REST:**
    - Script key `POST /api/burn` with `dummy=false` → 403 mentioning burn-requests;
    - `force_override=true` with a key (even `dummy=true`) → 403;
    - `POST /api/burn-requests` → 202;
    - keyed `GET /api/assistants/burn-requests` → 403;
    - anonymous `POST /api/burn-requests` → 401.
  - **Keys:**
    - `PATCH {may_burn: true}` → 400;
    - `POST` with `may_burn: true` → 400, and with `false` → 201;
    - an old v1 file with `may_burn: true` loads, `public()` has no `may_burn`, and a save writes version 2 without it.
  - **`/mcp`:** a body over 12 MiB → 413.
  - **Manual Playwright:** pill and toast appear within 5 s of an MCP request; modal content; Approve disabled for 1.5 s and when the live check shows no disc; Deny; Esc does not decide.

**Package B: MCP parity and images**

- **Files:** `app/mcp_server.py` (everything except the burn block), new `app/mcp_media.py` (`encode_image`, `upload_from_args`, `fetch_public_url`, `response_bytes`), new `app/mcp_tools.py` (all new tools from §10.2.4 except the burn tools, plus the `PARITY` dict), new `tests/test_mcp_parity.py`. **No** changes to `server.py`, `assistants*.py` or the UI.
- Work in two phases inside the package: first the infrastructure (§10.2.2) and its tests, then the tools.
- **Acceptance** (`tests/test_mcp_parity.py`):
  - **Parity:** every `app.routes` path and method is a key in `PARITY`, the value being a tool name or `"excluded: <reason>"`. `PARITY` also lists A's and D's new routes ahead of time; extra keys are allowed. Every tool named in `PARITY` exists, apart from `burn_iso` and `burn_request_status`, which come from A.
  - **`tools/list`:** 31 tools on B's branch (B's 30 plus the legacy `burn_iso`, which A replaces), 32 after A merges. Assert `>= 31` and the exact name set minus `burn_request_status`. Check names as in §10.2.1, the right `readOnlyHint`, `destructiveHint` and `openWorldHint` per tool, and ≤ 48 KB serialized.
  - **`call_endpoint`:** works on a sync endpoint (`get_library_thumb`).
  - **Images:** after `import_asset` with a 64×48 PNG as base64, `view(asset_image, max_px=32)` returns an image block whose base64 decodes to a PNG with a long edge ≤ 32, and `structuredContent.images[0].width ≤ 32`. A synthetic 16-bit PNG through `view(asset_file)` is converted. A source over 25 MP gives `isError`.
  - **Uploads:** base64 over the cap gives `isError` before decoding. `url` pointing at `127.0.0.1` is refused. A redirect to a private host is refused, and so is a DNS answer that changes from public to private between the check and the connect (local `http.server`, monkeypatched `getaddrinfo` and `_ip_allowed`). A slow-drip server hits the total deadline.
  - **`edit_asset`:** `crop_box` and `front_pitch` round-trip through `get_asset`. Invalid `crop_box` keys are rejected. `level_floor` on a non-model returns the endpoint's 400 text as `isError`.
  - **`delete`:** without `confirm` → error; with it → the endpoint is called and the Activity entry is `destructive: true`. Every enum type maps to an existing endpoint function (checked by introspection).
  - **Settings:** after setting `hf_api_token` through anonymous REST, `lookup(settings)` contains no key matching the redaction regex and no `ai_*` or `render_worker_*` keys. `update_settings` with `hf_api_token` gives "unknown argument".
  - **Projects:** `project(save)`, then `lookup(project)`, then `project(regenerate, overrides)` passes only `Form` parameters (spy on the endpoint), and the queue guard applies.
  - **Other tools:** `job_status` without an id lists jobs. `shader(save)`, then `lookup(shader)`, then `delete(shader)`. `batch(count)`. `mixtape(config)`.

**Package C: agent setup snippets**

- **Files:** new `app/agent_setup.py`, `api_create_assistant_key` in `assistants_api.py`, the `#ak-modal` and key-row regions (app.js, index.html, CSS), new `tests/test_agent_setup.py`.
- Coordinate with A: C's create route calls `ctx.keys.create(name, where, type)` with 3 positional arguments, which works before and after A's signature change. The `may_burn: true` → 400 check lives in this route, so C implements it.
- **Acceptance** (`tests/test_agent_setup.py`):
  - `setups` has exactly the seven agents, in order, for MCP, and one `curl` block for REST;
  - each block's `text` contains the secret and the URL, and has no `{{` left;
  - `kind`, `language` and `path` agree (`file` ⇒ `path` set);
  - `setup_command` is unchanged (the existing assertion still passes);
  - an unknown `agent` → 400;
  - a crafted `X-Forwarded-Host: evil";rm -rf ~;"` makes every block `kind: "info"`, with no quote characters from the host in any `text`;
  - `json.loads` succeeds on every `language: "json"` block, and `tomllib.loads` on every `toml` block;
  - **manual Playwright:** the dropdown is hidden for Script keys, switching agents after creation updates the snippet, and the choice is remembered.

**Package D: worker image and setup**

- **Files:** `.github/workflows/release.yml`, `app/render_worker.py` (the `/setup` route), the `KEYED_DENY_PREFIXES` line, the render worker regions in app.js and index.html, `worker/README.md`, a `Dockerfile.worker` header comment, new `tests/test_worker_setup.py`.
- **Acceptance** (`tests/test_worker_setup.py`):
  - with no token: `token_set: false` and a placeholder in the snippets;
  - after `POST /api/render-worker/config {token}`, both snippets contain the full token, the image `ghcr.io/tymec/holodisc-studio-worker:<major.minor>` (and honour `HOLODISC_WORKER_IMAGE` and `HOLODISC_WORKER_TAG` via monkeypatched env), and the port from the saved URL;
  - `docker_run` is a single line;
  - the compose text parses as YAML if PyYAML is present, and otherwise passes structural string checks;
  - a bad `name` → 400;
  - a keyed (Script) request to any `/api/render-worker/*` → 403;
  - Activity has a `render_worker.setup_viewed` entry.
- **Workflow checks:** `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:latest` passes. Running `docker build -f Dockerfile.worker .` locally still works.
- **After the first tagged release**, the owner sets the package to public, and an anonymous `docker pull` succeeds.
