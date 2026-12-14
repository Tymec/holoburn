# Render worker

Building a disc image is heavy work for a small server. A worker is a second container on a faster PC that does it instead. One test disc took 7.5 to 10 minutes on a 2-core server and 41 seconds on a 16-thread desktop.

You don't need one if HoloBurn already runs on a fast machine. The drive stays connected to the HoloBurn server either way.

## What the worker does

- Builds ISOs.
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

3. Press **Find Workers on My Network**, then **Use** next to your PC. It should say **Token matches**. **Use** saves the address, turns the worker on and tests the connection.
4. If you type the address yourself instead, such as `http://192.168.1.50:8766`, turn on **Use the worker when it is reachable** and press **Test Connection**.

The next build says `Rendering on desktop` in the console.

## What happens when the PC is off

HoloBurn does the work itself. The same happens when the worker is busy or fails during a job. The console tells you why.

## Keep both up to date

**Update the worker and HoloBurn together.** HoloBurn compares the rendering code of the two, and uses the worker for views and depth only when it is the same version. ISO builds still go to the worker, and the rest runs on the server until you update. On the PC, pull the new image, remove the old container with `docker rm -f holoburn-worker`, and run the command from step 2 again.

## Problems

| What you see | What to do |
|---|---|
| The search finds nothing | Enter the network by hand, such as `192.168.1.0/24`. Check that the PC's firewall allows port 8766. |
| **Different token** | Start the worker again with the command from **Set Up the Worker**. |
| Views or depth still run on the server | The worker is from another version. Update it, as described above. |
| Builds still run on the server | Check the checkbox from step 5, and read the first lines in the console. |

The first time the worker estimates depth, it downloads the depth model (about 27 MB) and keeps it in `/home/worker/.cache/holoburn-worker`. To keep it when you recreate the container, add `-v holoburn-worker-cache:/home/worker/.cache/holoburn-worker` to the command. The folder must be writable by user 1000.

The worker uses plain HTTP and a shared token. Keep it on your own network or a VPN.

Options and running it without Docker are described in the [worker README](../../worker/README.md).
