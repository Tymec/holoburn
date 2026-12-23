# Security

**HoloBurn has no login until you set one.** Without it, anyone who can open the page can burn discs, delete your work and change settings.

## Run it safely

- Keep it on a network you trust. `docker-compose.yaml` publishes port 8765 on every network interface. To reach it only from the same machine, change the port line to `"127.0.0.1:8765:8765"`.
- Set a **site password** in Settings > Security. Browsers then have to log in; assistants and scripts keep using their keys.
- Set a **Burn PIN** there too if assistants can ask for burns. Approving a burn then needs the PIN.
- Don't expose it to the internet, even with a password. HoloBurn speaks plain HTTP, so the password is not encrypted on the way. For access from outside, use a VPN, or a reverse proxy with HTTPS that asks for a password.
- Update with `docker compose pull && docker compose up -d`. Only the latest release gets security fixes.

## Threat model

HoloBurn is a single-user, LAN-only self-hosted web application designed to run locally on a home server with direct optical drive passthrough (`/dev/sr0` and `/dev/sg*`). Everyone who can reach it is treated as the owner, unless a site password is set.

Details:

- **Optical hardware access:** The container runs as root, with direct access to `/dev/sr0` (and `/dev/sg*` if you add it) and `CAP_SYS_NICE`. It is not `privileged`.
- **Model imports:** Imported 3D archives (`.zip`, `.glb`, `.obj`, `.fbx`, etc.) are extracted into isolated temporary directories with path-traversal checks before processing.
- **Assistant keys and `/mcp`:** `/mcp` requires an assistant key (only a sha256 hash is stored). On `/api`, keys only identify scripts unless a site password is set. Without one, anyone who can open the UI can create keys. See [`docs/specs/assistants.md`](docs/specs/assistants.md) §1.
- **Site password and Burn PIN:** stored as salted scrypt hashes in `/data/site_auth.json`, with a limit on wrong attempts. They don't stop someone who can write to the data folder, run Docker commands on the host, or use a browser that is already logged in. With "PIN for Every Burn" off and no site password, a program that calls the API without a key can burn without the PIN.
- **Host names and frames:** without a site password, HoloBurn answers only at IP addresses, local names, and the names in `HOLOBURN_PUBLIC_URL` and `HOLOBURN_ALLOWED_HOSTS`. Other sites can't show it in a frame unless `HOLOBURN_FRAME_ANCESTORS` names them.
- **Render worker:** the optional worker (`worker/`) uses plain HTTP and a shared bearer token. Run it on a trusted LAN or VPN only. See [`worker/README.md`](worker/README.md).
- **Dependencies:** Base images, Python packages, and GitHub Actions are monitored via Dependabot.

## Reporting a vulnerability

Please do not open a public GitHub issue for security vulnerabilities.

- Use GitHub's private vulnerability reporting (**Security › Advisories › Report a vulnerability**).
- Include the affected component (backend API, archive extraction, optical drive commands, Docker setup, or userscript) and steps to reproduce.
