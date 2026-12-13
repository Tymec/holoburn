# Troubleshooting

## The drive isn't found

The header shows `/dev/sr0 missing` when the container can't see the drive.

- Run `lsscsi -g` on the host. If the drive isn't there, the problem is the cable, USB port or host.
- Check the `devices:` entries in `docker-compose.yaml`. The `/dev/sg*` number can change after a reboot or when you plug in another device.
- Recreate the container after you connect a USB drive: `docker compose up -d --force-recreate`.

## Calibration fails

- Pass the drive's `/dev/sg*` node to the container, and check that the number is right.
- The container needs `cap_add: SYS_NICE`.
- Try a read speed of `4x` on the step that failed.
- If it still fails, the drive may not support the timing reads. Please [send a drive report](https://github.com/Tymec/holodisc-studio/issues/new?template=drive_report.yml) with the raw disc-probe output.

## I can't see anything on the disc

- Use one bare light in a dark room. See [Burning and viewing](Burning-and-Viewing.md).
- Tilt the disc slowly. The picture only shows within a narrow range of angles.
- Check the Media ID. Discs other than Verbatim AZO can be much dimmer.

## The picture is dim

- Use fewer views. Three is brighter than seven.
- Use the Dark Field grating and a shader with strong contrast.
- Burn at 2x.

## The picture is blurry or bent

The disc preset doesn't match your discs. [Calibrate](Calibration.md) with a disc from the same spindle.

## The depth is inside out

- From a photo: switch **Depth Map Black = Near**.
- Everything else: switch **Swap L/R Eyes**.

## The build stops or runs out of memory

Large models need more memory than the 1.5 GB in the example. Raise `mem_limit`, reduce the mesh in the Asset Library, or use a [render worker](Render-Worker.md).

## Builds are slow

A small server can take around 10 minutes for one ISO. A [render worker](Render-Worker.md) on a desktop PC does the same job in under a minute.

## Something else

[Open a bug report](https://github.com/Tymec/holodisc-studio/issues/new?template=bug_report.yml) and include the output of `docker logs holodisc`.
