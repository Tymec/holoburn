# Security

**HoloBurn has no login until you set one.** Until then, anyone on your network who can open the page can use it, burn discs and delete your work.

There are two locks, and both are optional. You find them in **Settings > Security**.

![The Site Password and Burn PIN cards in Settings > Security](../assets/wiki-security.webp)

| Lock | It stops | Set it if |
|---|---|---|
| **Site Password** | Strangers opening HoloBurn at all | Other people use your network |
| **Burn PIN** | Burns you didn't approve yourself | An AI assistant or a script uses HoloBurn |

## Site password

Type a password of at least 8 characters twice and press **Set Password**. Every browser now has to log in. A login lasts 30 days. Changing the password logs out all other browsers, and the wrong-password limit no longer treats them as known.

- **Assistants and scripts** keep using their [keys](AI-Assistants.md#keys-and-access). Calls without a key are refused.
- **The Sketchfab script** asks once for a key. Create a **Script (REST)** key with **Full Access** and paste it. To change it later, choose **Set HoloBurn Key** in the userscript menu of your browser.
- **The render worker** needs no change.
- **Monitoring tools** can use `/healthz`. It answers `{"ok": true}` without a login and shows nothing else.

After five wrong passwords, HoloBurn makes that computer wait before the next try, up to 15 minutes.

## Burn PIN

Type 4 to 12 digits twice and press **Set PIN**. Six or more are better. Simple ones such as 1234 are refused.

- Approving a burn request from an assistant or a script now needs the PIN. You approve it **only in HoloBurn**. The burn form inside your agent is no longer used, so the PIN never passes through the assistant.
- An eject request writes nothing and needs no PIN. You can still confirm it in your agent's form.
- **PIN for Every Burn** also asks when you start a burn yourself. Leave it on. If you turn it off and have no site password, a program that calls HoloBurn without a key can burn without the PIN.

Never type the PIN into a chat with an assistant.

## What they don't stop

- Someone who can write to the `data` folder or run Docker commands on the server. They can reset both. This includes an assistant that you let use Docker on that machine.
- Someone at a browser that is already logged in.
- Someone listening on the network. HoloBurn uses plain HTTP, so the password isn't encrypted on its way.

## Requests from other websites

A web page you visit can try to send commands to HoloBurn through your browser. HoloBurn refuses changes that come from another website, with or without a site password. Programs that aren't a browser, such as curl and your scripts, keep working. The Sketchfab script may still import a model, and nothing else.

If your own HoloBurn page answers "refused" (403) behind a reverse proxy, the proxy hides the address you opened. Let it pass on the `Host` header (or set `X-Forwarded-Host`), or set `HOLOBURN_PUBLIC_URL` to that address.

## Use it away from home

Don't open the port to the internet, even with a password. Use one of these:

- **A VPN** into your home network. This is the simplest safe way.
- **A reverse proxy with HTTPS** that also asks for a password. Set `HOLOBURN_PUBLIC_URL` to its address. See [Settings](Settings.md#container-settings).

To allow only the machine that HoloBurn runs on, change the port line in `docker-compose.yaml` to `"127.0.0.1:8765:8765"`.

## If you forgot it

Run this on the server. The first file clears the password and the second clears the PIN, so create only the one you need.

```bash
docker exec holoburn touch /data/reset-site-password
docker exec holoburn touch /data/reset-burn-pin
docker restart holoburn
```

HoloBurn removes the lock when it starts and deletes the file. Then set a new one right away.

Both are stored as hashes in `data/site_auth.json`. They aren't part of **Download Backup (.zip)**.

To report a security problem, see [SECURITY.md](../../SECURITY.md).
