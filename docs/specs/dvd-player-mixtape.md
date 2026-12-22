# Mixtape that plays in a DVD player

Status: the backend core is built (`app/dvd_video.py`, `tests/test_dvd_video.py`) and checked on small image files. It is in the
Mixtape tab, the REST API and MCP, and the Docker image has `dvdauthor`. No disc has been burned or tried in a player yet.

## In short

A normal Mixtape is a data disc: computers read it, most DVD players don't. This option adds a real DVD-Video part to
the same ring, so a stand-alone player starts playing when the disc goes in.

- **Music** becomes one title with one chapter per song, so "next" and "previous" skip songs. The TV shows a still with
  the song's number and name. Sound is Dolby Digital (AC-3).
- **Videos** are converted to DVD video, one title each, and play after the music.
- **The original files** can stay on the same disc, so a computer still gets the MP3 or FLAC.
- **Cost to the picture:** about 410 MB for 24 songs (96 minutes), which is a ring about 2 mm wide, plus about 0.5 MB of
  extra file system at the hub (under 0.01 mm).
- **Only DVD-sized discs.** Not CD, not Blu-ray.
- Whether a given player likes a home-burned DVD-R with a hologram on it can only be found by trying.

## What players need, and how sure we are

Marks: **spec** = written in a standard, **report** = what others say or reverse-engineered, **guess** = our own
reasoning, untested.

| Point | What we do | Mark |
|---|---|---|
| DVD-Video uses a "UDF Bridge": UDF 1.02 (ECMA-167) and ISO 9660 over the same data ([ECMA TR/71](https://ecma-international.org/publications-and-standards/technical-reports/ecma-tr-71/)) | Write both | spec |
| UDF anchor at sector 256; a second one at the last sector N or at N-256 ([UDF](https://en.wikipedia.org/wiki/Universal_Disk_Format), [an implementation](https://docs.rs/crate/oxideav-dvd/0.0.2/source/src/udf.rs)) | 256 and N-256 (the last sector holds the disc ID) | spec |
| Players find files through UDF, plain File Entries only (UDF 1.02) | Yes | spec |
| The IFO files hold sector pointers to the VOBs, the BUP and each title set ([IFO format](https://dvd.sourceforge.net/dvdinfo/ifo.html), [VMG](https://dvd.sourceforge.net/dvdinfo/ifo_vmg.html)) | Place every VIDEO_TS file exactly where its IFO says, one contiguous block | report (reverse-engineered) |
| An IFO and its BUP should not share a 32 KB ECC block, so one scratch cannot take both | dvdauthor leaves the gap (BUP at +29 sectors); the block starts on a 16-sector boundary | report |
| `genisoimage -dvd-video` derives the same padding from the IFOs ([source](https://sources.debian.org/src/cdrkit/)) | Same idea, our own code (nothing copied) | report |
| VOBs may lie anywhere on the disc, also at the rim | Rim by default. No report either way was found; films use the whole radius. Cheap discs are weakest at the rim | guess |
| AC-3, LPCM or MP2 audio; NTSC players need not decode MP2 | AC-3, 48 kHz stereo | spec |
| PAL discs often fail on NTSC-only players; many PAL players accept NTSC | PAL by default, NTSC as an option | report |
| A region code is not needed | Region free | spec |
| Some older players refuse DVD-R because of its book type, which cannot be changed on DVD-R ([book type](https://en.wikipedia.org/wiki/Book_type), [forum report](https://forum.videohelp.com/threads/225218-bitsetting-for-dvd-r)) | Nothing we can do; try the player | report |
| Sectors that belong to no file hold hologram bytes, not zeros | Players read what UDF points to, so this should not matter | guess |

## Sector map

N is the disc's size in sectors (2 KiB each; 2,295,104 on a DVD-5 with the default preset).

| LBA | Contents |
|---|---|
| 0-15 | zeros |
| 16-18 | ISO 9660 volume descriptor, Joliet descriptor, terminator |
| 19-21 | BEA01, NSR02, TEA01 (tells a reader there is UDF) |
| 32-47 | UDF main volume descriptors (primary, implementation use, partition, logical volume, unallocated space, terminator) |
| 48-63 | the reserve copy |
| 64-65 | logical volume integrity descriptor, terminator |
| 66-255 | ISO 9660 and Joliet path tables and folders |
| 256 | UDF anchor |
| 257 to N-258 | UDF partition: file set descriptor (257), terminator, then one sector per folder entry, the folder lists, and one sector per file entry. File data and the hologram lie in the rest of it |
| N-257 | second anchor (N-256 counted from the last sector) |
| N-256 to N-17 | untouched hologram bytes |
| N-16 to N-1 | disc ID, as before |

- If the ISO 9660 folders don't fit in 66-255 (thousands of files), they go right after the UDF structures.
- The **VIDEO_TS block** starts on a multiple of 16. Outer ring or both rings: as close to N-257 as it fits. Inner
  ring: right after the metadata.
- Inside the block the offsets come from the IFOs. For one title set:

| Offset | File |
|---|---|
| 0 | `VIDEO_TS.IFO` |
| 29 | `VIDEO_TS.BUP` |
| 32 | `VTS_01_0.IFO` |
| 38 | `VTS_01_1.VOB` (more VOBs follow, 1 GB each) |
| end | `VTS_01_0.BUP` |

  The offsets are read from the IFOs each time, not fixed. The small gaps inside the block are written as zeros.
- Other files (the originals, a guide) follow the ordinary Mixtape ring rules around the block. `AUDIO_TS` exists and is
  empty. Every file is listed by UDF, ISO 9660 and Joliet, pointing at the same sectors, so the originals are visible
  whichever one a computer mounts.

**Collisions.** Nothing outside this map is written. The disc ID keeps its 16 sectors. The hologram keeps every byte
outside the metadata at the hub, the file rings and the one sector at N-257. With "inner ring" only, that one sector lies
in the picture's outer area: a 2 KB speck near the rim.

**What it costs the picture.** An ordinary Mixtape's metadata is under 30 sectors. This one starts at about 270-300
sectors: the UDF anchor's fixed place at 256 and one sector per file. That is about 0.5 MB, or 0.007 mm of radius at the
hub (24.000 to 24.007 mm). The ring rules (`ring_room`, the overlap check) must use this larger figure.

## Music

- All songs make **title 1**, in list order, **one chapter per song**, at most 99 songs.
- Each song is padded with silence to a whole GOP (under 0.61 s), because a chapter can only start at a navigation
  pack and ffmpeg writes those at GOP starts. There is therefore no gap longer than that, but gapless albums are not
  quite gapless.
- The picture is a generated still: "3 / 24" and the file name, drawn with Pillow. No artwork yet.
- Audio: **AC-3 48 kHz stereo, 256 kbit/s** (192, 384 and 448 also accepted). LPCM would be 3-4 times larger.
- Size, measured with stills: about 71 kB per second at 256 kbit/s, 66 kB at 192 kbit/s (the DVD stream costs far
  more than the sound alone).

| 24 songs of 4 minutes | Size |
|---|---|
| DVD part, AC-3 256 | about 410 MB |
| DVD part, AC-3 192 | about 380 MB |
| Original MP3 320 kbit/s beside it | about 230 MB more |
| Both, 256 | about 640 MB: a ring from 54.6 to 58 mm (410 MB alone: 55.9 to 58 mm) |

## Video files

- Each video is its own title after the music, with its own sound (silence if it has none).
- MPEG-2, PAL 720x576 at 25 fps or NTSC 720x480 at 29.97 fps, 16:9 or 4:3, letterboxed or pillarboxed to fit.
- 5000 kbit/s by default (500-8000), about 40 MB per minute with sound.
- The disc plays title 1, 2, 3 and then stops. No menu.

## Limits

- DVD sizes only (DVD-5 and smaller discs, not dual layer, CD or BD: not tried).
- 99 songs in the music title, 99 titles.
- The VIDEO_TS block counts against its ring's size limit; `build_dvd_plan` refuses when it does not fit.
- Converting needs free space of about twice the DVD part, in a work folder that is not a RAM disk. 96 minutes of music
  takes a few minutes on a small machine; video takes roughly its own length or less.
- Always splice into a freshly generated ISO. Splicing a second time leaves old sectors behind in the picture.

## Tools

| Tool | Licence | Size | Note |
|---|---|---|---|
| `dvdauthor` (Debian package, 0.7.2) | GPL-2.0-or-later | 635 KB installed; with `--no-install-recommends` no other package on a system that has `ffmpeg` | to add to `Dockerfile` and to the list in `THIRD-PARTY-NOTICES.md` |
| `ffmpeg`, `ffprobe` | already in the image | | |
| Pillow | already a Python dependency | | |

`dvdauthor` runs as a separate program. The UDF writer is our own code; no GPL source was copied.

## For the UI task

- Call `dvd_video.build_video_ts(media, work_dir, tv=, aspect=, ac3_kbps=, video_kbps=, cancel=, log=)`, then
  `dvd_video.splice_dvd_mixtape_into_iso(iso, video_ts, originals, zone=, outer_max_mb=, inner_max_mb=, disc_id=, ...)`.
  Delete the work folder afterwards. Gate the option on `dvd_video.tools_available()` and a DVD preset.
- The layout preview, ring limits and overlap check must use the DVD part's size (not the originals') and the larger
  metadata area. The size is only exact after converting: estimate with the figures above, check again after.
- Ask whether to keep the originals (default yes when they fit).

Suggested wording:

| Control | Text |
|---|---|
| Checkbox | **Also play in a DVD player** |
| Help under it | Adds a DVD-Video copy of your music and videos. The disc starts by itself; each song is a chapter. Uses more of the disc: about 4 MB per minute of music. |
| TV system | **PAL** (Europe and most of the world) / **NTSC** (North America, Japan) |
| Picture shape | **Widescreen 16:9** / **4:3** |
| Checkbox | **Keep the original files for computers** |
| Not available | Needs a DVD preset. / Needs dvdauthor, which is not installed. |

## Manual test on a real player

Burn a test disc with 3 songs (one with a non-Latin name), one video and the originals, outer ring. Note the player's
make and model.

1. Disc goes in: playback starts by itself, no "bad disc".
2. TV shows "1 / 3" and the name; sound plays.
3. Next and previous jump between songs, and the picture changes with them.
4. After song 3 the video plays, with sound, right shape (circles stay round), then the player stops.
5. Seek and fast forward work; no stutter near the end of the video (the rim).
6. A computer (Windows, macOS, Linux) shows `VIDEO_TS` and the originals; the files open. VLC plays the disc.
7. The hologram looks as it did without this option.
8. Repeat with the inner ring and, if there is one, a second older player.
9. A full disc (24 songs) once, to test the rim.

## Checked so far (files only)

On small images filled with random bytes: `lsdvd` and ffmpeg's `dvdvideo` input (both libdvdread) list and play the
titles and chapters; `udfinfo` and 7-Zip read the UDF; `xorriso` reads ISO 9660 and Joliet; every file is identical
through UDF, ISO 9660 and the source; changed sectors are only the claimed ones; the disc ID still reads. PAL and NTSC.
7-Zip reports a "headers error": it looks for the second anchor by skipping zeros only, and hologram bytes come before
it. A blank disc image from `mkudffs` passes; ours passes too once that gap is zeroed.

Not checked: any real disc or player, Windows or macOS mounting.
