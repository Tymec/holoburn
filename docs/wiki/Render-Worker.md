# Render worker

Building a disc image is heavy work for a small server. A worker is a second container on a faster PC that does it instead. One test disc took 7.5 to 10 minutes on a 2-core server and 41 seconds on a 16-thread desktop.

You don't need one if HoloBurn already runs on a fast machine. The drive stays connected to the HoloBurn server either way.

## Set it up

You need a PC with Docker on the same network. It should have an x86-64 processor. ARM works, but slowly.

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

3. Press **Find Workers on My Network**, then **Use** next to your PC. It should say **Token matches**. You can also type the address yourself, such as `http://192.168.1.50:8766`.
4. Press **Test Connection**.
5. Turn on **Render ISOs on the worker when it is reachable**.

The next build says `Rendering on desktop` in the console.

## What happens when the PC is off

HoloBurn builds the image itself. The same happens when the worker is busy or fails during a build. The console tells you why.

## Keep both up to date

Update the worker when you update HoloBurn. On the PC, pull the new image, remove the old container with `docker rm -f holoburn-worker`, and run the command from step 2 again.

## Problems

| What you see | What to do |
|---|---|
| The search finds nothing | Enter the network by hand, such as `192.168.1.0/24`. Check that the PC's firewall allows port 8766. |
| **Different token** | Start the worker again with the command from **Set Up the Worker**. |
| Builds still run on the server | Check the checkbox from step 5, and read the first lines in the console. |

The worker uses plain HTTP and a shared token. Keep it on your own network or a VPN.

Options and running it without Docker are described in the [worker README](../../worker/README.md).
