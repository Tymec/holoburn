# Assistants: keys, MCP endpoint and Activity log (M4.3)

Lets AI assistants (Claude Code and other MCP clients) and scripts drive HoloBurn, and records what they did. Code: `app/assistants.py` (key store, activity log, redaction), `app/assistants_api.py` (REST routes, auth middleware, `/mcp` route), `app/mcp_server.py` (MCP protocol and tools). `server.py` wires them in with `install_assistants(app, module)` at the end of the file.

## 1. Threat model and what keys do (read first)

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

> **M5.2 adds an optional site password and Burn PIN** (§10.7). This section describes an install without them, which is the default.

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
>
> **M4.6 adds read-only keys** (`scope: "read"`). See §11.4.
>
> **M5.2:** with a site password set, "No `Authorization`" needs a login session on every route but the public ones, and a key is refused outside `/api` and `/mcp`. See §10.7.1.

| Request | No `Authorization` | Valid key (right type) | Bad, revoked or wrong-type key |
|---|---|---|---|
| `POST /mcp` | 401 + `WWW-Authenticate: Bearer realm="holoburn"` | served, logged per tool call | 401 (bad/revoked) / 403 (rest key) |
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

`mcp_url` is built from `HOLOBURN_PUBLIC_URL` if set, else `X-Forwarded-Proto`/`X-Forwarded-Host`/`Host` (the same rule as the Sketchfab userscript).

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
  - all DELETE requests;
  - revoking or deleting a key, and removing or resetting the site password or PIN (judged on read, so older entries count too).
  - Simulated (laser-off) burns are not destructive.
- **Rotation:** size-based. Before appending a line that would push `activity.jsonl` past 1 MiB, the files shift: `activity.jsonl` becomes `.1`, `.1` becomes `.2` …, and `.4` is deleted. That keeps 5 files (≈5 MiB, tens of thousands of entries). The constructor parameters are `max_bytes` and `keep`.
- **Two logs:** what a key does without destroying anything (reads, refused and failed calls, ordinary changes) goes to `activity-keys.jsonl`, with the same rotation. So a busy key cannot push deletes, burns, key changes and logins out of `activity.jsonl`. `GET /api/activity` shows both as one list.
- **Repeated REST reads:** the same GET by the same key is logged once per 10 minutes, and at most 200 characters of its query are kept.
- A failed log write never fails the user's action.
- **Args summary / redaction** (`summarize_args`):
  - any field whose name matches `key|token|secret|passw|auth|cookie|credential|session` becomes `"[redacted]"`;
  - strings that look like an `hd_` key are redacted;
  - URLs lose userinfo, query and fragment (signed download links);
  - strings are cut to 120 chars, lists to 5 items plus `"…+N"`, and nesting to 2 levels;
  - if the whole summary is over 1000 chars it is replaced by `{"_truncated": "…"}`.

## 7. MCP endpoint

> **M4.6 changes this section.** Sessions (`Mcp-Session-Id`), a POST upgraded to SSE for elicitation, resources and prompts. See §11.1 and §11.3. Where this section and §11 disagree, §11 wins.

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
| `generate_hologram` | **`library_item_id`**, `name`, `preset`, `views`, `turn`, `yaw`, `pitch`, `zoom`, `strength`, `focus`, `distance`, `width`, `large`, `move_x`, `move_y`, `copies`, `render_textured`, `grating_pair`, `parallax_axis`, `focus_front`, `mixtape_enabled` | Job |
| `generate_tilt` | **`library_item_ids`** (1-4 images in order, or one tilt_set), `name`, `preset`, `threshold`, `width`, `move_x`, `move_y`, `rotate`, `parallax_axis`, `mixtape_enabled` | Job |
| `generate_art2d` | **`library_item_id`**, `name`, `preset`, `mixtape_enabled` | Job |
| `generate_zoetrope` | **`library_item_id`**, `name`, `preset`, `frames`, `invert`, `threshold`, `engine` (tilt, art2d), `mixtape_enabled` | Job |
| `job_status` | **`job_id`**, `log_lines` ≤200 (20) | Job + `logs[]` |
| `list_isos` | `limit` ≤200 (30) | `{total, items: [{id, name, kind, media_type, iso_name, size_bytes, mtime, library_item_id, …}]}` (only items that have an ISO) |
| `drive_info` | `read_disc_id` b (default true) | same as `GET /api/drive/info`, plus `disc_id`, `disc_serial`, `disc_id_status`, `disc_match` for a used DVD-R (§12). `read_disc_id=false` skips reading the disc. |
| `burn_iso` | **`iso_id`**, `dry_run` (true), `confirm` (false), `simulate` (false), `speed`, `engine` (growisofs, xorriso), `eject_after`, `disc` (rewritable batch: slot number or ID like `ONYX-5·2`) | dry run: `{dry_run, would_burn, key_may_burn, drive, ready, problems[], next_step}`; otherwise Job |
| `log_batch_outcome` | **`outcome`** (good, void, calibration, bad), `label`, `entry_id`, `library_item_id` | `{ok, entry_id, batch: {id, name, total, burned_good, void_discs}}` |

Job = `{job_id, kind, title, status, returncode, created_at, started_at, finished_at, iso_id?, media_type?, dummy?}`. `iso_id` (the output folder) is what `burn_iso` takes once `status == "done"`.

How tools call the app:

- Generate, library, preset, drive, depth and batch tools call the existing FastAPI endpoint functions directly. They go through `call_endpoint`, which fills each omitted `Form(...)` default from the signature, so validation and generator logic stay in one place.
- Inputs come from the library only: no uploads over MCP. Built-in samples are library items.
- `import_asset_url` refuses hosts that resolve to non-global addresses (loopback, RFC 1918, link-local, etc.).
- `import_asset_url` runs the blocking download in a worker thread.

### Burn safety

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

1. `dry_run` defaults to **true**. A dry run touches nothing. It resolves the ISO and reads the drive snapshot and guardrail. It reports `problems`: no drive, busy, empty, a written write-once disc (never the disc type), format mismatch, key lacks `may_burn`.
2. Any drive job needs `dry_run: false` **and** `confirm: true` (exactly the boolean).
3. A real burn (not `simulate`) also needs the key's `may_burn` (owner-only toggle in the UI). The `/api/burn` endpoint enforces this again for any keyed request.
4. The media guardrails always apply (`force_override` is never passed).
5. Real burns are logged with `destructive: true`. Refused attempts are logged with `result: "error"`.

The server `instructions` tell the assistant to show the dry run to the user and get explicit approval before a real burn.

## 8. UI contract (Settings → Assistants, Activity)

> **M4.5 changes this section.** `may_burn` is removed and real burns need a human approval in the Studio. See §10.3. Where this section and §10 disagree, §10 wins.

For the UI worker. Follow `DESIGN.md` ("Safety and Confirmations" for burn-related confirmations).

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
  - `setup_command` with its own Copy button. For MCP keys that is `claude mcp add --transport http holoburn <mcp_url> --header "Authorization: Bearer <secret>"`. For Script keys it is a `curl -H "Authorization: Bearer <secret>" <origin>/api/library` example.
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
| `GET /api/drive/info` | `drive_info` | `?read_disc_id=false` skips the disc read (§12). |
| `GET /api/drive/disc-id` | `drive_info` | Only the disc ID read (§12). Read-only. |
| `POST /api/drive/{eject,close}` | **`drive_tray`** | `eject` needs the owner's approval as a request of kind `eject` (§10.3) until Test close has worked on this drive (`server.eject_needs_approval()`); a keyed REST `eject` is refused with 403 until then, and runs directly after. `close` needs none. Both are refused with the busy message while a drive job runs. |
| `GET /api/drive/tray-caps` | `drive_info` (`tray` field) | The full result is the web UI's. |
| `POST /api/drive/tray-test`, `POST /api/drive/tray-caps` | excluded: owner only | The tray tests and the "can't close" flag, for the web UI (a key gets 403). |
| `GET /api/bluray/carriers` | **`lookup(bluray_carriers)`** | |
| `GET /api/settings` | **`lookup(settings)`** | Safe allow-list only (§10.2.4). Never returns tokens or keys. |
| `POST /api/settings` | **`update_settings`** | Allow-list only. AI, HF and worker fields are not accepted. |
| `POST /api/settings/lr-pair` | **`preset(set_lr_pair)`** | |
| `POST /api/settings/simulation-ack` | excluded: owner only | The owner confirms once that the Simulation switch of 1.8.0 is gone (a key gets 403). |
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
| `GET /api/iso-cleanup` · `DELETE /api/iso-cleanup` | **`lookup(iso_cleanup)`** · **`delete(isos)`** | ISO cleanup (`app/iso_cleanup.py`): burned ISOs whose project can build them again. `delete(isos)` takes `include_unburned` and asks the user in a form that names the count and size. |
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
| `GET /holoburn-sketchfab.user.js`, `GET /api/library/userscript` | excluded | A browser userscript installer for humans. |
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
- **Queue and storage limits (M5.7).** Two owner settings, `max_queued_jobs` (default 4) and `max_iso_storage_gb` (default 50), both with 0 = no limit. `server.check_generation_limits(media_type)` refuses a new ISO build before a job or output folder is made: HTTP 429 when `max_queued_jobs` builds are already queued or running, HTTP 409 when the ISOs in the library, plus a size guess for each queued or running build (4.7 GB DVD, 25 GB BD-R, from the job's `media_type`), plus the new one would pass `max_iso_storage_gb`. Only `generate-hologram`, `generate-tilt`, `generate-test`, `generate-2d` and `generate-zoetrope` jobs count and are limited. Burns, calibration, AI jobs, depth jobs and Mixtape splices never are. The five generate endpoints call it, so REST, scripts and assistants share it. `_check_queue` in `mcp_server` calls it earlier for `generate_*`, `calibrate(diffraction_test)` and `project(regenerate)`, and `HTTPException.detail` is what the assistant reads (`isError: true`). The message names the limit, the current numbers and where to change it (Settings). `ai_generate` is not limited. `update_settings` cannot change either setting: the owner sets the limits. The owner switch `delete_iso_after_burn` (delete a burned ISO the project can rebuild, off by default) is readable in `lookup(settings)` and not writable either; a refused delete is logged in the burn job as `[iso] kept: <reason>`. The owner setting `iso_auto_clean` (`always` | `ask` | `never`, default `never`; readable, not writable) decides what a build over `max_iso_storage_gb` does: `always` deletes the ISOs of the oldest burned, rebuildable discs that make room, with no question; `ask` raises `server.IsoStorageFull` (409, body `{detail, iso_clean: {mode, need_bytes, free_bytes, items}}`), the app shows the list in a confirmation and calls `DELETE /api/iso-cleanup?ids=...` before building again, and an assistant's call is asked in the client's form by `mcp_server.with_iso_clean_ask` (wrapped around every `call_endpoint` and `check_queue`): approved, the ISOs go and the call runs once more; declined, unanswered or no form, nothing is deleted or built; `never` only refuses ("ISO storage is full ... Clean up ISO storage"). The limit itself is never changed by any of them. `job_status` and every job summary carry `queue_position` (1 = next to start, `null` unless the job is queued).
- **Destructive logging.** `call_tool` sets `actor.destructive = True` before running any tool with `destructive=True`. The exceptions are `burn_iso`, which manages its own flag, and a `delete` that failed validation.
- **Request id in Activity.** `call_tool` passes `request_id=result["request_id"]` to `activity.append` when the result dict has one, and only then (it stays backwards-compatible until package A lands).

#### 10.2.3 Changed existing tools

- **`import_asset_url` is renamed `import_asset`** and takes either `url` or `data_base64` plus `filename`. Its other arguments are `texture_url` / `texture_base64` plus `texture_filename`, `name`, `tags[]`, `notes`, `author` and `source_url`. The old name is dropped, because clients re-run `tools/list` and the server is stateless.
- **`generate_hologram`** gains every remaining form field:
  - booleans: `invert_depth`, `squeezed`, `cross_eyed`, `upright_bottom`, `mirror_copies`, `full_disc` (experimental), `fit_ring`, `swap`, `no_test`;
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
| `output` | **`action`** s enum: rename, apply_mixtape; **`id`**; `name` s; `in_place`, `include_guide` b; `volume_label` s≤32; `zone` s enum: outer, inner, both; `outer_max_mb`, `inner_max_mb` n | |
| `mixtape` | **`action`** s enum: config, add_from_library, add_file, update_file; `preset` s (default: the Settings `default_preset`); `enabled`, `include_guide` b; `volume_label` s; `zone` s enum: outer, inner, both; `outer_max_mb`, `inner_max_mb` n; `library_item_id`, `file_id`, `folder`, `name` s; `url` \| `data_base64` + `filename` | |
| `batch` | **`action`** s enum: create, select, update, count; `batch_id`, `name`, `code`, `notes`, `label` s; `total`, `burned_good`, `void_discs` i≥0; `in_drive`, `rewritable` b; `counter` s enum: add_good, add_void, add_calibration, add_bad, sub_good, sub_void | `select` needs `batch_id`. `count` needs `counter`. `reset` is deliberately absent: it goes through `delete(batch_reset)`. |
| `calibrate` | **`action`** s enum: make_random_iso, timing, geo, export_preset, diffraction_test; `speed` s≤8; `preset_name` s≤80; `sectors` i; `quadratic` b; `name`, `preset`, `bdr_band_mode` s | Returns a Job. `timing` and `geo` read a burned calibration disc. The description says so. |
| `update_settings` | Optional typed fields, all from the allow-list: `burn_engine`, `burn_speed`, `cal_burn_speed`, `burn_eject`, `show_all_presets`, `cal_timing_speed`, `cal_geo_speed`, `cal_preset_name`, `cal_quadratic`, `default_preset`, `default_patterns`, `default_off_mode`, `default_detail`, `default_distance`, `default_coverage`, `default_views`, `default_turn`, `default_no_test`, `disc_grid_mm`, `preview_quality`, `model_optimize_budget`, `depth_engine`, `ui_theme`, `ui_scheme` | Calls `post_settings` with only the fields given. Returns the allow-listed view. `burn_dummy` (the owner's "simulate burns by default") is readable through `lookup(settings)` but not writable. The allow-list is never extended to `hf_api_token`, any `ai_*` field (keys, endpoints, providers, models, the enable switch: a changed endpoint would send the stored key to another host), `render_worker_*`, assistants or backup. |
| `drive_tray` | **`action`** s enum: eject, close | `eject` uses the burn-request mechanism, not a plain form: it creates a request of `kind: "eject"` in the same store (no ISO; same 30-minute expiry, one use, 30 s limit and deny cooldown, counted per kind) and returns `{request_id, status: "pending", next_step}` to poll with `burn_request_status` (which then also returns `kind` and `result`). When the client can show forms, HoloBurn first asks "Eject the disc tray?" there (field title "Yes, eject the tray"): accept ejects, decline denies ("Not ejected: the user declined"), and a dismissed form, timeout or error leaves it pending for the owner. Otherwise the owner approves it in the HoloBurn modal (title "Eject the disc tray?", no Burn PIN, no disc needed, but an idle drive). It is refused up front, with no request, when a drive job is queued or running (`server.drive_busy_reason()`: "A burn is running (job <id>); the tray stays shut until it finishes.", the same text for close, plain eject, the test buttons and the approve step) and when there is no drive. The approve step checks the key, the busy state and `DRIVE_LOCK` again, and runs the eject with an actor that carries `approved_eject`; its `result` has a `tray` summary. **Approval is only needed until close is verified on this drive** (`tray_caps.close_verified`: Test close in the web UI saw the tray open before and not open after, and the owner has not ticked "This drive can't close its tray"). Then a keyed `drive_tray eject` and `POST /api/drive/eject` run directly, with no request. A failed Test close or the manual flag brings the approval back; the kernel's "Can close tray" alone does not count. Without it, keyed `POST /api/drive/eject` gets a 403 that points here. `close` needs no request. `drive_info` has a `tray` field: `eject` and `close` are `works` / `failed` (tested), `reported_yes` / `reported_no` (kernel only) or `unknown`; `close` is `marked_unable` under the manual flag; plus `close_unsupported_manual` and `eject_needs_approval`. Results are kept per drive model in `tray_caps.json`. The web UI and the auto-eject after a burn are unchanged. |
| `cancel_job` (D) | **`job_id`** s≤40 | The description warns that cancelling a running burn voids the disc. A REST key cannot cancel a running burn (403). |
| `delete` (D) | **`type`** s enum: asset, asset_depth, asset_profile, output, project, shader, preset, batch_entry, batch_reset, mixtape_file, mixtape_staging, isos; `id` s; `profile_id` s; `preset` s; **`confirm`** b | `confirm` must be exactly `true`. `id` is needed for every type except `batch_reset` and `mixtape_staging`. `asset_profile` also needs `profile_id`. `isos` needs no `id`: it deletes the ISOs `lookup(iso_cleanup)` lists as cleanable (optional `include_unburned`). Each type maps to exactly one endpoint from §10.1, and the endpoint decides whether built-in items can be deleted. Returns the endpoint result. |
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

> HoloBurn turns 3D models and images into holographic CD/DVD/BD-R disc images (ISOs) and burns them. Typical flow: list_library or import_asset -> optionally edit_asset / estimate_depth -> generate_hologram / generate_tilt / generate_art2d / generate_zoetrope (returns job_id) -> job_status until done -> view target=output_preview to check the disc layout -> burn_iso. Use lookup for settings, projects, shaders, batches and Mixtape, and view to see images. burn_iso is a dry run by default. With dry_run:false it only REQUESTS a burn: the owner must approve it in the HoloBurn window, and then it starts. Poll burn_request_status and never try to work around the approval. delete and cancel_job cannot be undone, and ai_generate spends the owner's paid AI credits: ask the user first. A finished burn is already in the batch log: after the user inspects the disc, find its entry with lookup what=batch and call log_batch_outcome with that entry_id.

### 10.3 Burn approval

#### 10.3.1 What changes

- **Eject approval follows the drive test (M5.9, owner decision 2026-12-15).** An assistant's tray eject needs approval only until Test close has worked on this drive (`eject_needs_approval()`, see the `drive_tray` row in §10.2.4). The busy refusal is not part of that: a burn or other drive job keeps the tray shut for everyone.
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
  - with any key, `dummy=false` and no `approved_burn`, or one whose `iso_id` differs from `item_id`: 403 "Real burns requested with a key need your approval: use burn_iso (MCP) or POST /api/burn-requests, then approve it in HoloBurn";
  - without a key (the web UI): unchanged.
- **Simulated (laser-off) burns stay free.** `simulate: true` over MCP, or `dummy=true` over REST, starts immediately and needs no approval. It writes nothing. "Dry run" over MCP (no drive access) is also free.

#### 10.3.2 State machine

States: `pending` → `starting` (transient, under lock), which ends in one of:

- `approved`: the burn job started, and `job_id` is set;
- back to `pending`, with `last_error` set: the endpoint refused (no disc, guardrail block, drive busy or format mismatch), so the human can fix it and click Approve again;
- `denied`.

Other transitions:

- `pending` → `denied`: the human clicked Deny, the key was revoked or set to Read Only, or the approve handler found the key revoked or the ISO changed or deleted. `deny_reason` is set.
- `pending` → `expired`: 30 min after creation (`BURN_REQUEST_TTL_S = 1800`).
- `pending` → `superseded`: the same key made a newer request.

Terminal states are `approved`, `denied`, `expired` and `superseded`.

Rules:

- **One pending request per key.** A new request supersedes that key's older pending one.
- **Rate limit.** A key can create at most one request per 30 s. Earlier attempts get a `ToolError` or a 429: "This key requested a burn 10 s ago (one request per 30 s). Wait 20 s and ask the user before requesting again; …". Refused attempts do not count and supersede nothing.
- **At most 5 pending requests in total.** A sixth gets a `ToolError` or a 429: "5 burn requests are already waiting for the owner".
- There is no per-drive limit (one drive). Approving a request while another burn runs gets "drive is busy", and the request stays pending.
- **ISO busy rule (any burn, UI or approved).** `POST /api/burn` and approve refuse (409; the request stays pending) while a queued or running job writes that ISO: a job whose `meta.iso`/`meta.iso_path` is the ISO's full path, whose `meta.output_dir` is its output folder (generators, Mixtape splices), or `calibrate-random` for the calibration ISO. `/api/burn` checks again right before `start_job`, after its drive probe. The other way round, an in-place `apply-mixtape` and `POST /api/calibrate/random` refuse (409) while a queued or running burn uses that ISO, and any `apply-mixtape` refuses while a job writes it; burn jobs store the full path in `meta.iso_path`. The dry run lists a writer job under `problems`. An in-place `apply-mixtape` works on `<name>.iso.part` and renames it over the ISO only after the splice and the xorriso check passed; before that the ISO and its JSON files are unchanged. The new JSON files wait next to it as `<name>.json.next` and are renamed right after the ISO. It refuses with 507 when the disk cannot hold a copy, and cancel is refused once the swap has begun. Startup deletes leftover `*.iso.part` files with their `.next` files; `.next` files without a `.part` mean the ISO was already swapped, so startup puts them in place.
- **Deny cooldown.** The same key and `iso_id` cannot re-request within 60 s of a deny ("The owner denied this burn 40 s ago; ask the user before requesting again").
- **Expiry is lazy.** Every store access (create, get, list, approve, deny) first expires overdue requests and logs each one. There is no timer task.
- **Storage is in memory** (`BurnRequestStore` in `assistants.py`, stdlib only, behind a `threading.Lock`). It keeps every pending request plus the newest 100 terminal ones, and drops terminal ones after 24 h. **A restart drops everything.** `burn_request_status` then says "not found (the Studio restarted or it expired); request again", the same as jobs today.
- **The request snapshots the ISO.** It stores `iso_id`, `iso_path`, `size_bytes`, `mtime`, `media_type`, the output name, the library item name, `speed`/`engine`/`eject_after` (defaults from Settings as today) and the agent's `note` (≤ 200 chars). It also stores the dry-run `problems[]` at request time. **Approval is immutable:** the human approves exactly these parameters.

**Approve handler** (`POST /api/assistants/burn-requests/{id}/approve`):

1. Under the lock: expire overdue requests, require `pending` (else 409 "Request is <status>"), then set `starting`.
2. Load the key record. If the key is revoked or gone, set `denied` ("key revoked") and return 409. If its scope is `read` now, set `denied` ("key is Read Only now") and return 409.
3. `_resolve_iso(iso_id)` must exist with the same size and mtime. Otherwise set `denied` ("ISO changed or deleted since the request") and return 409.
4. Set `current_actor` to `Actor(source=req.source, key=rec, approved_burn={request_id, iso_id, named_disc?})`, then `call_endpoint(srv.burn_iso, item_id=…, speed, engine, dummy=False, eject_after, force_override=False)`. Look up `srv.burn_iso` at call time, not at import, so tests can monkeypatch it. Reset the actor in `finally`. The job-start hook attributes the job to the key, so no duplicate `job:burn` UI entry is written.
   `named_disc` (blank or not, disc serial, slot of a rewritable batch) is what the drive held at the request; `burn_iso` compares it with its own probe and refuses (409, back to pending) when the disc changed. It is left out when the request had problems.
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
- `disc` s≤40: on a rewritable batch, which of its discs the burn goes onto (`2` or `ONYX-5·2`). Without it the disc in the drive is recognised by its disc ID, else the batch's preselected disc is used (a never-used one, else the one with the oldest content). The dry run's `would_burn.disc` and the burn's result (`disc: {id, no, how}`; how is chosen, detected or default) say which. A write-once batch refuses `disc`. The approval prompt shows a `Disc:` line;
- `note` s≤200, which is shown to the human in the approval prompt.

`confirm` is removed. Old clients get "unknown argument 'confirm'", which tells them clearly what to change.

Its results:

- **Dry run:** as today, minus `key_may_burn`, plus `approval_required: !simulate`. `next_step` reads: "Show this to the user. To burn, call burn_iso with dry_run:false; the owner then approves it in HoloBurn".
- **`dry_run:false`, `simulate:true`:** the burn starts at once and returns a Job.
- **`dry_run:false`, real burn:** creates the request and returns `{request_id, status: "pending", expires_at, expires_in_s, problems, next_step}`. `next_step` reads: "Ask the user to approve the burn in HoloBurn (a prompt appears at the top of the window). Poll burn_request_status every 15-30 s".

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
- **Modal `#br-modal`** (follow DESIGN.md "Safety and Confirmations" for physical disc writes):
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

- `POST /api/assistants` accepts `agent` ∈ `claude_code | codex | cursor | vscode | antigravity | other`, default `claude_code`. The retired id `gemini_cli` is accepted as an alias of `antigravity`. It only applies to `type: "mcp"`, and an unknown value gets a 400. **The agent is not stored on the key.** It is presentation only, so the KeyStore does not change.
- The 201 response adds:
  - `setup`: the block for the chosen agent;
  - `setups`: all six MCP blocks, so the user can switch agents in the shown-once panel without a new key. Script keys get one `curl` block.
  - `setup_command` stays as it is today (the Claude Code command for MCP, `curl` for REST), for backwards compatibility and the existing test.
- `SetupBlock`:

  ```json
  {"agent": "cursor", "label": "Cursor", "kind": "command|file|info", "language": "shell|json|toml|text",
   "path": "~/.cursor/mcp.json" | null, "text": "<snippet with URL and secret filled in>",
   "notes": ["Merge the holoburn entry into mcpServers if the file already exists."], "docs_url": "https://…" | null}
  ```

  - `command`: one shell command to run.
  - `file`: content to put in or merge into `path`.
  - `info`: values to type into an agent's settings screen.
- **Rendering:**
  - Templates are plain strings with the tokens `{{URL}}`, `{{SECRET}}` and `{{SERVER}}` (`holoburn`), filled with `str.replace`. Do not use `str.format`, because it clashes with JSON braces.
  - The secret alphabet (`[A-Za-z0-9_-]`) is safe in shell double quotes, JSON and TOML.
  - **`mcp_url` must match `^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?/mcp$`.** It comes from `Host` and `X-Forwarded-*`, so a crafted header could otherwise inject shell syntax into a command the owner pastes. If it does not match, every block becomes `kind: "info"` with the note "Set HOLOBURN_PUBLIC_URL to this Studio's https URL to get a ready-made command", and the secret is still shown.
- **Templates.** Researched 2026-12-13 against each agent's official docs. All six support streamable HTTP with a static header natively (no `mcp-remote` fallback needed).

  | agent | kind (expected) | language | path | text |
  |---|---|---|---|---|
  | `claude_code` | command | shell | — | `claude mcp add --transport http {{SERVER}} {{URL}} --header "Authorization: Bearer {{SECRET}}"` (unchanged) |
  | `codex` | file | toml | `~/.codex/config.toml` | `[mcp_servers.{{SERVER}}]\nurl = "{{URL}}"\nhttp_headers = { "Authorization" = "Bearer {{SECRET}}" }`. Notes: "`codex mcp add` has no header flag, so edit the file." and "To keep the key out of the file, use `bearer_token_env_var = \"HOLOBURN_KEY\"` and `export HOLOBURN_KEY=…` instead." Docs: https://developers.openai.com/codex/mcp |
  | `cursor` | file | json | `~/.cursor/mcp.json` | `{"mcpServers": {"{{SERVER}}": {"url": "{{URL}}", "headers": {"Authorization": "Bearer {{SECRET}}"}}}}` (pretty-printed). Note: "Use `.cursor/mcp.json` for one project. Merge into `mcpServers` if the file exists." Docs: https://cursor.com/docs/context/mcp |
  | `vscode` | file | json | `.vscode/mcp.json` | `{"servers": {"{{SERVER}}": {"type": "http", "url": "{{URL}}", "headers": {"Authorization": "Bearer {{SECRET}}"}}}}` (pretty-printed). Note: "Or run *MCP: Open User Configuration* to add it for all workspaces. Merge into `servers` if the file exists." Docs: https://code.visualstudio.com/docs/copilot/customization/mcp-servers |
  | `antigravity` | command | shell | — | `agy mcp add -H "Authorization: Bearer {{SECRET}}" {{SERVER}} {{URL}}` (label "Antigravity (agy)"; flags go before the name). Note: "Or add it by hand in `~/.gemini/config/mcp_config.json` using `serverUrl` instead of `url`." Docs: https://antigravity.google/docs/mcp |
  | `other` | info | text | — | `MCP URL: {{URL}}\nTransport: Streamable HTTP (POST only, JSON responses, no SSE, no session)\nHeader: Authorization: Bearer {{SECRET}}`, with the note "Follow your agent's guide for adding a remote HTTP MCP server with a custom header." |

**UI** (`#ak-modal`):

- **Form:**
  - An **Agent** dropdown `#ak-agent` with the six labels "Claude Code", "Codex", "Cursor", "VS Code", "Antigravity (agy)" and "Other". It uses the custom select styling from DESIGN.md ("Inputs and fields").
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

**Image.** `ghcr.io/tymec/holoburn-worker`, built from `Dockerfile.worker`, linux/amd64 only (the CLIs are published `-r linux-x64`). It gets the same tags as the Studio image: `{{version}}`, `{{major}}.{{minor}}`, and `latest` on non-prerelease tags. Pushes to `main` that change the worker also publish `edge` (`.github/workflows/worker-edge.yml`).

**`release.yml`:**

- Add a `worker-release` job in parallel with `docker-release`. It uses the same checkout, buildx and login steps, then:
  - `docker/metadata-action` with `images: ghcr.io/${{ github.repository }}-worker`, which the action lowercases;
  - the same `tags:` block;
  - `labels` adding `org.opencontainers.image.title=holoburn-worker`;
  - `docker/build-push-action` with `file: Dockerfile.worker`, `platforms: linux/amd64`, `cache-from: type=gha,scope=worker` and `cache-to: type=gha,mode=max,scope=worker`. The separate scope keeps the two images from evicting each other's cache.
- `github-release` gets `needs: [docker-release, worker-release]` and appends `docker pull ghcr.io/<repo>-worker:<tag>` to the notes.
- **One-time manual step for the owner:** GHCR creates new user-owned packages as **private**. After the first release, open GitHub → Packages → `holoburn-worker` → Package settings, and set visibility to **Public**. Check it with an anonymous `docker pull`.

**Studio side** (`render_worker.py`):

- **New `GET /api/render-worker/setup?name=desktop`**, UI only. `/api/render-worker` is added to `KEYED_DENY_PREFIXES`. That also closes an existing gap: today a Script key can rewrite the worker URL.
- The image repo comes from `HOLOBURN_WORKER_IMAGE`, default `ghcr.io/tymec/holoburn-worker`.
- The tag comes from `HOLOBURN_WORKER_TAG`, defaulting to `<major>.<minor>` of `app.version`. That gets patch updates while keeping the Studio↔worker protocol in step.
- `name` must match `^[A-Za-z0-9._-]{1,40}$`, default `desktop`.
- The host port is the port of the saved worker URL, or else 8766. The container port is always 8766.
- The response:

  ```json
  {"image": "ghcr.io/tymec/holoburn-worker:1.1", "token_set": true, "port": 8766, "name": "desktop",
   "docker_run": "…", "compose": "…", "notes": ["…"]}
  ```

- With no token saved: `token_set: false`, and the snippets contain the placeholder `PASTE_TOKEN`. It is shorter than the worker's 16-character minimum, so a pasted snippet fails to start instead of running with a known token, and it has no shell metacharacters. The UI then points the user to "Generate token".
- Every call is logged as `source: "ui"`, `tool: "render_worker.setup_viewed"`. The response contains the full token, consistent with `/api/settings` under the threat model in §1.

**The snippets** (values are quoted: `shlex.quote` in `docker run`, JSON-style double quotes in compose with `$` doubled so Compose does not interpolate; a hex token and a plain image name come out exactly as below):

```
docker run -d --name holoburn-worker --restart unless-stopped -p {PORT}:8766 -e HOLOBURN_WORKER_TOKEN={TOKEN} -e HOLOBURN_WORKER_NAME={NAME} {IMAGE}
```

The command is one line, so it works unchanged in bash, zsh, PowerShell and cmd.

```yaml
services:
  holoburn-worker:
    image: "{IMAGE}"
    container_name: holoburn-worker
    restart: unless-stopped
    ports:
      - "{PORT}:8766"
    environment:
      HOLOBURN_WORKER_TOKEN: "{TOKEN}"
      HOLOBURN_WORKER_NAME: "{NAME}"
      # Optional upload caps (MB):
      # HOLOBURN_WORKER_MAX_FILE_MB: "2048"
      # HOLOBURN_WORKER_MAX_TOTAL_MB: "4096"
```

`notes`:

- "Run it on a trusted LAN or VPN only (plain HTTP)."
- "x86-64 only: on Apple Silicon or ARM it runs slowly under emulation."
- "Update: `docker pull {IMAGE}` and recreate (`docker compose pull && docker compose up -d`)."
- "Then set the worker URL to `http://<this PC's IP>:{PORT}` and press Test connection."

`HOLOBURN_WORKER_PORT`, `HOST`, `DIR` and `TOKEN_FILE` are left out on purpose. Defaults inside the container are fine, and a named volume for the work dir would be root-owned while the image runs as `worker`.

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
- **Residual risk (unchanged class):** the UI has no login. An agent that also has shell access to the LAN could call `/api/burn` or `…/approve` anonymously. Approval protects against a *cooperative* agent acting on its own, which is the stated goal. It is not a security boundary while the UI is open. Proxy auth (§1) is still the recommendation. The optional Burn PIN (§10.7.2) stops that agent too, as long as it cannot write to the data folder or run docker commands.

### 10.7 Site password and Burn PIN (M5.2), and other extras

Both are optional, independent and off by default. With neither set, only changes sent by pages of other websites are refused (see 10.7.1). Code: `app/site_auth.py`, `app/static/login.html`. Tests: `tests/test_site_auth.py`.

#### 10.7.1 Site password

- **Gate.** `SiteAuthMiddleware` is the outermost middleware and refuses by default, so a new route is covered without doing anything. A request passes with a live session, with a valid Script key on `/api/*`, or with a valid assistant key on `/mcp`. Key restrictions (§4) stay as they are.
- **Public routes:** `GET /login`, `POST /api/site-auth/login`, `GET /healthz` (returns only `{"ok": true}`). Nothing else, static files included.
- **Refusals.** A page opened in a browser is redirected to `/login?next=…` (same-site paths only). Everything else gets a 401 with `X-HoloBurn-Auth: login`. WebSockets are closed. A running log stream is cut when its session ends.
- **Key test.** The gate and `KeyedRestMiddleware` use the same `bearer_header()`, so a request admitted for its key is never handled as a UI call.
- **Sessions.** A random token in a cookie: HttpOnly, SameSite=Lax, and over https also `Secure` with the `__Host-` prefix. Only its sha256 is stored. A session lasts 30 days, with at most 50 at a time, and survives a restart. Setting, changing or removing the password ends all other sessions.
- **CSRF.** Requests that change something on a session, and all changes under `/api/site-auth`, must come from the same origin (`Sec-Fetch-Site`, else `Origin` against `Host`, `X-Forwarded-Host` or `HOLOBURN_PUBLIC_URL`).
- **GETs that do something.** `/api/drive/info`, `/api/drive/disc-id`, `/api/render-worker/setup` and `/api/backup/download` are refused for a page on another site (`Sec-Fetch-Site`), with or without a password. Browsers send that header only over https and on localhost, so `retry` on `drive/info` and the worker setup also need the header `X-HoloBurn-UI` when it is missing.
- **Host names.** Without a site password, a request without a valid key must use a name of this server in `Host` and `X-Forwarded-Host` (`_own_host`), against DNS rebinding. `/healthz` is exempt.
- **Headers on every answer:** `frame-ancestors` (`HOLOBURN_FRAME_ANCESTORS`, default none), `X-Frame-Options: DENY` when no parent is allowed, and `nosniff`.
- **Body limit.** `/api/site-auth*` takes at most 8 KB.
- **Other callers.** The Sketchfab userscript sends a Script key, which it asks for once and keeps in the userscript manager's storage. The render worker is only ever called by HoloBurn, so it needs no exception.
- **Without a site password** a change (any method but GET, HEAD and OPTIONS) that a browser sends from another website is refused with 403 too, by `Origin` and `Sec-Fetch-Site`. Requests without these headers, requests with a valid key and `/mcp` (it has its own check) pass. The Sketchfab userscript may post to `/api/library/import` and `/api/library/import-url` only: it sends `X-HoloBurn-Userscript`, which a page cannot add without a CORS preflight that HoloBurn never grants. Script versions before 1.4.1 are recognised by their `Origin` (sketchfab.com or a browser extension).

#### 10.7.2 Burn PIN

- 4 to 12 digits, without trivial ones such as 1234 or 0000.
- **Where it is checked.** Every real burn goes through `POST /api/burn`, which calls `guard_real_burn`. The approve route checks `pin` before the request leaves `pending`. `approve_burn` refuses again if no PIN was checked. Simulated burns need no PIN.
- **Forms in the agent.** With a PIN set, `burn_iso` offers no confirmation form, and an already open form cannot approve. The request waits for HoloBurn instead. A PIN never goes through an agent.
- **`pin_all_burns`** ("PIN for Every Burn") is on when a PIN is set. With it off and no site password, a caller without a key cannot be told apart from the UI, so it could burn without the PIN. Settings says so.
- Changing or removing the PIN, and changing `pin_all_burns`, needs the current PIN. Keys cannot reach `/api/site-auth` at all (403).

#### 10.7.3 Storage, limits and recovery

- **`DATA_DIR/site_auth.json`**, mode 0600: scrypt hashes (N=2^15, r=8, p=3, random salt), session hashes and the key that signs device cookies. It is separate from `settings.json`, so settings responses, backups and bundles do not contain it. If the file cannot be read, every request without a key is refused and no real burn starts.
- **Wrong attempts.** Each client address gets 5 free tries, then waits 30 s, doubling up to 15 minutes (password) or 1 hour (PIN). All unknown browsers together get 100 tries per hour (password) or 30 per 6 hours (PIN). A browser that entered the current secret before carries a signed device cookie (it ends when that secret changes) and has its own count, so a stranger cannot lock the owner out of it. The counts are in memory and start again with a restart.
- **Recovery from the host.** Create an empty `reset-site-password` or `reset-burn-pin` in the data folder and restart. HoloBurn clears that secret at startup and deletes the file. If `site_auth.json` is damaged, delete it and restart, which clears both.
- **Activity log.** Logins, wrong attempts, changes and resets are recorded without the secret. The activity redaction also covers `pin`.
- **What it does not stop.** Anyone who can write to the data folder, run docker commands on the host or use a browser that is logged in. A short PIN can also be guessed from a copy of `site_auth.json`.

#### 10.7.4 Other extras (owner to decide; not specified in detail)

> M4.6 (§11) specifies worker discovery, resources and prompts, read-only scope, the server-side hologram render and the pinned commit. The Activity requests inbox stays deferred.

- **Worker auto-discovery.** The worker announces itself via mDNS (`_holoburn-worker._tcp`) or a UDP broadcast. Settings would list the workers it finds and fill in the URL. The token still has to be pasted.
- **MCP resources and prompts.** These would expose library items, outputs and previews as `resources` (with `resources/read` returning blobs, which saves base64 in tool results), plus `prompts` such as "make a hologram from this image" or "calibrate a new spindle".
- **Per-key read-only scope.** A key flag `scope: "read" | "full"`. Read keys see only the 9 read-only tools, and keyed REST is limited to GET.
- **Activity approve/deny inbox.** A "Requests" tab in the Activity modal listing pending and recent requests with inline Approve and Deny. It would reuse the same endpoints and modal.
- **Server-side hologram simulation render** for `view`, so that agents can see the "Physical LED" look.
- **Pin the HoloStudio3D commit** in both Dockerfiles (`ARG HOLOSTUDIO3D_REF`). Today `git clone --depth 1` of HEAD makes the images non-reproducible.

### 10.8 Test plan

Tests run locally in Docker with the app image, **never on the production server**. One-time setup: build a test image on top of the local app image.

```bash
docker build -t holoburn-local .                       # if not built yet
printf 'FROM holoburn-local\nRUN pip install --no-cache-dir pytest httpx\n' | docker build -t holoburn-test -
docker run --rm -v "$PWD":/w -w /w -e HOLOBURN_DATA_DIR=/tmp/hd-test holoburn-test \
  python -m pytest -q -p no:cacheprovider tests/
```

- `-p no:cacheprovider` avoids the root-owned `.pytest_cache` that earlier runs left behind.
- The tests put `/w/app` on `sys.path`, so they run the mounted code, not the image's copy.
- The container has no `/dev/sr0`. A real burn therefore stops at "not available", which is the expected result.
- Tests that need a successful burn monkeypatch `server.burn_iso` or `server.start_job`.

Manual checks after merge:

- **Playwright**, light and dark themes, at 1080 px and 800 px:
  - the key dialog for each of the six agents;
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
  - `setups` has exactly the six agents, in order, for MCP, and one `curl` block for REST;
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
  - after `POST /api/render-worker/config {token}`, both snippets contain the full token, the image `ghcr.io/tymec/holoburn-worker:<major.minor>` (and honour `HOLOBURN_WORKER_IMAGE` and `HOLOBURN_WORKER_TAG` via monkeypatched env), and the port from the saved URL;
  - `docker_run` is a single line;
  - the compose text parses as YAML if PyYAML is present, and otherwise passes structural string checks;
  - a bad `name` → 400;
  - a keyed (Script) request to any `/api/render-worker/*` → 403;
  - Activity has a `render_worker.setup_viewed` entry.
- **Workflow checks:** `docker run --rm -v "$PWD":/repo -w /repo rhysd/actionlint:latest` passes. Running `docker build -f Dockerfile.worker .` locally still works.
- **After the first tagged release**, the owner sets the package to public, and an anonymous `docker pull` succeeds.

---

## 11. M4.6: confirmation forms, resources and prompts, read-only keys, worker discovery, disc render, pinned CLI

The owner approved these goals, and the decisions in this section are final unless marked "default, owner may override":

1. **Burn confirmation inside the agent.** When the client supports MCP elicitation, `burn_iso` asks the user in a form and starts the burn on an explicit yes. Otherwise the §10.3 Studio approval is unchanged.
2. **MCP resources and prompts.**
3. **Read-only keys** (`scope: "read" | "full"`).
4. **Render worker discovery** on the LAN. The manual URL and token flow stays, and discovery never trusts a worker by itself.
5. **Server-side "Physical LED" render** for `view`.
6. **Pinned HoloStudio3D commit** in both images.

Out of scope (owner): the Activity "Requests" tab (stays in §10.7) and the Burn PIN (built later in M5.2, §10.7.2).

Constraints for the whole section (§10 constraints still apply):

- The container has 1.5 GiB of RAM. Do not raise its CPU count (it crashed the LXC once). Heavy work goes to the PC worker.
- There is one uvicorn worker process.
- **No new background tasks.** Every wait lives inside an open HTTP request, and every sweep is lazy.
- **No new runtime dependencies in the Studio image.** That means no `mcp` SDK, no zeroconf and no httpx at runtime.

### 11.1 Transport: sessions and a POST upgraded to SSE

**What `/mcp` does today** (code at `f00d751`):

- **POST only.** A POST carries one JSON-RPC message, or a batch for 2025-03-26 clients. The reply is always `application/json` (`JSONResponse`). `GET` and `DELETE` return 405.
- **Client responses are dropped.** `handle_message` returns `None` for any message without `method` ("we never send requests"), and the route answers 202.
- **No `Mcp-Session-Id`.** The `initialize` params are thrown away, so at `tools/call` time the server cannot know whether the client declared `elicitation`.
- The body is read completely before dispatch. `current_actor` and `current_origin` are set around `handle_message` and reset right after it.

**What elicitation needs:**

1. memory of each connection's capabilities, which means sessions;
2. a way to send a server→client request in the middle of a `tools/call`, which means the POST response becomes `text/event-stream`;
3. a way to hand the client's answer (a separate POST) to the waiting tool, which means a correlation table.

#### 11.1.1 Sessions (new `app/mcp_session.py`, stdlib only)

- **Creating a session.** A single (non-batch) `initialize` creates a session. Its response carries the header `Mcp-Session-Id: <secrets.token_urlsafe(32)>` (visible ASCII, as the spec requires).
- **Record:** `{id, key_id, protocol_version, elicitation: bool, client_name ≤80, client_version ≤40, created, seen, calls: {rpc id → CallContext}, pending: {elicitation id → Future}}`. Only the derived `elicitation` flag is kept, not the client's raw capabilities object.
- **The `elicitation` flag** is true when all of these hold:
  - the negotiated version is `2025-06-18` or `2025-11-25`;
  - `capabilities.elicitation` is an object;
  - that object is empty, or has a `form` key. In 2025-11-25 `{}` means form mode, and `{"url": {}}` alone means no form support.
- **Lookup.** On every POST the route reads `Mcp-Session-Id` and calls `sessions.get(sid, key_id)`, which also refreshes `seen`. A session belongs to the key that created it.
  - **An unknown or expired id, or a session of another key, gets 404** with JSON-RPC error `-32001` "Session not found", as the MCP transport spec says. The client then initializes again. An `initialize` that carries an old id is served. Why not serve it statelessly (the first design): after a restart the client kept its old id and never got a form again until it reconnected by hand.
  - Clients that never send the header work exactly as today.
- **Limits:**

  | Constant | Value | What it does |
  |---|---|---|
  | `MCP_SESSION_IDLE_S` | 1800 | A lazy sweep on each `/mcp` request drops sessions idle for 30 min. |
  | `MCP_SESSION_MAX` | 100 | Least-recently-used eviction. A session with an open elicitation is never evicted. |
  | `MCP_SESSION_MAX_PER_KEY` | 10 | The key's oldest session is evicted. |

  A session is about 1 KB, so 100 KB at most.
- **`DELETE /mcp`** with a valid key and a known session of that key drops the session and returns 204. Any open elicitation in it resolves as "client gone". Without the header it still returns 405. **`GET /mcp`** stays 405: we only send requests on POST streams, and the spec allows 405.
- **Revocation.** Every POST authenticates the key first, so a revoked key's sessions are dead. The revoke route also calls `sessions.drop_key(id)` as hygiene. Revoking a key, or setting it to Read Only, first denies its pending burn and eject requests.

#### 11.1.2 Lazy SSE upgrade

A POST is **upgradeable** only when all of these hold:

- it is a single message (not a batch);
- `method == "tools/call"`;
- it has a session with `elicitation`;
- its `Accept` header contains `text/event-stream`;
- it held no big-body slot (body ≤ `MCP_BIG_BODY`).

Every other POST behaves exactly as today. For an upgradeable POST, the route does this:

1. **Set up the call.** Build `CallContext{session, rpc_id, progress_token, outbox: asyncio.Queue(maxsize=8), gone: asyncio.Event}`. `progress_token` is `params._meta.progressToken` when it is a string or an integer. Set the new `current_call` contextvar next to `current_actor` and `current_origin`, and register the context as `session.calls[rpc_id]`.
2. **Start the handler.** Run `task = asyncio.create_task(ctx.mcp.handle_message(body, actor))`. The task copies the contextvars. The route then resets its own tokens, and the task keeps its copy.
3. **Wait for whichever comes first,** the task finishing or the first outbox message:
   - **The task finishes first:** return `JSONResponse(reply)`, exactly as today. Dry runs, simulated burns and calls that never ask anything stay plain JSON.
   - **An outbox message comes first:** return `StreamingResponse(gen, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})`. These are the same headers as `/api/jobs/{id}/stream`, so NPM/nginx does not buffer the stream.
4. **What `gen` sends:**
   - each outbox message as `event: message\ndata: <one-line JSON>\n\n`. There is no `id:` field, so the stream is not resumable;
   - while waiting, every `SSE_KEEPALIVE_S = 15` s: if the call carried a progress token, `notifications/progress {progressToken, progress: <seconds waited>, message: "Waiting for the user's answer"}`. That resets client-side request timeouts on clients that reset them on progress. Otherwise it sends the comment `: keepalive\n\n`, which keeps NPM's default 60 s `proxy_read_timeout` from cutting the stream;
   - finally the JSON-RPC reply as the last event, and then the stream ends.
5. **`gen`'s `finally`** runs when the client disconnects or the call is done. If the task is still running:
   - set `call.gone`, so an `elicit()` waiting in this call raises `ElicitClientGone`;
   - attach a done-callback that retrieves the task's exception, so nothing logs "exception was never retrieved";
   - **never cancel the task.** It must finish its bookkeeping: hand the burn request to the Studio and write the Activity entry.

   Then remove `session.calls[rpc_id]`.
6. **Disconnect detection.** Starlette stops the generator when the client goes. At worst the next keepalive write fails, within 15 s.
   - `server.py`'s `_revalidate_static` is a `BaseHTTPMiddleware` and wraps every response, `/mcp` streams included. The live-server test (§11.9 A) must show that a disconnect is noticed within one keepalive.
   - If it is not, A turns that middleware into a pure ASGI middleware with the same behaviour. That is the only `server.py` change A may make.

#### 11.1.3 Server→client request and the client's answer

**`async def elicit(message, schema, *, timeout_s=ELICIT_TIMEOUT_S) -> ElicitResult`** (in `mcp_session.py`):

- **It raises `ElicitUnavailable` when:**
  - there is no `current_call`;
  - the session lacks `elicitation`;
  - this key already has an elicitation open, in any session;
  - `ELICIT_MAX_OPEN = 4` elicitations are open server-wide.
- **The request it sends:** `{"jsonrpc": "2.0", "id": "el_<token_hex(8)>", "method": "elicitation/create", "params": {"message": …, "requestedSchema": …}}`. It adds `"mode": "form"` only when the session negotiated `2025-11-25`. The future goes into `session.pending[id]` and the message into the outbox, which is what triggers the upgrade.
- **What it waits for,** whichever comes first:
  - **The client answers:** it returns `ElicitResult(action, content)`. An `action` outside accept/decline/cancel, or a `content` over 4 KB of JSON or not an object, counts as `cancel`.
  - **The client returns a JSON-RPC error:** it raises `ElicitError(code, message)`.
  - **The timeout passes:** it puts `notifications/cancelled {requestId, reason: "No answer within 10 minutes"}` in the outbox (so the client closes the form) and raises `ElicitTimeout`.
  - **`call.gone` is set:** it raises `ElicitClientGone`.

  It always removes `session.pending[id]` in `finally`.

**The client's answer:**

- **Routing.** A POST with no `method`, an `id`, and a `result` or an `error` goes to `sessions.resolve(session, msg)`. It sets the future only when the session exists, `msg.id` is in `session.pending`, and the future is not done yet.
- The route **always answers 202**. Unknown or late answers are dropped and not logged. Session lookup is bound to the key, so one key can never answer another key's form.
- Answers inside a 2025-03-26 batch are routed too, but a batch never upgrades.

**`notifications/cancelled` from the client:** when its `params.requestId` matches a `session.calls` entry, set `call.gone`. The user abandoned the tool call, so an open form counts as no answer.

**Constants:**

| Constant | Value |
|---|---|
| `ELICIT_TIMEOUT_S` | 600 (**default, owner may override**) |
| `SSE_KEEPALIVE_S` | 15 |
| `ELICIT_MAX_OPEN` | 4 |

**Single process.** Futures and sessions live in the one uvicorn worker's event loop. The client's answer arrives on another connection and is served by the same loop. With more than one worker, the answer could land in another process; the form then times out and the burn falls back to the Studio. That is safe, but it is still unsupported.

**Memory.** An open elicitation holds one HTTP connection, one task, one future and at most 8 queued messages: under 50 KB each, with at most 4 open.

#### 11.1.4 Protocol versions

- The supported versions do not change: `2025-11-25`, `2025-06-18` and `2025-03-26`. Elicitation is used only for sessions that negotiated `2025-06-18` or `2025-11-25`. A 2025-03-26 session never gets a form.
- **2025-06-18 shape:**
  - params `{message: string, requestedSchema: {type: "object", properties: {<name>: <primitive>}, required?: [...]}}`. Primitives are string, number, integer, boolean or enum, flat, with no nesting;
  - result `{action: "accept" | "decline" | "cancel", content?: {...}}`, where `content` is present only with `accept`.
- **2025-11-25:** the same form shape plus the optional `mode: "form"`. URL mode is never used.
- **Our form is always one required choice with one option and no default:**

  ```json
  {"type": "object",
   "properties": {"confirm": {"type": "string", "title": "<per tool>", "description": "<per tool>",
                              "enum": ["approve"], "enumNames": ["<title>"]}},
   "required": ["confirm"]}
  ```

  - Why not a checkbox: T3 Code shows a form only when it can fill every required field with an option named like "approve" or "accept". It answers `cancel` to a required boolean at once, without showing anything.
  - Why no default: a client that accepts forms by itself cannot pick the option.
  - Every message carries a unique reference (the burn request id, or `Ref <hex>`), so a client's "always allow" cannot answer a later form.
- **Confirmed** means exactly `action == "accept"` and `content.confirm == "approve"`. An accept without it counts as a decline.

### 11.2 Burn confirmation by elicitation

#### 11.2.1 Flow (`burn_iso` with `dry_run: false` and `simulate: false`)

1. `request_burn` runs exactly as today: rate limit, at most 5 pending, deny cooldown and the ISO snapshot. **The snapshot is taken before asking, and the form shows the snapshot.** The approve step still re-checks size and mtime.
2. **When the form is used:** `can_elicit()` is true (§11.1.3: an upgradeable call, a session with `elicitation`, and no other open form for this key) **and** the dry-run `problems` list is empty. The request is then created with `awaiting_agent: true`.
3. **Otherwise** the result is today's §10.3 pending result.
   - When `problems` is not empty, `next_step` reads: "Fix: <problems>. Then call burn_iso again to confirm here, or approve it in HoloBurn".
   - Why the Studio handles problems: a yes in the form could not start the burn anyway, and the Studio modal has the live drive check.
4. `await elicit(message, schema)` with the message from §11.2.3.
5. Outcomes:

| Outcome | Request | `burn_iso` result | Activity |
|---|---|---|---|
| accept, `confirm: "approve"` | `begin_approve`, then `approve_burn(via="elicitation", source="mcp")`: `approved` with a job, or back to `pending` with `last_error` (for example, the disc was removed) | `{request_id, status: "approved", job: Job, decided_via: "elicitation"}`. When the endpoint refused: `{request_id, status: "pending", last_error, next_step: "Fix it, then approve in HoloBurn"}`, and the request is now visible in the Studio. | `burn_request.approve`, `source: "mcp"`, `via: "elicitation"`, `destructive: true` on success |
| decline, or accept without `confirm` | `deny(reason="Declined in the agent", via="elicitation")`. The 60 s deny cooldown applies. | `isError`: "Not burned: the user declined. The request is denied; do not request this burn again unless the user asks." | `burn_request.deny`, `source: "mcp"`, `via: "elicitation"` |
| cancel (no decision; some clients send it at once) | `release_to_studio(id)`, no deny and no cooldown | §10.3 pending result plus `confirmation: "dismissed"`. `next_step`: "The confirmation was dismissed in the agent. Nothing is burned unless the owner approves it in HoloBurn; poll burn_request_status". | only the `burn_iso` entry with `request_id` |
| timeout, client gone, `ElicitError`, or `ElicitUnavailable` after the request was created | `release_to_studio(id)`: a normal pending request with the usual TTL | §10.3 pending result plus `confirmation: "no_answer"`. `next_step`: "No answer in the agent. The owner can still approve it in HoloBurn; poll burn_request_status". | only the `burn_iso` entry with `request_id` |
| the request is no longer `pending` when the answer arrives (Studio approve or deny, expired, superseded) | unchanged | the request's current state, with `job` if the Studio started it | none extra |

**Rules for both channels:**

- **Race-safe.** The Studio approve and the form both go through `begin_approve`, which only one of them can win.
- **The `burn_iso` Activity entry stays non-destructive.** It carries `request_id`, plus `job_id` when the burn started. The destructive entry is `burn_request.approve`, the same shape as a Studio approval, so "Destructive only" still shows exactly one row per real burn.
- **No second request while a form is open.** A second `burn_iso dry_run:false` from a key that has a burn form open gets the `ToolError` "A burn confirmation is already open in your client; answer it first". It creates no request and supersedes nothing.

#### 11.2.2 Store, approve and Activity changes

**`BurnRequestStore`** (in `assistants.py`):

- `create(..., awaiting_agent: bool = False)`.
- New fields:
  - `awaiting_agent` (bool);
  - `decided_via`: `"studio" | "elicitation" | null`. Expiry leaves it null, because its Activity source is already `system`.

  Both go into `_BURN_PUBLIC_FIELDS`.
- `release_to_studio(id)` sets `awaiting_agent: false` if the request is still pending. It is idempotent.
- `list(status="pending")` and `pending_count()` **skip** requests with `awaiting_agent`, so the pill, toast and modal stay quiet while the user answers in the agent. `status=all` includes them. They still count toward the global limit of 5 pending.
- `deny(id, reason, via="studio")`, `finish_approved(id, job_id, via="studio")` and `finish_denied(id, reason, via="studio")` record `decided_via`.

**Approve refactor** (in `assistants_api.py`):

- Today's closure `_approve`, together with `_drive_job_active`, `_wait_for_drive_probe` and the "never leave `starting`" guard, moves to module level as `async def approve_burn(srv, ctx, req, *, via, source) -> tuple[int, dict]`. It returns `(200, {request, job})` or `(409, {detail, request})`.
- The Studio route calls `approve_burn(..., via="studio", source="ui")`.
- `install_assistants` sets `ctx.approve_burn = functools.partial(approve_burn, srv, ctx)`. `mcp_burn.py` reaches it through `ctx`, which avoids an import cycle, because `assistants_api` imports `mcp_burn`.
- The approve Activity entry keeps its §10.3.5 shape. `args` gains `via`, and `source` is the given `source`.

**Activity:**

- `ActivityLog.append(..., via: Optional[str] = None)` is stored only when set, like `request_id`.
- Activity rows (UI, `app.js`) append " · confirmed in the agent" when `entry.via == "elicitation"`. This is the only UI change in package A.

#### 11.2.3 Burn form

**Message** (plain text, newlines allowed, ≤ 1000 chars). It is built only from the snapshot, the dry run and `get_batch`. Control characters other than `\n` are stripped. **The agent's note comes last and is labelled unverified**, so it cannot pose as the Studio's own text:

```
Burn "<iso_name>" to the disc in the drive now?
Output: <output_name> · Asset: <library_item_name or "-">
ISO: <MEDIA> <size, e.g. 4.38 GB> · Drive: <guardrail media_type>, blank
Speed <n>x · <engine> · eject after: yes|no
Batch: <batch name>, next disc <burned_good + 1> of <total>          (only when a batch is selected)
Requested by key "<key_name>" (<display>). Request <request_id>.
This permanently writes the disc and cannot be undone.
Assistant's note (unverified): "<note>"                              (only when there is one)
```

**The `confirm` field:**

- title: "Yes, burn this disc now";
- description: "Choose it and accept to start the burn. Decline, and nothing is burned."

#### 11.2.4 `delete` and `cancel_job`

**Recommendation (kept small): ask in a form whenever the client can.**

**`delete`, every type:**

- **The form.** When `can_elicit()`, the message is `Permanently delete <type label> "<name>" (<id>)? This cannot be undone.`, and the field title is "Yes, delete it".
  - The name lookup is best effort. Assets use `get_library_item`, outputs the `list_outputs` entry, and projects `api_get_project`. Other types show the id.
- **Accept and confirm:** the delete runs, and its Activity entry gets `via: "elicitation"`.
- **Decline, cancel, timeout, client gone or a client error:** a `ToolError` such as "Not deleted: the user declined", "… cancelled" or "… there was no answer". The model sees the reason, and nothing is deleted.
  - Once the client supports forms, there is **no fallback** to the `confirm: true` flag: the model cannot answer for the user. This is the same rule as Rhizel §6.6.
- **`isos`:** the form names the first 6 discs, the count and the size. Exactly those ISOs are deleted, even if more can be cleaned up by the time the user answers.
- **Clients without elicitation** keep today's `confirm: true` gate. `confirm` stays required in the schema either way, because `tools/list` is the same for every client.

**`cancel_job`:**

- It asks in a form **only when the job `uses_drive` and is `running`**: a running burn or calibration, where cancelling ruins the disc. The message is `Cancel the running <kind> job "<title>"? Cancelling a running burn ruins the disc in the drive.` and the field title is "Yes, cancel it".
- **Clients without elicitation cannot cancel a running burn**, the same as a REST key (403): the owner cancels it in HoloBurn. `cancel_job` in `app/server.py` checks this itself, by `Actor.confirmed_cancel`.
- Every other cancel is unchanged.

**Both tools:** a client that supports forms never acts without one. If the form cannot be shown (a batch, a call that does not accept `text/event-stream`, too many open forms), the call gets a `ToolError` that says what to do. If another form is open, that is "Another confirmation is open in your client; answer it first".

`ai_generate` (paid credits) is a later candidate and is not part of M4.6.

#### 11.2.5 Server instructions per session

`SERVER_INSTRUCTIONS` becomes `instructions_for(elicitation: bool, scope: str)`. The base is the §10.2.5 text.

**With `elicitation`**, replace the sentence that starts "burn_iso is a dry run by default." and ends "never try to work around the approval." with:

> burn_iso is a dry run by default. With dry_run:false it asks the user to confirm in a form from HoloBurn, which you cannot fill in for them. If they dismiss it or do not answer, the owner can still approve it in the HoloBurn window; poll burn_request_status. delete, and cancelling a running burn, also ask the user in a form.

**Without `elicitation`:** the §10.2.5 text is unchanged.

**Read-only keys** (package C appends this): "This key is read-only: you can look at everything but cannot change anything, and tools that change things are not listed."

### 11.3 Resources and prompts (new `app/mcp_resources.py`, `app/mcp_prompts.py`)

**`initialize`** adds these capabilities: `"resources": {"subscribe": false, "listChanged": false}` and `"prompts": {"listChanged": false}`. Tools are unchanged.

**Methods:** `resources/list`, `resources/templates/list`, `resources/read`, `prompts/list` and `prompts/get`. `handle_message` delegates them to `self.resources.handle(method, params, actor)` and `self.prompts.handle(...)`.

**Errors:**

- -32002 "Resource not found: <uri>" for an unknown or missing resource;
- -32602 for a malformed URI or bad prompt arguments;
- -32601 for anything else, as today.

#### 11.3.1 Resources = a thin map onto the read-only tools

`resources/read` parses the URI and calls the **existing read-only tool function** directly (`self.tools[name].fn(args)`). It does not go through `call_tool`, so the tool log is not written twice. Validation, size caps, the image pipeline (one decode at a time, 25 MP cap, ≤ 1.5 MB per image) and the allow-lists are then the same code as the tools. A `ToolResult` image becomes one `blob`, and a dict becomes JSON `text`.

| URI | Listed | mime | Read through |
|---|---|---|---|
| `holoburn://status` | yes | application/json | `lookup what=status` |
| `holoburn://settings` | yes | json | `lookup what=settings` (allow-list) |
| `holoburn://presets` | yes | json | `list_presets` |
| `holoburn://batch` | yes | json | `lookup what=batch` |
| `holoburn://library/{id}` | yes, per item | json | `get_asset` |
| `holoburn://library/{id}/thumb.png` | yes, per item | image/png or image/jpeg | `view asset_thumb` |
| `holoburn://library/{id}/image` | template | image | `view asset_image` (images only) |
| `holoburn://library/{id}/depth.png` | template | image | `view depth_map` |
| `holoburn://library/{id}/file/{file}` | template | image | `view asset_file` |
| `holoburn://outputs/{id}` | yes, per output | json | `lookup what=output` |
| `holoburn://outputs/{id}/preview/{file}` | the first preview per output | image | `view output_preview file` |
| `holoburn://outputs/{id}/hologram.png` | template | image | `view output_hologram` with defaults (§11.5) |
| `holoburn://projects/{id}` | template | json | `lookup what=project` |
| `holoburn://projects/{id}/thumb.png` | template | image | `view project_thumb` |
| `holoburn://jobs/{job_id}` | template | json | `job_status log_lines=50` |

**Never exposed:** ISOs, model files, videos, project bundles, backups, Mixtape files and drive state. Drive reads probe hardware, so `drive_info` stays a tool. A URI whose target is not an image gets -32002 "… is not an image".

**Path segments** are percent-decoded, then must match `^[A-Za-z0-9._-]{1,200}$`. A `{file}` may additionally contain `/` (library subfiles), but never `..`. The endpoint does its own containment check as well.

**`resources/list`:**

- Order: the static entries, then library items (newest first), then outputs (newest first).
- Page size `MCP_RESOURCES_PAGE = 100`. `nextCursor` is opaque (`base64("o:<offset>")`), and a bad cursor gets -32602.
- Each entry is `{uri, name, title, mimeType, description?}`. Library and output names come from their metadata.

**`resources/templates/list`:** `{uriTemplate, name, title, mimeType, description}` for every template row (RFC 6570 level 1).

**`resources/read`:**

- The result is `{contents: [{uri, mimeType, text}]}` or `{contents: [{uri, mimeType, blob: <base64>}]}`, one item per read.
- JSON text is capped at 256 KB. Lists are sliced, and `"truncated": true` is added.
- Images use `max_px = 1024`.

**Logging:** each `resources/read` is an Activity entry: `source: "mcp"`, `tool: "resources/read"`, `args: {uri}`. The read-only polling collapse (§6) applies. `call_tool`'s collapse logic is factored into `McpServer._should_log_read(actor, name, args, status)` and shared. `resources/list`, `resources/templates/list` and `prompts/*` are not logged (like `tools/list`).

**Read-only keys** may use every resource, since they are all reads.

#### 11.3.2 Prompts

| name | arguments | needs write | What the single `user` text message asks for |
|---|---|---|---|
| `make_hologram_disc` | **`asset`** (a library item id or name), `disc_type` (hologram, tilt, art2d, zoetrope; default: pick one from the asset kind), `preset` | yes | find the asset (`list_library q=` / `get_asset`), estimate depth if an image has none, pick and run the matching `generate_*`, poll `job_status`, show `view output_preview` and `view output_hologram`, then a `burn_iso` dry run. Ask the user before a real burn. |
| `burn_batch` | **`iso_id`**, `copies` (1-50; default: what the selected batch still needs) | yes | `lookup batch`. Then for each disc: `drive_info` (wait for a blank disc), dry run, `burn_iso dry_run:false` (the form, or Studio approval), `burn_request_status` / `job_status`, ask the user to inspect the disc, `lookup batch` for the entry the burn made, `log_batch_outcome` with that `entry_id`, `drive_tray eject`. Stop on any failure. |
| `calibrate_new_spindle` | `speed` | yes | `calibrate make_random_iso`, burn `__calibration_random__` (with approval), `calibrate timing`, `calibrate geo`, `calibrate export_preset`, then report the new preset. |
| `review_recent_outputs` | `count` (1-10, default 5) | no | `list_isos`, then for each output `view output_preview` and `view output_hologram`, and summarize which are ready to burn. |

- **`prompts/list`** returns `{name, title, description, arguments: [{name, description, required}]}`. For a read-only key it lists only prompts with `needs write: no`. A read key that asks `prompts/get` for another prompt gets -32602 "Unknown prompt".
- **`prompts/get` validation:** unknown prompt → -32602; a missing required argument → -32602. Each value is a string of at most 200 characters, with control characters rejected; `copies` and `count` must parse as integers in range.
- **Result:** `{description, messages: [{role: "user", content: {type: "text", text}}]}`. Values are inserted in double quotes. Each text is at most 1500 characters and names the tools in order, as in the table. The text is written in the package and reviewed in the PR.

### 11.4 Read-only keys

**Data:**

- A key record gains `scope: "full" | "read"`. A missing value means `"full"`, so existing keys are unchanged.
- `KeyStore.create(name, where="", type_="mcp", scope="full")`; `update()` accepts `scope`; `public()` includes `scope`.
- `Actor.scope` is a property that returns `key.get("scope", "full")`.
- **File version.** The loader accepts versions 1, 2 and 3. `_save` writes `"version": 3` **only while at least one key has `scope: "read"`**, and 2 otherwise (**default, owner may override**). So a rollback to 1.1.0 keeps working while no read key exists. Once one exists, a rollback fails closed (no key authenticates) instead of silently giving that key full access.

**What a read key may do:**

- **MCP tools:** only tools with `read_only=True`, which is derived from the annotations. Today that is 9: `list_library`, `get_asset`, `list_presets`, `list_isos`, `job_status`, `drive_info`, `burn_request_status`, `lookup` and `view`.
  - `tools/list` returns only those.
  - `tools/call` of any other tool returns a result with `isError`: "This key is read-only, so it cannot use <tool>. Ask the owner for a full-access key (HoloBurn → Settings → Assistants)." It is logged with `result: "error"`. This is a result, not -32602, so the model gets a readable reason.
- **MCP resources and prompts:** every resource; only the prompts marked `needs write: no` (§11.3.2).
- **REST:** a read key is allowed when the method is `GET` or `HEAD`, **or** the matched route's `PARITY` entry names a read-only tool. Today the only such route is `POST /api/preview/zoetrope`, which is `view(zoetrope_preview)`.
  - Everything else gets 403 `{"detail": "This key is read-only: it can only read (GET requests)"}` from `KeyedRestMiddleware`, before the endpoint runs. It is logged like any other keyed call (`result: "error"`).
  - `KEYED_DENY_PREFIXES` is checked first and is unchanged.
  - The matching lives in the new module `app/key_scope.py`. On the first keyed request it builds the list of `(method, path_regex)` pairs for non-GET routes that map to a read-only tool, from `app.routes`, `PARITY` and `ctx.mcp.tools`, and caches it.
- **Burns:** read keys cannot make burn requests or dry runs, because `burn_iso` as a whole is not read-only. `drive_info` plus `list_isos` covers the read side.

**REST and UI contract:**

- `POST /api/assistants` accepts `scope` (`"read"` or `"full"`, default `"full"`). Any other value gets a 400.
- `PATCH /api/assistants/{id}` accepts `scope`, and the `assistants.update` Activity args include it.
- `GET /api/assistants` keys include `scope`.
- **"+ New key" modal:** an **Access** segmented control, "Full access" / "Read only". The default is Full access (**default, owner may override**). Under "Read only", a hint reads: "Can list and view everything. Can't change, generate, delete or burn." For a read key, the shown-once panel adds the line "This key is read-only."
- **Key rows:**
  - a muted "Read only" chip next to the type chip;
  - in active rows, a small **Access** select (Full access / Read only) that sends a PATCH on change. Switching to Full asks first: "Let this key change things in the Studio? Real burns still need your approval.";
  - revoked rows have no select.
- The agent setup snippets do not change.

### 11.5 Server-side "Physical LED" render (new `app/holo_preview.py`, `view target=output_hologram`)

**What exists today:**

- `view(output_preview)` returns the PNG files in an output folder.
- The LED look is a WebGL fragment shader in `app.js` (`_ensureOpticalGL` → `fsSrc`, driven by `applyOpticalLedPreview`). It runs over the 2D disc canvas from `drawDiscCanvas`, where the disc rim sits at 0.92 of the half-width.
- The shader uses its source only through luminance (`holoSignal = smoothstep(0.16, 0.88, lum)`). Everything else is fixed disc geometry plus these inputs:
  - the LED direction (default azimuth 0°, elevation 62°);
  - view tilt, spin and distance;
  - off-mode contrast (dark 0, fixed 0.45, mix 0.72);
  - DVD or BD-R constants.

**Design:** a numpy port of that shader, fed with an output's preview PNG (the disc layout) instead of the canvas. It reproduces the Studio's LED preview look; it is not a physical grating simulation. The tool description says so.

- **API:** `render_led(src: PIL.Image, *, size, disc_frac, led_az_deg=0, led_el_deg=62, tilt_deg=0, spin_deg=0, off_mode="dark", view_dist_cm=40, is_bdr=False, show_led=True) -> PIL.Image` (RGB).
- **Fidelity:** the same constants and formulas, line by line, in float32:
  - `cie1931WavelengthToRGB` and `spectralSum`;
  - the hub, poly-ring and data-zone branches;
  - the tone map and gamma;
  - the uniform mapping from `applyOpticalLedPreview`: light and view vectors, `uDistScale` and `uBgContrast`.

  A comment names the JS functions (not line numbers). The LED dot on the rim is drawn with PIL, as `applyOpticalLedPreview` draws it.
- **Sampling:**
  - the shader samples at canvas uv. For a source whose rim sits at `disc_frac` of its half-width, sample at `p * disc_frac / 0.92`, bilinear (`scipy.ndimage.map_coordinates(order=1)`; scipy is already a dependency);
  - the source is first reduced to at most `size` (`Image.draft` and `thumbnail`) through `mcp_media`'s 25 MP guard.
- **`disc_frac` per output kind must be measured, not guessed.** The implementer generates one output of each kind (hologram, tilt, art2d, zoetrope, plus test-patches and diffraction-test) in the local Docker image, measures where the disc rim sits in each PNG, and records the result in `DISC_FRAC = {kind: float}`.
  - A PNG that is not square (aspect outside 0.98-1.02), or whose kind has no entry, is refused: "this preview is not a disc layout; use output_preview".
- **Inputs from the output:**
  - `is_bdr` is true when the output `media_type` starts with `bd`;
  - `off_mode` comes from the output's `project.json` params when present, else `dark`. The tool argument overrides it.
- **Bounds:**
  - `size` = `max_px`, 256-1024, default 768;
  - rows are processed in bands of 128. Extra RAM peaks at about 128 × 1024 × 30 float32 ≈ 16 MB, plus the 3 MB output;
  - target ≤ 1.5 s at 768² on one core. Tests assert < 10 s;
  - it runs in `asyncio.to_thread` under the `mcp_media` decode semaphore, so only one image job runs at a time.
- **Cache:**
  - location `DATA_DIR/cache/holo-led/<sha256>.png`;
  - key: output id, source file name, source `size` and `mtime_ns`, every parameter (rounded), `size` and `RENDER_VERSION`;
  - pruned on write to the newest 64 files or 64 MB, whichever limit comes first;
  - **never inside the output folder**, because `list_outputs` globs `*.png` there and a render would show up as a preview;
  - a hit skips the render and goes straight to `encode_image`.
- **Per-key budget:** each key may start at most `LED_RENDERS_PER_MIN` (20) uncached renders in a sliding minute, so a key, even a read-only one, cannot keep the CPU busy with ever-new parameters. Cache hits do not count. Over the budget the call fails with "Too many new LED renders: … Wait N s, or repeat earlier parameters".
- **`view` schema additions** (keep the descriptions short; the 48 KB `tools/list` test still applies):
  - `target` gains `output_hologram`;
  - new arguments: `led_az` i 0-359, `led_el` i 10-89, `tilt` n -45..45, `spin` i 0-359, `off_mode` s enum dark, fixed, mix, and `sweep` b;
  - `sweep` gives 4 images, at LED azimuths 0, 90, 180 and 270, and takes precedence over `max_images`;
  - `file` picks the source PNG (default: the first preview).

  It returns a `ToolResult` with the images and `{render: {led_az, led_el, tilt, spin, off_mode, is_bdr, disc_frac, size, cached}}`.
- **Resource:** `holoburn://outputs/{id}/hologram.png` is this render with default parameters.
- **Not on the PC worker:** a bounded render of about 1 s does not justify the round trip, and the worker may be offline.

### 11.6 Render worker discovery

**Deployment facts** (repo `docker-compose.yaml`):

- The Studio runs on a Docker **bridge** network: `ports: 8765:8765`, no `network_mode`. That Docker runs inside an LXC on the production server.
- Workers run on the desktop PC with `-p 8766:8766` (§10.5).

**Options:**

| Option | Works from a bridge container in an LXC? | Verdict |
|---|---|---|
| mDNS / zeroconf (`_holoburn-worker._tcp`) | No. Multicast does not cross Docker's NAT bridge. It would need `network_mode: host` for the Studio (a deployment and isolation change), multicast through the LXC, and a new dependency. | rejected |
| UDP broadcast | No. LAN broadcasts are not DNATed into the container (Docker's rule matches `addrtype LOCAL`), and broadcasts from inside never leave `docker0`. | rejected |
| The worker announces itself to the Studio | It works (unicast). But every worker would need the Studio URL, the Studio would need an anonymous write endpoint, and through NPM the source IP is the proxy's. | rejected (possible later) |
| **The Studio probes a /24 when the user asks** | Yes. Outbound unicast TCP from the container is already how the Studio reaches the worker. No deployment change, no dependency, no background task. | **chosen** |

**Worker changes** (`worker/holoburn_worker.py`, `VERSION = "1.1"`):

- **`GET /api/hello`**, no auth. It returns `{"service": "holoburn-worker", "name": CFG.name, "version": VERSION, "protocol": 1, "pairing": "hmac-sha256-v1"}`, and nothing else: no CLI versions, no busy state, no paths.
- **`POST /api/pair`**, no auth.
  - Body `{"nonce": "<32-128 lowercase hex>"}`, at most 1 KB.
  - Returns `{"proof": hex(HMAC-SHA256(token, "holoburn-worker-pair:v1:" + nonce))}`.
  - Handled one at a time (a lock) with a 0.2 s sleep each. A malformed body gets a 400.
  - It proves the worker knows the token without revealing it.
- `/api/info` adds `holostudio3d_ref` (§11.7).
- Every other route is unchanged and still needs the Bearer token.

**Studio: `POST /api/render-worker/discover`** (`app/render_worker.py`; UI only, since `/api/render-worker` is already in `KEYED_DENY_PREFIXES`). The body is `{"subnet"?: "192.168.1.0/24"}`.

- **Subnet rules:**
  - IPv4 CIDR, prefix 24-32 (at most 256 addresses), inside 10/8, 172.16/12, 192.168/16 or 100.64/10 (Tailscale). Anything else gets a 400.
  - When the subnet is omitted, use the /24 of the saved worker URL's host if it is a private IPv4 literal. Otherwise use the /24 of the browser's address (the first `X-Forwarded-For` entry, then `X-Real-IP`, then `request.client.host`) if that is private and not loopback. Otherwise return 400 "Enter your LAN subnet, for example 192.168.1.0/24".
  - Host names are never resolved.
- **Ports:** 8766, plus the saved URL's port if it differs (2 at most).
- **Probe:**
  - `asyncio.open_connection` to each host and port, at most 64 at a time, with a 0.5 s connect timeout;
  - then `GET /api/hello HTTP/1.0` with a `Host` header, reading at most 4 KB within 1.5 s;
  - a 10 s deadline for the whole scan. Unfinished probes are cancelled, and the response says `partial: true`.
- **Classification:**
  - 200 with JSON `service == "holoburn-worker"` → a worker;
  - 401 with the header `Server: HoloBurnWorker/1.0` → a legacy worker (`legacy: true`, name unknown);
  - anything else is ignored.
- **Pair check** (the token is never sent):
  - if the Studio has a token saved, send each non-legacy worker a fresh 32-byte hex nonce at `POST /api/pair`, and set `paired = hmac.compare_digest(proof, expected)`;
  - with no token saved, `paired: null`.
- One scan at a time (`asyncio.Lock`). A second request gets 409 "A scan is already running". Nothing is persisted.
- **Response:** `{"subnet", "ports", "scanned", "took_ms", "partial", "workers": [{"url": "http://192.168.1.50:8766", "name", "version", "legacy", "paired": true|false|null, "current": bool}]}`. Paired workers sort first, then by IP.
- **Activity:** `source: "ui"`, `tool: "render_worker.discover"`, `args: {subnet, found}`.
- **`PARITY`** gains `"POST /api/render-worker/discover": "excluded: …"`, for the same reason as the other render-worker routes.
- **Never auto-trusted.** "Use" saves the address and tests the connection; for a worker that is not paired it asks first. The pair check proves that the answer is right for the token, not which device gave it.

**UI** (Settings → Render worker):

- A **"Find workers on my network"** button with a subnet input. The input is prefilled from `localStorage["hd.rw.subnet"]`; empty means the server picks.
- **Each result row:**
  - the name, and the URL in monospace;
  - the version;
  - a badge:
    - "Answers as paired" (success);
    - "Different token" (warn), with the hint "Recreate it with the snippet below, or paste its token";
    - "Update this worker to pair" (legacy);
    - "No token saved in the Studio";
  - a **Use** button.
- **When nothing is found:** "No workers found on <subnet>. Is the worker running, and is port 8766 open in the PC's firewall?"

**Residual risk:** the protocol is plain HTTP on the LAN. A LAN attacker could relay the pair challenge to a real worker. That is the same trust class as today's plaintext Bearer token ("trusted LAN or VPN only", §10.5).

### 11.7 Pinned HoloStudio3D

**Today:**

- Both Dockerfiles run `git clone --depth 1 https://github.com/drewmedina55-ux/HoloStudio3D.git`, which is whatever main's HEAD is. The main Dockerfile also clones disc-probe's HEAD.
- With the GHA layer cache, that layer is reused as long as its `RUN` line does not change. An image can therefore contain an older or a newer upstream depending on the cache state.
- So the images are not reproducible, the Studio and the worker can differ, and `seam-feather.patch` can break when upstream moves.

**Upstream on 2026-12-13** (`git ls-remote`):

- HoloStudio3D main HEAD = tag `v1.10` = `ed0cd3fab554fa95e0c6f54e80a89b2b09291ef7`, so today's images build exactly this commit;
- disc-probe HEAD = `475ff9b7f4fe80e1bcad518705925a10cfa17517` (no tags).

**Change, in the `dotnet-build` stage of both `Dockerfile` and `Dockerfile.worker`:**

```dockerfile
# HoloStudio3D upstream pin (tag v1.10). To bump: git ls-remote https://github.com/drewmedina55-ux/HoloStudio3D.git
# and change the SHA in BOTH Dockerfile and Dockerfile.worker (tests/test_dockerfiles.py checks they match).
ARG HOLOSTUDIO3D_REF=ed0cd3fab554fa95e0c6f54e80a89b2b09291ef7
RUN git init -q /src/HoloStudio3D \
 && git -C /src/HoloStudio3D fetch -q --depth 1 https://github.com/drewmedina55-ux/HoloStudio3D.git "$HOLOSTUDIO3D_REF" \
 && git -C /src/HoloStudio3D checkout -q FETCH_HEAD \
 && test "$(git -C /src/HoloStudio3D rev-parse HEAD)" = "$HOLOSTUDIO3D_REF"
```

- **Full 40-hex SHA only.** GitHub serves a fetch by SHA. The `test` makes a tag or a short SHA fail the build loudly.
- **Runtime stage of both images:** `ARG HOLOSTUDIO3D_REF`, `ENV HOLOSTUDIO3D_REF=$HOLOSTUDIO3D_REF` and `LABEL io.holoburn.holostudio3d.ref=$HOLOSTUDIO3D_REF`.
- **Parity check:**
  - `GET /api/render-worker/config` gains `studio_holostudio3d_ref`, and the worker's `/api/info` gains `holostudio3d_ref`;
  - after Test connection, the UI warns "The worker runs a different HoloStudio3D build (<short> vs <short>); outputs may differ" when both refs are set and differ.
- **disc-probe** gets the same pattern in the main Dockerfile: `ARG DISC_PROBE_REF=475ff9b7f4fe80e1bcad518705925a10cfa17517` (**default, owner may override**).
- **`release.yml` passes no `build-args`.** The Dockerfile default is the single source of truth, so a release tag always rebuilds the same upstream. A `workflow_dispatch` override is deliberately not added, because it would publish an image that does not match its tag.
  - The release-notes step appends "HoloStudio3D: `<sha>`", taken from the `Dockerfile` with grep.
- **`ci.yml`:** the existing Docker build check proves that the pin and the patch apply. It also gains a `Dockerfile.worker` build with `cache-from`/`cache-to` scope `worker` (**default, owner may override**: it costs CI minutes).
- **Bump procedure** (in the Dockerfile comment): run `ls-remote`, edit both SHAs, push. CI builds both images.

### 11.8 Memory, CPU and safety (1.5 GiB)

| Item | Bound |
|---|---|
| Sessions | ≤ 100 × ~1 KB, swept lazily |
| Open elicitations | ≤ 4, each one connection, one task and one future (< 50 KB); none outlives its request |
| Hologram render | one at a time (shared decode semaphore); ≤ ~20 MB peak at 1024²; cache ≤ 64 MB on disk |
| Resource blobs | the same image pipeline as `view`: ≤ 1.5 MB each, one per read |
| Discovery | ≤ 64 sockets, ≤ 4 KB read each, ≤ 10 s, one scan at a time, only on a click |
| CPU | renders and scans are short and serialized. No CPU increase is needed or proposed. |

**Safety notes:**

- **The agent cannot answer the form.** The model sees neither the form nor the answer; the client shows it to the user. The tool result only reports the outcome.
- **What the form protects against** is the same as the Studio approval (§10.6): a cooperative agent acting on its own. It is not a boundary against an agent that also has shell access to the LAN.
- **Read-only keys are enforced in both places:** in `call_tool`, and before routing in `KeyedRestMiddleware`. They narrow what a cooperative client can do. The §1 residual risk (anonymous UI access) is unchanged.
- **Discovery** sends no secrets. The pair proof reveals nothing about the token.

### 11.9 Test plan

Tests run locally in the Docker test image from §10.8, **never on the production server**. All 80 existing tests must keep passing. `test_assistants.py`'s `initialize` test already passes, because it checks only that `"tools" in capabilities`.

**A live-server helper** (A adds `tests/live_server.py`; B and C may import it): run `uvicorn.Server(Config(server.app, host="127.0.0.1", port=0, lifespan="off"))` in a thread, and read the port from `server.servers[0].sockets[0]`. Streaming is tested with `httpx.Client().stream(...)`, with the answer POST sent from a second thread. `TestClient` is still used for everything that does not stream.

**Package A: elicitation** (`tests/test_mcp_elicitation.py`):

- **Sessions:**
  - `initialize` returns `Mcp-Session-Id`;
  - with `capabilities.elicitation: {}` on 2025-06-18 the flag is true. It is false on 2025-03-26, and false for `{"url": {}}` on 2025-11-25;
  - another key's session id, or an unknown id, gets 404; an `initialize` with one is served;
  - LRU and per-key caps, and idle expiry with a monkeypatched clock;
  - `DELETE /mcp` with a session returns 204, and without one returns 405.
- **No upgrade:** a dry run, a `simulate` burn, a client without `text/event-stream` in `Accept`, and a session without elicitation all get plain JSON. The existing `burn_iso` tests are unchanged.
- **Live server, burn accepted:**
  - with `server.burn_iso` monkeypatched to a fake job and the drive preflight patched to no problems, the POST returns `text/event-stream`;
  - the first event is `elicitation/create`, its message contains the ISO name, and its schema is a single one-option choice;
  - after the answer POST `{action: accept, content: {confirm: "approve"}}` (which gets 202), the final event is `status: "approved"` with a job and `decided_via: "elicitation"`;
  - Activity has exactly one `destructive: true` entry, `burn_request.approve` with `via: "elicitation"`, and the `burn_iso` entry is not destructive.
- **Decline and cancel:** `denied`, `isError`, and a `burn_request.deny` entry.
- **Accept without `confirm`:** denied.
- **Timeout** (`ELICIT_TIMEOUT_S` patched to 1 s): `notifications/cancelled` is sent, the request is `pending` with `awaiting_agent: false`, and it now appears in `GET /api/assistants/burn-requests?status=pending`.
- **While a form is open:** the Studio pending list excludes the request and `pending_count` is 0. A Studio approve during the form wins; the later accept returns `approved`, and there is a single job.
- **Client disconnects mid-form:** within ≤ 2 keepalives (keepalive patched to 0.2 s), the request is released to the Studio and the task finishes without an "exception never retrieved" warning.
- **Answer routing:** a late answer, an unknown id, or an answer on another key's session gets 202 and changes nothing.
- **A second `burn_iso` while a form is open:** `ToolError`, and no new request.
- **Problems at request time:** no form, and today's pending result.
- **Progress token** given: the keepalives are `notifications/progress` with increasing `progress`.
- **`delete`:** accept → deleted, and the entry has `via`; decline → not deleted; a client without elicitation → the `confirm:true` path works as before.
- **`cancel_job`:** a running drive job (`JOBS` entry faked) asks in a form; a queued generate job does not.
- **Approve refactor:** every `test_burn_requests.py` approve test passes unchanged.
- **Optional:** if `pytest.importorskip("mcp")` succeeds, run the official Python client's `streamablehttp_client` with an `elicitation_callback` that returns accept and `confirm: "approve"`, end to end.

**Package B: resources, prompts and render** (`tests/test_mcp_resources.py`, `tests/test_holo_preview.py`):

- **`initialize` capabilities** include `resources` and `prompts`.
- **`resources/list`:** paginates (with 150 fake library items, page 1 has 100 entries and a `nextCursor`); every URI matches a template; a bad cursor gets -32602.
- **`resources/read`:**
  - JSON for `holoburn://library/{id}` equals `get_asset`'s `item`;
  - an image blob decodes as a PNG with a long edge ≤ 1024;
  - `settings` has no redacted-pattern keys;
  - an ISO path through `outputs/{id}/preview/x.iso` gets -32002;
  - `..` in `{file}` gets -32602;
  - a non-image subfile gets -32002;
  - the Activity entry `resources/read` is collapsed on an identical repeat.
- **Prompts:** `prompts/list` has 4 prompts; `prompts/get make_hologram_disc` without `asset` gets -32602; with it, the text contains the quoted asset and names `generate_`; an over-long argument gets -32602.
- **Render:**
  - `render_led` on a synthetic 512² disc image (a white ring in the data zone) returns RGB at the requested size;
  - the hub and outside pixels equal the shader's `bgStudio` colour;
  - data-zone pixels with signal are brighter than those without;
  - DVD and BD differ;
  - the same parameters twice hit the cache file, and the cache never writes into the output folder;
  - a non-square PNG is refused;
  - the 1024² render is < 10 s and the 256² render < 1 s.
- **Shader fidelity:** a test asserts `cie1931(550)` and `spectralSum(740)` against values computed from the JS formulas, written as constants in the test.
- **`view output_hologram sweep:true`** returns 4 image blocks.
- **`tools/list`** is still ≤ 48 KB and still has 32 tools.

**Package C: read-only keys** (`tests/test_key_scope.py`):

- **KeyStore:**
  - create with `scope: "read"`, and `public()` has it;
  - a bad scope gets a 400;
  - a v2 file loads with every key `full`;
  - a save with a read key writes version 3, and with no read keys writes version 2;
  - a version 4 file fails closed.
- **MCP:** `tools/list` for a read key returns exactly the 9 read-only tools; calling `generate_hologram` gives `isError` with "read-only" and is logged with `result: "error"`; `view` and `resources/read` work; `prompts/list` has only `review_recent_outputs`.
- **REST, read Script key:**
  - `GET /api/library` → 200;
  - `POST /api/preview/zoetrope` → passes the scope check (it may 4xx for other reasons, but not with the read-only 403);
  - `POST /api/batch` → 403 "read-only";
  - `DELETE /api/outputs/x` → 403;
  - `POST /api/burn-requests` → 403.
- **Consistency:** every `PARITY` route of a read-only tool is GET, or is in the derived POST allow-list. The set of read-only tools equals the 9 known names, so a change to the annotations forces a review.
- **PATCH scope:** works, and is logged.

**Package D: discovery and pin** (`tests/test_worker_discovery.py`, `tests/test_dockerfiles.py`):

- **Worker** (run in-process on a free port with a known token): `/api/hello` works without auth and has no `cli` key; `/api/pair` returns the right HMAC; a bad nonce gets a 400; `/api/info` still needs auth.
- **Discovery:**
  - against `127.0.0.1/32` (the test allows loopback through a monkeypatched private-range check) it finds the worker with `paired: true`;
  - with a different saved token, `paired: false`;
  - a fake legacy server (a 401 with `Server: HoloBurnWorker/1.0`) gives `legacy: true`;
  - subnet `8.8.8.0/24` or `/16` → 400; no subnet and nothing to infer → 400;
  - a concurrent second scan → 409;
  - a keyed (Script) request → 403;
  - an Activity entry is written;
  - the token never appears in any request the fake worker received (it records them).
- **Dockerfiles:** both contain the same 40-hex `ARG HOLOSTUDIO3D_REF`, and neither has a `git clone` of HoloStudio3D; the main `Dockerfile` has a 40-hex `DISC_PROBE_REF`.
- **Workflow:** `actionlint` passes. Locally, `docker build .` and `docker build -f Dockerfile.worker .` succeed, and `docker inspect` shows the label.

**Manual checks after merge** (local, **never on the production server**):

- **Claude Code against a local Studio:** a burn with a monkeypatched or simulated drive shows the form, and accept and decline behave as specified. A client without forms still gets the Studio pill.
- **Through NPM** (or a local nginx with default buffering): the form arrives at once, not after the timeout, which proves `X-Accel-Buffering`, and a 5-minute wait survives (keepalive).
- **Playwright, light and dark, at 1080 px and 800 px:** the key dialog's Access control and the row select; Find workers results.

### 11.10 Implementation breakdown (4 parallel packages)

**Ground rules** (as §10.9):

- Each package runs in its own git worktree, branched from local `main` **including this spec commit** (push first, or fast-forward the worktree).
- **Nobody edits `CHANGELOG.md` or `BACKLOG.md`;** the integrator adds the entries at merge.
- **Merge order: A → B → C → D.** Each later package rebases on the merged `main` before its final review. The expected conflicts are small and listed below.

**Shared-file regions:**

| File | A (elicitation) | B (resources, prompts, render) | C (read-only keys) | D (discovery, pin) |
|---|---|---|---|---|
| `app/mcp_server.py` | `handle_message`: the `initialize` block (session creation, `instructions_for`), routing client answers and `notifications/cancelled`; `SERVER_INSTRUCTIONS` → `instructions_for` | `McpServer.__init__` (`self.resources`, `self.prompts`); in `handle_message`, the `resources/*` and `prompts/*` dispatch lines just before the final -32601, plus the two capability entries; extract `_should_log_read` from `call_tool` | `call_tool`: the scope check at the top; the `tools/list` filter line; the read-only suffix inside `instructions_for` | — |
| `app/assistants.py` | `BurnRequestStore` (`awaiting_agent`, `decided_via`, `release_to_studio`, `via` arguments); `ActivityLog.append(via=)` | — | `KeyStore` (scope, version 3), `Actor.scope` | — |
| `app/assistants_api.py` | `mcp_post`, `mcp_other` (`DELETE /mcp`), `approve_burn` refactor and route, deny route, `ctx.sessions` and `ctx.approve_burn` in `install_assistants`, `sessions.drop_key` in the revoke route | — | `api_create_assistant_key` and `api_update_assistant_key` (scope), the scope check in `KeyedRestMiddleware` | — |
| `app/mcp_tools.py` | `t_delete` and `t_cancel_job` bodies | `t_view` (the new target and arguments) and the `view` schema | — | one `PARITY` line (`/api/render-worker/discover`) |
| `app/mcp_burn.py` | owns | — | — | — |
| `app/static/app.js` | Activity row " · confirmed in the agent" only | — | inside `initAssistants`: the new-key modal Access control and the row chip and select | the render worker block (find workers, ref mismatch warning) |
| `app/static/index.html` / `style.css` | — | — | `#ak-modal` Access control; CSS after the last `.ak-` rule | render worker section; CSS after the render-worker rules |
| `app/server.py` | only if §11.1.2 step 6 requires it (`_revalidate_static` → pure ASGI) | — | — | — |

**Package A: transport sessions and elicitation** (the security and concurrency core; **Opus-level review**)

- **Files:** new `app/mcp_session.py`; the regions above in `mcp_server.py`, `assistants.py`, `assistants_api.py`, `mcp_tools.py` and `app.js`; `app/mcp_burn.py`; new `tests/test_mcp_elicitation.py` and `tests/live_server.py`.
- **Acceptance:** §11.9 A.
- **Note:** keep `handle_message`'s signature. The per-call context travels in the `current_call` contextvar, so B's and C's edits do not collide with A's.

**Package B: resources, prompts and the LED render**

- **Files:** new `app/mcp_resources.py`, `app/mcp_prompts.py` and `app/holo_preview.py`; the B regions in `mcp_server.py` and `mcp_tools.py`; new `tests/test_mcp_resources.py` and `tests/test_holo_preview.py`. **No** changes to `assistants*.py` or the UI.
- **Work in two phases:**
  1. `holo_preview.py`: measure `DISC_FRAC` on real outputs first (§11.5), then port the shader and add the `view` target;
  2. resources and prompts.
- **Acceptance:** §11.9 B.

**Package C: read-only keys**

- **Files:** new `app/key_scope.py`; the C regions in `assistants.py`, `assistants_api.py`, `mcp_server.py`, `app.js`, `index.html` and `style.css`; new `tests/test_key_scope.py`.
- **Coordination:**
  - C's `prompts/list` filter needs B's `needs_write` flag, so C merges after B.
  - Until B lands, C reads it as `getattr(prompt, "needs_write", True)`.
  - The `instructions_for` suffix goes into A's function after the rebase. Before that, C appends it to the current `SERVER_INSTRUCTIONS` path, and the rebase moves it.
- **Acceptance:** §11.9 C.

**Package D: worker discovery and the HoloStudio3D pin**

- **Files:**
  - `worker/holoburn_worker.py`, `worker/README.md` (a "Find it from the Studio" paragraph);
  - `app/render_worker.py` (the `discover` route and the `studio_holostudio3d_ref` config field);
  - the D regions in `app.js`, `index.html` and `style.css`, and the one `PARITY` line in `mcp_tools.py`;
  - `Dockerfile`, `Dockerfile.worker`, `.github/workflows/release.yml` (the notes line), `.github/workflows/ci.yml` (the worker build);
  - new `tests/test_worker_discovery.py` and `tests/test_dockerfiles.py`.
- **Acceptance:** §11.9 D. The Docker builds also run locally.

**Why this split:**

- A is the only package that touches the transport, so the risky concurrency code is reviewed as one unit.
- B and C add new modules plus a few dispatch and guard lines in shared functions.
- D touches no MCP code apart from one `PARITY` line.
- The `mcp_server.py` overlaps sit in different functions or different lines of `handle_message`, so the A → B → C rebases are mechanical.

### 11.11 Owner decisions (defaults are in effect unless changed)

1. **Unknown or expired `Mcp-Session-Id`:** decided: the spec-strict 404 (2026-12-14).
2. **No answer to the burn form within 10 min, or the client went away:** the request falls back to Studio approval (**default**) instead of being denied. A dismissed form (cancel) falls back the same way. A decline always denies.
3. **`delete` (every type) and `cancel_job` of a running drive job also ask in a form** when the client supports forms, and then there is no `confirm:true` fallback (**default**). The alternative is to ask for burns only.
4. **Discovery scans a /24 (about 254 TCP connects, ≤ 10 s) when the user clicks**, with the subnet inferred from the saved worker URL or the browser's IP (**default**). The alternative is to always require a typed subnet.

## 12. M5.8: disc ID in the outer rim

Every DVD image carries two IDs in its last 16 sectors (a short arc of the outermost track: about 80 mm of it, roughly a quarter turn, at ~0.01 mm radial width): the **ISO ID**, made when the image is built, and the **disc serial**, made when the image is burned. They link a physical disc to its burn, its ISO, its project and its asset. Users read about it in `docs/wiki/Disc-ID.md`.

What assistants see:

- `list_isos` / `GET /api/outputs`: every item has `disc_id` (the ISO ID; null for an image made before this feature or a BD-R image), `project_id`, `project_name`, `burn_warning` (text when this ISO was burned before, else empty) and `burned_before` (`[{ts, outcome, batch_name, disc_serial}]`).
- A batch history entry of a burn (`lookup` on batches) carries `iso_name`, `disc_id`, `disc_serial`, `output_id` (the output folder that was burned) and `project_id`. `serial_on_disc: false` is set only when the ISO had no ID block to put a serial in. Entries from before `output_id` existed get it filled in on the next read when the ISO ID or an unambiguous ISO file name makes it certain.
- `drive_info` and `GET /api/drive/info` take `read_disc_id` (default true). For a written DVD-R in the drive (not blank, not BD-R) they add `disc_id`, `disc_serial`, `disc_id_status`, `disc_id_message` and `disc_match`, and a stamped disc's guardrail `detail` becomes the message plus "Insert a fresh blank disc to burn." `DRIVE_FIELDS` in `mcp_burn.py` lists them for the dry run.
- `GET /api/drive/disc-id` (mapped to `drive_info`, read-only) reads only the ID and answers `{status, message, disc_id, disc_serial, hint?, copies?, match}`. `status` is `stamped`, `not_stamped`, `blank`, `no_disc`, `no_drive`, `unsupported` (BD-R), `unreadable` or `busy` (a job holds the drive). It never reads while a burn or another drive job holds `DRIVE_LOCK`. The disc read is cached for 10 s per drive state (model, media type, MID, free sectors, blank, no disc) and forgotten when a drive job starts or ends or the tray moves; the log lookup is not cached.
- `match` is null when nothing is known, else `{exact, output_id, name, kind, iso_name, library_item_id, library_item_name, iso_exists, burn_count, burned_at, outcome, entry_id, batch_id, batch_name, project_id}`. `exact` is true only when the disc's serial is in a history entry (this very disc); otherwise the ISO is known but the burn is not certain.
- **Used disc: 409.** `POST /api/burn` (and so an approved burn request) answers 409 with `detail` "<message> Insert a blank disc to burn." when the disc in the drive carries a HoloBurn ID. The `burn_iso` dry run lists the same text under `problems[]`.
- **Re-burn warning, not a block.** `burn_iso` (dry run and request) puts `reburn_warning(iso_id)` in `warnings[]`: "This ISO was already burned on <date> (outcome <x>), and N more times before." A real burn writes it to the job log, and the web confirmation shows it as **Burned before**. The calibration ISO never warns.
- **Eject is per burn.** `burn_iso` and `POST /api/burn-requests` take `eject_after`. Left out, it takes `burn_eject` from Settings, which is only the default. The request snapshots the value, so the approval shows it.

Burn and history (`server.py`):

- A real DVD burn of an ISO that holds an ID block sets `stamp_serial`. When the job starts, `_prepare_burn_serial` makes a new serial and swaps it into the block in place (same length, the 4.7 GB file is not copied, its mtime is kept so a burn request still matches), then logs `[disc-id] this disc's serial is ...`. `_release_burn_serial` puts the zero serial back when the burn ends, unless the burn program may still be reading (then a warning, fixed at the next burn or start). `_clear_leftover_serials` does the same at startup for a stop in the middle of a burn. A dry run, a cancelled job and an ISO without a block get none (the last logs a warning and sets `serial_on_disc: false`).
- The history entry of a burn copies `iso`, `disc_id`, `disc_serial`, `output_id` and `project_id` from the job.

Automatic projects (`_auto_save_project`, after a finished `generate-hologram`, `generate-tilt`, `generate-2d` or `generate-zoetrope` job):

- One project per (asset, kind), flagged `auto`, named "<asset> (<type>)", so every ISO links to the settings that made it. The ISO's `meta.json` gets `project_id`. The generate routes take an optional `project_id` form field (the saved project the settings were loaded from, sent by the web app).
- A project without the `auto` flag is never overwritten: only its `last_output_id` moves. A rename or edit (a save that does not send `auto`) clears the flag. The web app shows an **auto** tag, a **Project** button on ISOs & Burn and, in the Disc Log, `iso · disc serial → project → asset`.
- Direction Tests, test patches and jobs without an asset get no project. A failure never fails the job (a `[warning]` line).

How it works (`app/disc_id.py`):

- **Record:** 64 bytes, `HBID` + version + iso_id (8 chars) + disc_serial (8 chars, all zero bytes in the ISO file = "not burned yet") + name hint (16 bytes) + CRC32 of the first 60 bytes. It is repeated to fill the last `DISC_ID_SECTORS = 16` sectors (32 copies per sector). `build_tail_block(iso_id, disc_serial=None, hint="")` returns the exact bytes of that block, so the burn (Part B) can substitute it on the fly. `read_id_from(path_or_device)` reads the last 32 sectors of a file or the drive and returns both IDs. `set_serial(path, serial_or_None)` swaps the serial in place and only when the block is exactly what `build_tail_block` makes for the ID it holds; it reads the result back.
- **When it is written:** in `_settle_output`, for a finished `generate-*` job (hologram, tilt, 2D, zoetrope, test), before the `.building` marker is removed, so the ISO is final before it is listed. A Mixtape splice writes it itself (before the xorriso check and, for a finished ISO, before the swap).
- **Never over picture data, and always room for it:** every DVD generator leaves the last `DISC_ID_SECTORS` of the image clear. `dvd_geometry.reserved_fill_sectors` (image length minus 16, aligned) is the `--fill-sectors` of the 2D solver; the hologram, tilt, test-disc and zoetrope engine commands get `--preset file:hb-idtail-<hash>:hb-idtail-<hash>`, a copy of the preset with `usableSectors` 16 lower (`dvd_geometry.reserve_preset`, written once into the presets folder, hidden from `list_presets`, left out of the backup). The engine fills every sector it is given, so without this the ID was impossible in a hologram. After a successful build `_pad_reserved_tail` zero-extends the file back to `meta["iso_sectors"]` (the full length), then `_settle_output` stamps it. If the tail is still not clear (`tail_state` is `occupied`), `_stamp_generated_iso` FAILS the job: an `[error]` line (`DISC_ID_REFUSED`, ending `[help:disc-id]`, or `DISC_ID_UNKNOWN_PRESET` when the preset geometry is unknown, e.g. a `user:` preset), status `failed`, return code 1, output removed. The web app turns `[help:<topic>]` in the log into a **Learn more** link. BD-R images are not affected. A Mixtape layout keeps those sectors free of files (`disc_id_lba_range` in the layout, `reserved_tail_sectors` in `mixtape.json`); splicing into an old image whose tail holds picture data still leaves it alone with a warning (no ID, no label).
- **DVD only.** A BD-R image gets none: its bytes are shuffled by the Blu-ray error correction (see `_stream_bdr_iso`), so the last file sectors are not the rim.
- **Lookup:** `server.find_by_disc_id(iso_id)` returns `{"item": library output or None, "history": [batch entries]}` (history matches by `disc_id`, or by `iso_name` when an entry has no ID); `find_by_disc_serial(serial)` returns the burn entry and its ISO.

**Write-once and rewritable batches.** A batch is write-once or rewritable (`rewritable`, set from the disc in the drive or the media name, editable with `batch` create/update). Every disc has an ID made of the batch code, a middle dot and a number: `ONYX-5·2` (the dot cannot be mistaken for the hyphen in the code). A write-once batch numbers each burn (`disc_no` in its history, `disc_id` in the views). A rewritable batch has fixed discs 1..N with their own serials; `lookup(batch)` and `lookup(batches)` list them as `discs: [{no, id, used, holding, outcome, ...}]`. Burning a disc again replaces what that disc held and uses no new blank.
