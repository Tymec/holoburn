# Security

**HoloBurn has no login.** Anyone who can open it can burn discs, delete your work and change settings.

## Run it safely

- Keep it on a network you trust. `docker-compose.yaml` publishes port 8765 on every network interface. To reach it only from the same machine, change the port line to `"127.0.0.1:8765:8765"`.
- Never expose it to the internet. For access from outside, use a VPN, or a reverse proxy with HTTPS that asks for a password.
- Update with `docker compose pull && docker compose up -d`. Only the latest release gets security fixes.

## Threat model

HoloBurn is a single-user, LAN-only self-hosted web application designed to run locally on a home server with direct optical drive passthrough (`/dev/sr0` and `/dev/sg*`). Everyone who can reach it is treated as the owner.

Details:

- **Optical hardware access:** The container runs as root, with direct access to `/dev/sr0` (and `/dev/sg*` if you add it) and `CAP_SYS_NICE`. It is not `privileged`.
- **Model imports:** Imported 3D archives (`.zip`, `.glb`, `.obj`, `.fbx`, etc.) are extracted into isolated temporary directories with path-traversal checks before processing.
- **Assistant keys and `/mcp`:** `/mcp` requires an assistant key (only a sha256 hash is stored). On `/api`, keys only identify scripts; the web UI and its key-management page have no login, so anyone who can open the UI can create keys. See [`docs/specs/assistants.md`](docs/specs/assistants.md) §1.
- **Render worker:** the optional worker (`worker/`) uses plain HTTP and a shared bearer token. Run it on a trusted LAN or VPN only. See [`worker/README.md`](worker/README.md).
- **Dependencies:** Base images, Python packages, and GitHub Actions are monitored via Dependabot.

## Reporting a vulnerability

Please do not open a public GitHub issue for security vulnerabilities.

- Use GitHub's private vulnerability reporting (**Security › Advisories › Report a vulnerability**).
- Include the affected component (backend API, archive extraction, optical drive commands, Docker setup, or userscript) and steps to reproduce.
