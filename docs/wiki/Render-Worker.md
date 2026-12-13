# Render worker

Building an ISO is heavy work. A worker is a small container on a faster PC that does it for HoloBurn. One test disc took 7.5 to 10 minutes on a 2-core server and 41 seconds on a 16-thread desktop.

If the worker is off, busy or fails, HoloBurn builds the ISO itself.

## Set it up

1. In HoloBurn, go to **Settings > Assistants & Worker** and press **Generate Token**.
2. Press **Set Up the Worker** and run the command it shows on the PC. It looks like this:

   ```bash
   docker run -d --name holodisc-worker --restart unless-stopped \
     -p 8766:8766 \
     -e HOLODISC_WORKER_TOKEN=<token> \
     ghcr.io/tymec/holodisc-studio-worker:latest
   ```

3. Back in HoloBurn, enter `http://<pc-address>:8766`, or press **Find Workers on My Network**.
4. Press **Test Connection**, turn on **Render ISOs on the worker** and save.

The worker uses plain HTTP, so keep it on your own network or a VPN.

Options, running it without Docker and the protocol are in the [worker README](../../worker/README.md).
