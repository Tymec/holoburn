# Command line

`holoburn` is a small program for the terminal. It can import files, build discs, download ISOs and ask for burns, on the same machine or across the network. It suits scripts and people who prefer typing.

## Install it

You need Python 3.11 or newer and [pipx](https://pipx.pypa.io).

```bash
pipx install "git+https://github.com/Tymec/holoburn#subdirectory=cli"
```

It is a single file without dependencies, so you can also download `holoburn.py` from the [cli folder](../../cli/README.md) and run it with `python3 holoburn.py`.

## Log in

1. In HoloBurn, go to **Settings > Assistants & Worker**, press **+ New Key** and choose **Script (REST)**. Choose **Full Access** if you want to build discs.
2. Run this and paste the address and the key:

```bash
holoburn login
```

The key is saved in `~/.config/holoburn/config.json`, readable only by you. `holoburn logout` removes it. In scripts you can set `HOLOBURN_URL` and `HOLOBURN_KEY` instead.

## From model to disc

```bash
holoburn library import queen.glb --name "Chess queen"
holoburn generate hologram --library ASSET_ID --name queen-01 \
  --preset verbatim-dvd-r-azo-43533 --set pitch=10 --wait
holoburn iso list
holoburn burn ISO_ID
```

The import prints the `ASSET_ID`, and `iso list` shows the `ISO_ID`.

## Commands

| Command | What it does |
|---|---|
| `holoburn library list` | Lists your assets. |
| `holoburn library import FILE` | Adds a model or image. |
| `holoburn generate KIND` | Builds a disc. The kinds are `hologram`, `tilt`, `art2d` and `zoetrope`. |
| `holoburn job status` | Lists the jobs, or shows one if you add its ID. |
| `holoburn job wait JOB_ID` | Follows a job until it ends. `job cancel` stops it, but not a burn that is writing a disc: cancel that in HoloBurn. |
| `holoburn iso list` | Lists the finished ISOs. |
| `holoburn iso download ISO_ID -o disc.iso` | Saves an ISO to your computer. |
| `holoburn drive info` | Shows the drive and the disc in it, and which burn a used disc is ([Disc ID](Disc-ID.md)). |
| `holoburn burn ISO_ID` | Checks the ISO and the drive. Burns nothing. |

Add `--help` to any command to see its options. `--set name=value` passes settings that have no option of their own, and you can repeat it. The names are the same as in the [REST API](REST-API.md).

## Burning

`holoburn burn` only checks by default. It tells you whether the ISO and the disc fit together, whether a write-once disc is already used and whether the drive answers.

With `--real` it **asks** for a burn. The burn starts only after you press **Approve & Burn** in HoloBurn, with your [Burn PIN](Security.md#burn-pin) if you set one.

```bash
holoburn burn ISO_ID --real --speed 2 --wait
```

`--wait` waits for your answer and then follows the burn.

## In scripts

`--json` prints JSON. Progress messages go to the error output, so they don't mix with it. The exit code tells you what happened:

| Code | Meaning |
|---|---|
| 0 | It worked. |
| 1 | HoloBurn refused the request, or another error. |
| 2 | The command was typed wrong. |
| 3 | HoloBurn can't be reached. |
| 4 | The key was rejected. |
| 5 | A job failed or was cancelled. |
| 6 | The burn wasn't approved. |
| 7 | The burn check found a problem. |
