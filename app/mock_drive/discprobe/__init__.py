"""The fake disc-probe (docs/specs/mock-drive.md, section 3.4): `python -m mock_drive.discprobe -- <real command>`.

MockBackend.job_command() puts the real command line (`python3 -m discprobe geo --drive /dev/sr0 ...`) after "--".
Subcommands: info, random, timing, geo (the DVD angle ladder, and the BD angle method with `--media bd`), disexport.
Results go where the real tool writes them (`results/geo-<dev>-<stamp>/summary.json`, `results/timing-...`), in the
layout `bdr_calibration` and the app read, from captured real runs (fixtures/). Faults: geo_medium_error, disk_full.
"""
