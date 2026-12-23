# Render worker

Building a disc image is heavy work for a small server. A worker is a second container on a faster PC that does it instead. One test disc took 7.5 to 10 minutes on a 2-core server and 41 seconds on a 16-thread desktop.

You don't need one if HoloBurn already runs on a fast machine. The drive stays connected to the HoloBurn server either way.

## What the worker does

- Builds ISOs. CD images are the exception: they are always built on the server.
- Renders the views of a 3D model or a Gaussian splat for a hologram.
- Estimates depth for a photo with the **local** AI depth engine.

Model and splat views, and local depth, mostly save work on the server. They are not much faster for one disc.

## Set it up

You need a PC with Docker on the same network. It can be x86-64 or ARM64. The point of a worker is speed, so pick one that is faster than your server.

![The render worker card in Settings](../assets/wiki-worker.webp)

1. In HoloBurn, go to **Settings > Assistants & Worker** and press **Generate Token**.
2. Open **Set Up the Worker**, copy the command and run it on the PC. It already contains your token and looks like this:

   ```bash
   docker run -d --name holoburn-worker --restart unless-stopped \
     -p 8766:8766 \
     -e HOLOBURN_WORKER_TOKEN=<token> \
     -e HOLOBURN_WORKER_NAME=desktop \
     ghcr.io/tymec/holoburn-worker:latest
   ```

3. Press **Find Workers on My Network**, then **Use** next to your PC. It should say **Answers as paired**. Check that the address is your PC's: the label means that the worker gave the right answer for your token, not which device it is. **Use** saves the address, turns the worker on and tests the connection. For a worker that is not paired it asks first, because HoloBurn sends your token to that address.
4. If you type the address yourself instead, such as `http://192.168.1.50:8766`, turn on **Use the worker when it is reachable** and press **Test Connection**.

The next build says `Rendering on desktop` in the console.

## What happens when the PC is off

HoloBurn does the work itself. The same happens when the worker is busy or fails during a job. The console tells you why.

## Keep both up to date

**Update the worker and HoloBurn together.** HoloBurn compares the two builds. When they differ, **Settings > Assistants & Worker** and the console say **Worker is out of date**. It uses the worker for views and depth only when their rendering code is the same. ISO builds still go to the worker, and the rest runs on the server until you update. A full-disc picture and mirrored copies are only sent to a worker that reports the same version, so a worker run without the image does not get them.

By hand: on the PC, pull the new image, remove the old container with `docker rm -f holoburn-worker`, and run the command from step 2 again.

### Let the PC update it

On a Linux PC, a small updater checks every 15 minutes. It makes the container again only when there is a new image, keeps your settings and token, and waits while the worker has a job. If the new worker does not start, the old one comes back.

1. Run these on the PC:

   ```bash
   mkdir -p ~/.local/bin ~/.config/systemd/user
   src=https://raw.githubusercontent.com/Tymec/holoburn/main/worker
   curl -fsSL $src/holoburn_worker_update.py -o ~/.local/bin/holoburn-worker-update
   chmod +x ~/.local/bin/holoburn-worker-update
   curl -fsSL $src/holoburn-worker-update.service -o ~/.config/systemd/user/holoburn-worker-update.service
   curl -fsSL $src/holoburn-worker-update.timer -o ~/.config/systemd/user/holoburn-worker-update.timer
   systemctl --user daemon-reload
   systemctl --user enable --now holoburn-worker-update.timer
   ```

2. To also update while you are logged out, run `loginctl enable-linger`.

The updater follows the tag your container was started with:

- `:1.8` gets fixes for version 1.8. For a newer version, switch the tag once.
- `:latest` gets every release.
- `:edge` gets every change on the `main` branch, before it is released. Use it if you build HoloBurn from `main` yourself. It is for x86-64 PCs only.

To switch the tag, run this once:

```bash
~/.local/bin/holoburn-worker-update --image ghcr.io/tymec/holoburn-worker:edge
```

If you want **Set Up the Worker** to show `:edge` too, set `HOLOBURN_WORKER_TAG=edge` for HoloBurn (with Compose, in the `.env` file).

## Problems

| What you see | What to do |
|---|---|
| The search finds nothing | Enter the network by hand, such as `192.168.1.0/24`. Check that the PC's firewall allows port 8766. |
| **Different token** | Start the worker again with the command from **Set Up the Worker**. |
| **Worker is out of date** | Update the worker, as described above. If the worker is newer than HoloBurn, update HoloBurn. |
| Views or depth still run on the server | The worker is from another version. Update it, as described above. |
| Builds still run on the server | Check the checkbox from step 4, and read the first lines in the console. |

The first time the worker estimates depth, it downloads the depth model (about 27 MB) and keeps it in `/home/worker/.cache/holoburn-worker`. To keep it when you recreate the container, add `-v holoburn-worker-cache:/home/worker/.cache/holoburn-worker` to the command. The folder must be writable by user 1000. A volume that an older worker image made belongs to root. Fix it once with `docker run --rm -u root -v holoburn-worker-cache:/c ghcr.io/tymec/holoburn-worker:latest chown -R 1000:1000 /c`.

The worker uses plain HTTP and a shared token. Keep it on your own network or a VPN.

Options and running it without Docker are described in the [worker README](../../worker/README.md).
