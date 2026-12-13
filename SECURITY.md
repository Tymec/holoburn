# Security

## Threat model

HoloDisc Studio is a single-user, LAN-only self-hosted web application designed to run locally on a home server with direct optical drive passthrough (`/dev/sr0` and `/dev/sg*`). It does not include built-in multi-user authentication and should **not** be exposed directly to the public internet; if remote access is needed, place it behind your own VPN or an authenticating TLS-terminating reverse proxy.

Key operational notes:

- **Optical hardware access:** The container receives direct access to `/dev/sr0` (and `/dev/sg*` for `disc-probe` calibration) and `CAP_SYS_NICE`. Limit access to trusted LAN devices.
- **Model imports:** Imported 3D archives (`.zip`, `.glb`, `.obj`, `.fbx`, etc.) are extracted into isolated temporary directories with path-traversal checks before processing.
- **Assistant keys and `/mcp`:** `/mcp` requires an assistant key (only a sha256 hash is stored). On `/api`, keys only identify scripts; the web UI and its key-management page have no login, so anyone who can open the UI can create keys. See [`docs/specs/assistants.md`](docs/specs/assistants.md) §1.
- **Render worker:** the optional worker (`worker/`) uses plain HTTP and a shared bearer token. Run it on a trusted LAN or VPN only. See [`worker/README.md`](worker/README.md).
- **Dependencies:** Base images, Python packages, and GitHub Actions are monitored via Dependabot.

## Reporting a vulnerability

Please do not open a public GitHub issue for security vulnerabilities.

- Use GitHub's private vulnerability reporting (**Security › Advisories › Report a vulnerability**).
- Include the affected component (backend API, archive extraction, optical drive commands, Docker setup, or userscript) and steps to reproduce.
