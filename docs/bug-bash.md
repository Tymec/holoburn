# Bug bash guide

For anyone (a person or an AI agent) who tests HoloBurn as a user. Everything runs on the mock drive
(`docs/specs/mock-drive.md`): it never touches a real drive and never burns.

## Start

You need Docker and the image: `docker build -t holodisc-test .`

```
python scripts/mock_assets/make_assets.py      # once: test files in scripts/mock_assets/out/
scripts/bugbash/run.sh 1 mid-project           # tester 1: http://127.0.0.1:8767, controls on /mock
scripts/bugbash/run.sh 1 --stop                # done: removes the container and its data
```

Each tester has their own number, so a container, a port (8766 + number) and a data volume of their own.
`run.sh` without arguments lists the scenarios. Building a disc writes a full 4.7 GB image (25 GB for BD-R): use DVD
presets, use **Clean ISOs**, and run few testers at once.

## Your brief

One scenario, one area of the app, and the test files. `scripts/mock_assets/catalogue.json` says for every file which
tab it is for, what to try with it and whether the import must be refused.

| Area | Good scenarios | Look at |
|---|---|---|
| First use | `fresh-install` | can a newcomer get from nothing to a disc, does every empty state say what to do next |
| 3D Hologram, Tilt | `mid-project` | import, layout, preview against the built disc, Rebuild |
| 2D Art, Zoetrope | `mid-project`, `cd-spindle` | sizes, frame counts, CD limits |
| Mixtape | `power-user` | adding, order, a full disc, rebuild |
| Burn flow | `blank-dvd-r`, `bd-r-user`, `ud03-tray-fails` | confirm texts, cancel, wrong disc, a drive that cannot close |
| Batches and history | `power-user`, `empty-spindle` | counts after good, failed, cancelled and refused burns |
| Drive & Calibrate | `fresh-install`, `cd-spindle`, any `wizard-*` | each step, going back, errors |
| Settings, presets, backup | `power-user`, `everything-broken` | odd values, long names, upload of a broken preset |

## Rules

- Use only the web page, and `/mock` for the drive (insert a disc, open the tray, arm a fault, set the speed). No API
  calls, no assistant (MCP) tools, never a real HoloBurn or a real drive.
- Reset with the scenario button on `/mock`, not by deleting files.
- Check every area at 1440x900 and 390x844 at least, and once at 1024x768 and 768x1024.
- Check dark and light, and one other colour scheme in Settings.
- Stop after about 50 actions and report.

## What counts

Wrong behaviour or a wrong count. Text that wraps badly, overflows, is cut or overlaps. Buttons that do nothing or give
no feedback. Confusing or contradictory wording. Flows that dead-end. Errors that do not say what to do. Anything that
suggests a real burn or a real disc where none happened.

## Report

One report per finding, from [`report_template.md`](../scripts/bugbash/report_template.md). Try it a second time from a fresh scenario before
you write "certain". Screenshots show only the problem, PNG, at most 1000 px wide, named
`<area>-<short-name>-<viewport>-<theme>.png`; for a state bug one before and one after.

End with a line per area you checked and found fine, so nobody checks it again.
