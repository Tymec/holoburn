# Mock assets

Fake, licence-free test assets for the mock drive and the bug bash (`docs/specs/mock-drive.md`, section 5).
Everything is made by code (numpy, Pillow, trimesh, ffmpeg): no downloads, nothing from anybody else. About 20 MB,
generated in about 3 seconds, the same bytes every run (`MANIFEST.sha256` lists the hashes).

```
python scripts/mock_assets/make_assets.py                  # -> scripts/mock_assets/out/ (git-ignored, cleared first)
python scripts/mock_assets/make_assets.py --out /tmp/x     # somewhere else
python scripts/mock_assets/make_assets.py --update-catalogue   # also rewrite catalogue.json (needs ffmpeg)
```

Or in the image (it has everything):
`docker run --rm -v "$PWD:/w" -w /w --entrypoint python holodisc-test:latest scripts/mock_assets/make_assets.py`

`catalogue.json` lists every asset: id, file(s), kind, size, a one-line suggested scenario, the HoloBurn tab it
exercises, how it imports (`library`, `library+depth`, `compound:stereo|tilt_set|video` or `mixtape`) and whether the
import must succeed (`expect`: `broken.obj` must be refused). Start from a scenario, then change one thing.
Without ffmpeg the MP3, FLAC tone and MP4 are skipped.
