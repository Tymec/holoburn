# AI assistants

HoloBurn has an MCP endpoint at `/mcp`. Claude Code, Codex, Cursor, VS Code, Antigravity and other MCP clients can use it to import assets, build discs and look at the previews.

## Connect one

1. Go to **Settings > Assistants & Worker** and press **+ New Key**.
2. Pick your agent. HoloBurn shows the exact command or config to paste.
3. Copy the key now. It is only shown once.

For Claude Code the command looks like this:

```bash
claude mcp add --transport http holoburn http://localhost:8765/mcp --header "Authorization: Bearer hd_YOUR_KEY"
```

Give each assistant its own key, so you can revoke one without breaking the others. A **Read Only** key can look at everything and change nothing.

## Burning needs your approval

An assistant can ask for a burn, but it can't start one. You confirm it in a form in your agent, or press **Approve** in HoloBurn. Requests expire after 30 minutes. Dry runs and laser-off simulations don't need approval.

**Activity** in the same settings section lists every call, who made it and what came back.

## Scripts

Create a **Script (REST)** key and send it as a bearer token:

```bash
curl -H "Authorization: Bearer hd_YOUR_KEY" http://localhost:8765/api/library
```

The full behaviour is described in the [assistants spec](../specs/assistants.md).
