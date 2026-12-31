# Discs that play natively: Blu-ray movie and audio CD

Status: December 2026. The code is written up to CD-4 for audio CDs, and BD-1 to BD-4 and the server and MCP part of
BD-5 for movies, with AVCHD on a DVD (BD-3) in the same server and MCP part (see "Build order"). Movies have no
UI yet. No disc has been burned or
tried in a player, and nothing here has run on a real drive.

The wish: a disc with a picture on it that a normal player also plays, with no computer. Two cases: **A**, a movie on a
BD-R for a PS3 and stand-alone Blu-ray players; **B**, music on a CD for a CD player or car stereo. The same idea for
DVD-Video is already built, see [`dvd-player-mixtape.md`](dvd-player-mixtape.md).

## In short

| What | Verdict | Why |
|---|---|---|
| **B1.** Audio tracks first, picture as the last data track, one session | **GO to build, NEEDS A TEST DISC** | Allowed by the CD standard. Old players may play the picture as noise after the last song |
| **B2.** CD-Extra (picture in a second session) | **NO-GO for now** | Safest for old players, but loses a ring about 1 mm wide and needs a changed engine layout |
| **B3.** Picture written as an audio track, or hidden in a pre-gap | **NO-GO** | It plays as full-volume noise and can damage speakers |
| **A1.** Blu-ray movie (BDMV) on BD-R | **NEEDS A TEST DISC** | Everything fits on file level. Players, the PS3 included, have mixed reports with home-made discs |
| **A2.** AVCHD on a DVD | **NEEDS A TEST DISC** | Cheap blanks, uses the same new code as A1, but only holds a short film |
| **A3.** MP4 file on a data BD-R, for the PS3 | **GO, works with today's Mixtape** | On Sony's format list. It is a file in a menu, not a movie disc. Reports for BD-R are mixed |
| **A4.** MKV on the PS3 | **NO-GO** | Not on Sony's format list |

**Build B first.** It is smaller, the blanks are cheap, and the rules are clearer.

Marks used below: **spec** = written in a standard or by the maker, **report** = what others say, **guess** = our own
reasoning, untested. **Checked** = tried here on small files.

---

# A) Movie on a BD-R

## What players need, and how sure we are

| Point | What we would do | Mark |
|---|---|---|
| Blu-ray movies on recordable discs are an official use: BD-RE Part 3 v3.0 is for "recording and playback of BDMV contents on BD-RE and BD-R media" ([BDA paper](https://web.archive.org/web/2011/https://www.blu-raydisc.com/Assets/Downloadablefile/BD-RE_Part3_V3.0_WhitePaper_080406-15915.pdf)) | Write a BDMV disc | spec |
| File system for BDMV: UDF 2.50, one partition, a metadata partition, no multisession ([UDF 2.60, 6.16](https://web.archive.org/web/2012/http://www.osta.org/specs/pdf/udf260.pdf)) | New UDF 2.50 writer | spec |
| ISO 9660 is allowed next to UDF, not needed | Leave it out at first | spec |
| UDF anchors in at least two of sectors 256, N-256 and N ([UDF 2.50, 2.2.3](https://web.archive.org/web/2010/http://www.osta.org/specs/pdf/udf250.pdf)) | All three, as on pressed discs | spec |
| BDMV files hold no disc addresses (IFO files on a DVD do), so they may lie anywhere | Same free placement as other Mixtape files | guess |
| Large `.m2ts` files: no rule about their place was found | One contiguous run, starting on a 64 KiB cluster | guess |
| The disc must be closed. Sony: a BD-R from a PC does not play while it can still be added to ([Sony guide](https://helpguide.sony.net/gbmig/ADL31001/egb/3a-BD/playabledf_3abd.html)) | We already burn in one closed go (`-dao`) | spec |

## Copy protection (AACS)

- **Unencrypted video on BD-R is allowed.** The AACS book for recordable discs says a disc may hold "both encrypted Clip
  AV stream files and unencrypted Clip AV stream files" ([0.953, 3.1.1.8](https://aacsla.com/wp-content/uploads/2019/02/AACS_Spec_BD_Recordable_Final_0.953.pdf)). **spec**
- **Pressed discs are different.** They need AACS files and a signed certificate even when the video is not encrypted
  ([pre-recorded book, chapter 7](https://aacsla.com/wp-content/uploads/2019/02/AACS_Spec_BD_Prerecorded_Final_0_953.pdf)). **spec**
  We cannot make those. A player that treats our BD-R as a pressed disc would refuse it. **guess**

| Player | Reports |
|---|---|
| PS3 | Plays: [1](https://forum.imgburn.com/topic/24407-bd-re-50gb-not-read-by-ps3-and-stand-alone/) (an own, authored BD-RE; another user there failed). Fails: [2](https://forum.imgburn.com/topic/14493-first-bd-r-burn-not-working-on-ps3/) (shows in the menu, then hangs; advice was to burn slower), [3](https://forum.imgburn.com/topic/13001-bd-re-in-bdmv-format-works-on-pc-not-on-ps3/) (not seen at all; others in the thread have no trouble) |
| Sony players | BDMV on BD-R plays; some old models first need a [firmware update](https://www.sony.ca/en/electronics/support/articles/00030169). A copied movie file is [not enough](https://www.sony.ca/en/electronics/support/articles/00090460) (both read as search summaries only) |
| OPPO, newer models | A user was told by OPPO that they [refuse unencrypted discs](https://www.vegascreativesoftware.info/us/forum/new-players-won-t-play-your-unencrypted-bluray--97159); Pioneer worked |

No maker's list of accepting players was found. Many reports are about copied films, which can fail for other reasons.

**BD-R or BD-RE:** use BD-R. UDF asks for a spare area and a free-space map on BD-RE (6.16.2), and we burn BD-RE with
`spare:none`. BD-RE is still useful for a cheap first try at the drive.

## Sector map

N is the last sector: 12,219,391 on a 25 GB BD-R. A sector is 2 KiB, a cluster is 32 sectors (64 KiB).

| LBA | Clusters | Contents |
|---|---|---|
| 16-18 | 0 | BEA01, NSR03, TEA01 |
| 32-37 | 1 | main volume descriptors |
| 64-65 | 2 | integrity descriptor, terminator |
| 256 | 8 | anchor |
| 288 on | 9 to about 12 | partition start: metadata file entry, then the metadata file (file set, folders, file entries) |
| ring | | BDMV files and other Mixtape files, each starting on a cluster |
| before N-256 | 1 or 2 | file entry of the metadata mirror, and the mirror itself |
| N-256 | 381,847 | anchor (last sector of this cluster) |
| N-255 to N-250 | 381,848 | reserve volume descriptors |
| N-15 to N-1 | 381,855 | our disc ID (see "BD-4 as built") |
| N | 381,855 | anchor |
| all other clusters | | picture |

This is the layout tsMuxeR writes. It was **checked** on a 5 MB image made here, and only the picture is added.

- The mirror's file entry is required. A second copy of the metadata is **optional** (UDF 2.50, 2.2.13). We would write it:
  it costs one or two clusters and saves the disc if the hub is scratched.
- Metadata must start and grow in steps of 32 sectors. That is exactly our cluster. **spec**
- [libudfread](https://code.videolan.org/videolan/libudfread) 1.2.0 (used by VLC and Kodi through libbluray) looks for an
  anchor at 256, then N, then N-256, and uses the mirror when the main metadata cannot be read. **Checked** in its source.

## Can files sit next to the picture?

**Yes, and BD-R Mixtape already does it.** Our image is a normal 2048-byte-sector file. `_stream_bdr_iso` in
`app/bluray.py` picks user data so that the pits come out right, and the *drive* adds scrambling and error correction.
Every picture cluster is therefore valid data. The one rule is that a cluster belongs wholly to a file or wholly to the
picture (`BD_CLUSTER_SECTORS`).

**What the file system costs the picture:** one cluster is about 72 mm of track. That is half a turn at the hub and a
fifth of a turn at the rim.

| Ring with the film | What lands in the picture | Size |
|---|---|---|
| Outer | clusters 0-12 at the hub | a few turns, about 2 µm of radius |
| Inner | mirror, two anchors, reserve descriptors at the rim | about 5 clusters, one turn, under 1 µm |

Both are far too small to see. **Only the full 25 GB band works**, because the outer anchors must be at the real end of
the disc. The compact band and the 64 MB lab slice cannot hold a BDMV disc. **guess**

## Writing UDF 2.50 ourselves

Possible, by extending the UDF 1.02 writer in `app/dvd_video.py`. The tag, CRC, text and descriptor helpers stay. New:

- NSR03 and revision 2.50 marks, a metadata partition map, metadata file and mirror, file entries that point through it
- nested folders (BDMV/BACKUP/CLIPINF); today's writer has one level
- three anchors, 64 KiB steps, sector counts above the DVD limit in `build_dvd_plan`

**About 300 to 400 new lines plus tests (guess).** tsMuxeR's `iso_writer.cpp` is a good reference and is Apache-2.0. We
cannot just use its ISO: it has no room for the picture. So tsMuxeR makes the BDMV *folder* and we place the files.

## Video and sound formats

From the [BDA BD-ROM paper, 2011](https://web.archive.org/web/2015/https://www.blu-raydisc.com/assets/Downloadablefile/BD-ROM-AV-WhitePaper_110712.pdf). **spec**

| | Allowed |
|---|---|
| Video | H.264 (High or Main, up to level 4.1), MPEG-2, VC-1; up to 40 Mbps, 48 Mbps with everything |
| 1920x1080, 1440x1080 | 23.976p, 24p, 50i, 59.94i |
| 1280x720 | 23.976p, 24p, 50p, 59.94p |
| SD | 720x480 at 59.94i, 720x576 at 50i |
| Sound | Dolby Digital (AC-3) up to 640 kbps, DTS, LPCM, and the HD versions of these |

- **Not allowed:** HEVC, AV1, VP9, 1080p at 25, 30, 50 or 60 fps, and AAC, MP3, FLAC or Opus sound.
- **Copy the video without re-encoding** when it is H.264 with an allowed size, rate, profile and bit rate, and a key frame
  about every second. Many downloaded files fail the last point. Players may still play them, or skip badly. **guess**
- **Sound** is usually AAC in MP4 files and must become AC-3. That is quick.
- **Re-encode** with x264's `bluray-compat` option, level 4.1, 4 slices, 40,000 kbps limit, 30,000 kbit buffer and one key
  frame a second ([forum](https://forum.videohelp.com/showthread.php?p=2164841)). **report**
- 25 fps film can be stored as 50i without losing quality. 30 fps needs 59.94i or 720p59.94. **guess**
- Some players do not support 50 Hz video (BDA paper), so prefer 23.976 or 24.

## How much picture is left on 25 GB

Film of 2 hours. Radii follow the area, from 24 to 58 mm. GB is 10^9 bytes.

| Film | Size | Film in the outer ring: picture | Film in the inner ring: picture |
|---|---|---|---|
| 8 Mbps in total | 7.2 GB (29 %) | 24 to 50.6 mm | 37.1 to 58 mm |
| 15 Mbps in total | 13.5 GB (54 %) | 24 to 43.1 mm | 45.6 to 58 mm |
| 8 Mbps video, AC-3 640, 6 % overhead | 8.2 GB (33 %) | 24 to 49.5 mm | 38.7 to 58 mm |
| 15 Mbps video, same | 14.9 GB (60 %) | 24 to 41.3 mm | 47.3 to 58 mm |
| 25 Mbps video, same | 24.5 GB (98 %) | 24 to 25.3 mm | 57.5 to 58 mm |

8 Mbps is a good default. The inner ring is the safer place for the film, because cheap discs are worst at the rim. **guess**

## Cheaper: AVCHD on a DVD

AVCHD is almost the same folder on a normal DVD. The PS3 and most Blu-ray players take it, those with the AVCHD logo for
sure. DVD players do not. The limit is 18 Mbps ([Wikipedia](https://en.wikipedia.org/wiki/AVCHD)). **report**

- It must be real AVCHD (`--avchd`). A Blu-ray folder on a DVD
  [shows up as a data disc](https://forum.imgburn.com/topic/13550-burning-self-converted-bd5-shows-up-as-data-disc-on-ps3-instead-of-avchd/) on the PS3. **report**
- The 18 Mbps are for everything together. Sound is AC-3 with up to 5.1 channels and 640 kbps, or LPCM, which only professional
  cameras use. Video is H.264 up to level 4.1, in the frame sizes of a Blu-ray. (Same page.) **report**
- Our disc ID uses the last 16 sectors of a DVD, so the anchors go to 256 and N-256. Two of three is enough. **spec**

| Film on a DVD-5, outer ring | Size | Picture |
|---|---|---|
| 30 min at 8 Mbps | 1.8 GB (38 %) | 24 to 47.9 mm |
| 1 h at 8 Mbps | 3.6 GB (77 %) | 24 to 35.1 mm |
| 22 min at 12 Mbps | 2.0 GB (42 %) | 24 to 46.8 mm |

## Plain files on a data BD-R (PS3)

[Sony's list](https://manuals.playstation.net/document/en/ps3/current/video/filetypes.html) has MP4 (H.264 High Profile with
AAC LC), MPEG-2 TS, AVCHD `.m2ts`, AVI, DivX and WMV. **MKV is not on it.** **spec**

- **4 GB limit:** no official limit for discs was found. The known limit comes from FAT32 on USB sticks and the PS3's own
  disk. A 6.7 GB `.m2ts` [played from a DVD](https://www.dvinfo.net/forum/canon-vixia-series-avchd-hdv-camcorders/110078-cant-play-hdv-ps3-when-file-hv20-8gb-size-burned-dvd-r-dl.html). **report**
- Our Mixtape writes ISO 9660, where one extent stops at 4 GiB. Whether the PS3 reads larger files there is unknown, so
  stay under 4 GB.
- Data BD-Rs [do not always work](https://forum.imgburn.com/topic/18008-bd-r-25-blu-ray-burn-with-data-22-gib-does-not-work-on-ps3) on a PS3. **report**

## Tools

None of these is copied into our code. All run as separate programs.

| Tool | Licence | Debian 13 | Use |
|---|---|---|---|
| [tsMuxeR](https://github.com/justdan96/tsMuxer) 2.7.0 | Apache-2.0 | no package | Makes the BDMV or AVCHD folder. Release has a static amd64 program, **no arm64**. Build it from a pinned commit in a Docker stage. An ARM build fix was merged in 2019; we have not tried it. The project is finished: no more updates |
| ffmpeg | already in the image | amd64, arm64 | Convert, and write `.m2ts`. It cannot write the playlist, clip info and index files |
| libbluray-bin | LGPL-2.1+ | amd64, arm64 | `bd_info`, `bd_list_titles`: tests only |
| udftools | GPL-2+ | amd64, arm64 | `udfinfo`: tests only |

Writing the playlist and clip info files ourselves would remove tsMuxeR, but it is more work and easy to get wrong.

---

# B) Music on a CD

## How CDs are made here today

- The engine (`cd-generate`, a separate GPL-3.0 program) writes an ISO of 2048-byte Mode 1 sectors. The *drive* adds sync,
  headers, error correction, scrambling and the pit code. It is not a raw burn.
- `_stage_cd_data_dir` always gives the engine a data folder. Without one it writes an **audio** track.
- We burn with `xorriso -as cdrecord ... -dao -nopad`: one data track, one closed session. xorriso takes
  [exactly one track](https://manpages.debian.org/trixie/xorriso/xorrecord.1.en.html), so it cannot do audio plus data.

## The layout (B1)

One session, written in one go, from the hub outwards:

| Part | Length | Contents |
|---|---|---|
| Lead-in | | written by the drive, lists all tracks |
| Tracks 1 to n | the album | normal audio, 44.1 kHz, 16-bit, stereo; at least 4 seconds each |
| Gap, part 1 | 75 sectors (1 s) | silence, still audio |
| Gap, part 2 | 150 sectors (2 s) | empty data sectors |
| Track n+1 | the rest | picture, Mode 1 data |
| Post-gap | 150 sectors (2 s) | empty data sectors, about 0.01 mm at the rim |
| Lead-out | | written by the drive |

- Audio and data tracks may be mixed, in any order. The gaps are required
  ([ECMA-130, clause 20](https://ecma-international.org/wp-content/uploads/ECMA-130_2nd_edition_june_1996.pdf)). **spec**
- **The picture must be outside, the music inside.** CD players start at the hub with track 1.
- **The engine needs no change (guess).** Make the full-disc picture as today, then keep only the sectors from the start of
  the picture track on. Scrambling is the same in every sector, and the interleave delay does not care about tracks.
  The sector's place on the disc stays the same, so the picture should line up. This is what the test disc must prove.
- No ISO 9660 files fit in the first version: a computer sees the music and a data track with no file system.

## What a CD player does at the end of the music

| Player | What happens | Mark |
|---|---|---|
| Most players since the late 1990s | They see the data flag in the disc's track list and skip or mute the track ([CD-R FAQ 2-5](https://www.cdrfaq.org/faq02.html)) | report |
| Some older players | They ignore the flag and [play the data as screeching](https://en.wikipedia.org/wiki/Mixed-mode_CD), which can damage speakers | report |
| Car stereos and MP3 players | Some may look at the data track first, find no files and show an error | guess |

Usual mixed discs have the data *first*. We found nothing about data *last*, except that it is allowed. It has one benefit:
the listener hears the whole album before any trouble. The app must still warn: **"Very old CD players may play loud
noise after the last song."**

## Why the other ways lose

- **CD-Extra (B2).** Music in session 1, data in session 2. Players only look at the first session, so this is the safest
  ([Blue Book](https://en.wikipedia.org/wiki/Blue_Book_(CD_standard))). But closing the first session costs about 23 MB
  ([CD-R FAQ](https://www.cdrfaq.org/faq02.html)), a blank ring about 1 mm wide. The standard also wants Mode 2 sectors, which
  move our bytes by 8, so the engine would have to change. Keep it as the fallback if B1 fails in the owner's players.
- **Picture as an audio track (B3).** Technically it is even better for the picture: audio is not scrambled and we control all
  2352 bytes of a sector, not 2048 (87 %). The CIRC interleave is still there, but it is known and the engine already has
  such a mode. But the player plays it as noise at full volume. There is no safe trick:
  - an audio track with the data flag set still plays on the old players that ignore the flag, and drives may refuse it
  - audio hidden in a [pre-gap](https://en.wikipedia.org/wiki/Pregap) is heard when the disc plays through

## Tools

| Tool | Licence | Audio plus data in one session? |
|---|---|---|
| [cdrdao](https://manpages.debian.org/trixie/cdrdao/cdrdao.1.en.html) 1.2.5 | GPL-2+ | **Yes.** A text file (TOC) lists audio and Mode 1 tracks with exact gaps. Also has a laser-off run (`simulate`). **Use this** |
| [cdrskin](https://manpages.debian.org/trixie/cdrskin/cdrskin.1.en.html) 1.5.6 | GPL-2+ | **No.** Its library says "SAO sessions with a mix of data and audio are not supported" (libburn 1.5.8, `doc/cookbook.txt`) |
| [wodim](https://manpages.debian.org/trixie/wodim/wodim.1.en.html) 1.1.11 | GPL-2 | Its manual shows it, but it is old and unmaintained |
| libcdio-utils 2.2.0 | GPL-3+ | `cd-info`, for tests only |

All are in Debian 13 for amd64 and arm64 and run as separate programs. cdrdao would be a new burn engine next to
xorriso and growisofs, only for this kind of disc. No raw writing is needed: the drive's normal disc-at-once mode does it.

One detail: cdrdao writes a single gap per track. Put 1 s of silence at the end of the last audio track and a 2 s data gap
(`ZERO`, then `START`) on the picture track. On the disc this is the same 3 s; only the player's clock differs. **guess**

**Drive risk:** a note in cdrdao's own test files (`testtocs/data3.toc`) says one Plextor drive hung when an audio track was
followed by a Mode 1 track. Do a laser-off run on the owner's drive before the first real burn. **report**

## Album length and picture

Picture runs from the given radius to 56.8 mm (built-in presets). The 3 s gap is included, the 2 s post-gap is not.

| Album | 80 min CD: picture from | Ring width | Area left | 74 min CD: picture from | Area left | 80 min as CD-Extra: from |
|---|---|---|---|---|---|---|
| 10 min | 30.5 mm | 26.3 mm | 87 % | 30.9 mm | 86 % | 31.8 mm |
| 20 min | 35.5 mm | 21.3 mm | 75 % | 36.2 mm | 73 % | 36.6 mm |
| 30 min | 39.8 mm | 17.0 mm | 62 % | 40.8 mm | 59 % | 40.9 mm |
| 40 min | 43.8 mm | 13.0 mm | 50 % | 45.0 mm | 46 % | 44.7 mm |
| 45 min | 45.6 mm | 11.2 mm | 44 % | 46.9 mm | 39 % | 46.5 mm |
| 50 min | 47.4 mm | 9.4 mm | 37 % | 48.7 mm | 32 % | 48.3 mm |
| 60 min | 50.7 mm | 6.1 mm | 25 % | 52.3 mm | 19 % | 51.5 mm |
| 70 min | 53.9 mm | 2.9 mm | 12 % | 55.6 mm | 5 % | 54.6 mm |
| 75 min | 55.4 mm | 1.4 mm | 6 % | does not fit | | 56.1 mm |

A normal 40-minute album leaves half of the disc. Above 60 minutes the app should warn that little picture is left.

---

# Build order

One PR per line. After CD-3, and again after BD-4, burn the test disc before doing the UI.

| PR | Slice | Test without a drive |
|---|---|---|
| **CD-1** | Turn songs into CD audio, track list, minutes and radius maths | Unit tests: lengths are whole sectors (2352 bytes), radii match the table above |
| **CD-2** | Cut the picture track out of the full CD image, write the gaps and the cdrdao TOC file | Bytes equal the same sectors of the full image; `cdrdao show-toc`; `cd-info` on a BIN/CUE of the same layout |
| **CD-3** | cdrdao as a burn engine, laser-off run, Docker image, `THIRD-PARTY-NOTICES.md` | Command-line tests and the mock drive. **Built**, see below |
| **CD-4** | "Plays in a CD player" in the Mixtape tab, REST API and MCP, with the noise warning | UI and server tests on the mock drive |
| **BD-1** | UDF 2.50 writer with nested folders, no UI | Tiny images: own reader, `udfinfo`, `bd_info`; compare with a tsMuxeR ISO |
| **BD-2** | tsMuxeR in Docker (amd64 and arm64), rules for copy or re-encode | A 6-second clip: `ffprobe`, `bd_list_titles` |
| **BD-3** | AVCHD on DVD, on top of the DVD Mixtape | Small image, `bd_info`; the picture's bytes outside the ring and file system are unchanged. **Built**, see below |
| **BD-4** | BDMV on BD-R, full band, cluster steps | A cut-down disc size in the tests; file and picture never share a cluster. **Built**, see below |
| **BD-5** | UI, API and MCP for both, with "may not play in every player" | UI and server tests on the mock drive. **Built** for BD-R and DVD, see below |

**CD-3 as built** (`app/audio_cd.py`, `burn_iso` in `app/server.py`, `app/mock_drive/cdrdao.py`):

- `make_audio_cd()` turns a finished CD output and its songs into this kind of disc. The output keeps its full-disc image and
  gets `audio-cd/` (`trackNN.raw`, `picture.bin`, `disc.toc`) and an `audio_cd` part in `meta.json`. No route calls it yet: CD-4.
- The burn always uses cdrdao, whatever engine is asked for. HoloBurn never passes `--eject`, `--reload`, `--overburn` or `--force`.
- **cdrdao can move the tray by itself.** When the disc is not blank it asks for Enter, takes a closed input for a yes, then opens
  and closes the tray. So only a blank CD is accepted (a used CD-RW is refused too), the input stays open with nothing written to
  it, and HoloBurn stops cdrdao when that question appears.
- The disc ID is in the last sectors of the image, so 150 empty sectors come after it. The reader looks there on a CD whose last
  sectors have no ID.
- The laser-off run (`cdrdao simulate`) works on the mock drive only. The app refuses it on a real drive, because a CD-R was
  really written by a laser-off run on 2026-12-19. The run asked for under "Drive risk" is therefore still open.
- CD-TEXT is always asked for (`generic-mmc:0x10`). On a drive that cannot write it, cdrdao may fail at the start. **guess**

**BD-3 as built** (the BD-4 and BD-5 code with `kind="avchd"`):

- In the server, `bd_player` with a single layer DVD preset makes this disc. The staging answer says which kind with
  `bd_kind` (`bdmv`, `avchd` or null) and `bd_note`. An image that stopped halfway cannot be burned.

- `plan_movie_disc()` and `splice_movie_into_iso()` take `kind="avchd"` with a DVD preset. The image must have exactly the size
  of that preset's disc. Two layers are refused, and so is a folder that was made for a Blu-ray.
- **Two anchors, at 256 and N-256** (`build_udf250(last_anchor=False)`). The film and the file system never touch the last 16
  sectors, which hold the usual disc ID. If an old picture reaches into them, the disc gets the film but no ID, with a warning,
  as with a Mixtape.
- **Bit rate:** the picture may peak at 16 Mbps, or at what the sound leaves of 18 Mbps with 6 % overhead. Sound is always AC-3
  and gets at most 2,560 kbps (four 5.1 tracks); later tracks are dropped with a note. A re-encode aims at 8 Mbps, as for a
  BD-R. It is not lowered to make a long film fit.
- `check_film()` works out the kind of disc from the preset and answers the same fields for a DVD. When the film does not fit it
  also says about how many minutes would. `run()`, `verify_movie(iso, kind)`, `image_problem()` and `space_problem()` know a DVD
  too. `mixtape.json` has `"kind": "avchd_movie"`, the summary in `meta.json` has `avchd_movie: true`, and `movie_kind()` tells
  the two apart.
- **Checked** on an 8 MB "disc" with a hand-made index and made-up film bytes: `udfinfo` finds UDF 2.50 and the two anchors, and
  `bd_info` finds the folder. No film was converted, so tsMuxeR's AVCHD folder has not been through this code.

**BD-4 as built** (`app/bluray_disc.py`; BD-5 calls it):

- `plan_movie_disc()` says where a movie would lie, from the file list or from one estimated size. `splice_movie_into_iso()`
  writes a BDMV folder into a finished picture image and returns a manifest of what was written where. The movie goes in
  the outer or inner ring, or in a middle ring from a given sector.
- Only an image of the full 12,219,392 sectors is accepted, because the last anchor must be at the real end of the disc.
  Compact and Lab Slice images are refused, and so is an image that already holds a Mixtape or a movie.
- Files lie in one run: small files, the film, then the `BACKUP` copies, so one scratch is unlikely to hit a file and its copy.
- **Disc ID and last anchor share the last cluster.** The anchor needs only sector N, and the ID reader takes any valid record
  in the last 32 sectors. So N-31 to N-16 are zeros, N-15 to N-1 hold the ID (480 copies, not 512) and N holds the anchor.
  The reader is unchanged. `stamp_iso` and `swap_serial` in `app/disc_id.py` now keep the last sector when it is a valid UDF
  anchor for that sector number. All three anchors stay valid after a stamp.
- **UDF only**, as on pressed movie discs. The picture image's own small ISO 9660 view is in cluster 0, which UDF replaces.
- By default the work is done in a copy (`<name>.iso.part`, 25 GB of free space) that replaces the image at the end, as the
  Mixtape does with `atomic=True`. `atomic=False` writes into the image itself. Cluster 0 is then cleared and marked first and
  written last, so an image that stopped halfway has no file system and is refused later.
- **Checked** on an 8 MB "disc" with a real 6-second film: `udfinfo`, `bd_info` and `bd_list_titles` read it, and 7-Zip unpacks
  every file unchanged. 7-Zip also reports "Headers Error" (exit code 2), because it expects only zeros between the anchors at
  N-256 and N, and we have picture and the ID there. **guess**: players do not care, as libudfread does not look there.

**BD-5 as built** (`app/bd_mixtape.py` and its hooks in `app/server.py`, and a switch on the Mixtape tab, for BD-R and, with a single layer DVD preset, AVCHD):

- The staging setting is `bd_player`, next to `dvd_player` and `cd_player`; turning one on turns the others off. There is no
  new route: `POST /api/mixtape/staging/config`, `POST /api/outputs/{id}/apply-mixtape` and `GET /api/outputs/{id}/mixtape`
  take it, and the MCP tool `mixtape` (`config`).
- `GET /api/mixtape/staging` answers `bd_player`, `bd_problem` (why this preset, server or folder cannot do it, else null),
  `bd_note` ("may not play in every player", use a BD-R) and `bd_movie`: the film, its estimated size, what is converted, the
  room on the disc, the film's band and the picture's bands, and `error`. `layout` has the same bands in the usual fields, so
  the picture fit and the previews work as for any Mixtape.
- Looking at an H.264 film reads the whole file. The answer is kept in memory per path, size and time of change, so only the
  first request after an upload or a restart waits. A film that could not be read is tried again after a minute.
- A build always makes the full 25 GB image, converts the film in a folder of its own below the Mixtape folder, plans again
  with the exact sizes and writes with `atomic=False`; a failure or a cancel removes the output. Add to ISO works on a copy
  that replaces the image at the end, after the check of the copy.
- An image that holds a movie, or where writing one stopped halfway, takes no Mixtape of any kind. One stopped halfway is not
  burned either.
- `mixtape.json` has `"kind": "bluray_movie"`, and the summary in `meta.json` has `bluray_movie: true`. The check of a finished
  image (`verify=true`) looks at the file system and the three anchors, because xorriso cannot read UDF 2.50.
- Movie discs have the disc ID, and a burn gives them a serial. The drive panel and the burn guard now read the end of every
  written Blu-ray disc, and not only of DVDs. Not tried on a drive.

If tsMuxeR does not build on arm64 in BD-2, offer the Blu-ray part only on amd64.
libdvdnav is no help here, it only reads DVD-Video.

# Checking a disc as a player opens it

`scripts/play_check.py <image or /dev/sr0>` (standard library only, so it can be copied into the container and run with
`python3 -I`) opens a disc read-only: a movie disc through libbluray, a DVD through libdvdnav (ffmpeg's `dvdvideo`), a
data disc with its own ISO 9660 / Joliet reader that hashes every file (`--manifest`). It decodes at the start, middle
and end, prints pass or fail per check (`--json`) and exits 0 only if all pass. ffmpeg's `bluray:` skips titles under
3 minutes, so for those libbluray only opens the title and the stream files are decoded on their own.

# The test discs

**CD: one CD-R 80.** Three quiet songs of about 3 minutes, then a bold picture from about 30 mm outwards.

1. **Turn the volume right down before the last song ends**, on every player. Never use headphones.
2. Try a newer CD player, the car stereo, and an old player if there is one.
3. Note: do all songs play, does "next" work, what happens after song 3, is the track count 3 or 4?
4. Look at the picture. Is it sharp and in the right place? This tests the alignment guess.

**Blu-ray: one BD-R 25 GB, burned slowly.** A 5-minute 1080p film at 23.976 fps, H.264 with AC-3, in the inner ring, and a
hologram on the rest.

1. Try the PS3 first, then any stand-alone player. Does it show as a movie or as data? Does it play to the end, and can
   you skip between chapters?
2. If it fails, burn the same film without a hologram (tsMuxeR's own ISO). If that fails too, the player refuses
   home-made discs and the hologram is not to blame.

**Optional, cheaper, and before the BD-R: one DVD-R** with the same clip as AVCHD.

# Checked so far (files only)

- tsMuxeR 2.7.0 (amd64) turned a 6-second 720p H.264 and AC-3 clip into a BDMV folder, an AVCHD folder and a 5 MB ISO.
  Reading that ISO gave the sectors in the map above, with anchors at 256, N-256 and N.
- The UDF, AACS, ECMA-130 and BDA documents linked above were read. So were the parts of the libudfread, cdrdao and libburn sources that matter here.
- The radius tables were calculated twice.

# Checked on the server's drive and images (2026-12-25)

With `scripts/play_check.py`, which opens a disc the way player software does (libbluray, libdvdread, ffmpeg). The clip is
180 s, 1080p at 24 fps, H.264. All discs carry a picture as well.

| Disc | Checked on | Result |
|---|---|---|
| Blu-ray movie | **a real BD-RE**, read back from the drive that burned it | opens, right length, plays at the start, middle and end |
| AVCHD on a DVD preset | image | the same, and all 4,320 frames decode without an error |
| DVD video | image | opens, 180.0 s, MPEG-2 720x576 at 25 fps with AC-3, plays at the start, middle and end |
| Music CD | image | `cdrdao show-toc` reads four songs and the data track. Tones, lengths and titles are right, and the picture part equals the ISO |

libbluray writes "unknown extension 4096.256" for every AVCHD index. That is the block that marks a disc as AVCHD, not a fault.

# Checked in CI with other software (the Mixtape players check)

`.github/workflows/mixtape-players.yml` builds a tiny disc image of every Mixtape kind on each PR that touches this code,
and reads it with software we did not write (`scripts/mixtape_players.py`). Passed on 2026-12-31.

| Disc | Read with | What it proves | What it cannot prove |
|---|---|---|---|
| Data DVD and BD-R, every zone, hidden rings | Linux kernel (ISO 9660), 7z, bsdtar, VLC, ffmpeg | every file is there with the same name and bytes, the playlist plays all songs in order, the video plays to the end | what Windows, macOS or a TV shows. The UDF side of these discs is not read. |
| Data CD | the same | the same | the same |
| DVD video | Linux kernel (UDF and ISO 9660), lsdvd, ffmpeg (libdvdnav), VLC | same files, two titles, a chapter per song, songs in order, the video whole | menus, any DVD player or console |
| Blu-ray movie and AVCHD | Linux kernel (UDF), 7z, bd_info, bd_list_titles, VLC (libbluray), ffmpeg | same files as tsMuxeR made, one title of the right length, the film plays to the end | menus, AVCHD on a real DVD, any player or console. The film is 65 s because libbluray hides shorter titles. |
| Music CD | cdrdao, libcdio (`cd-info`) | three audio tracks of the right length then data, every sample in the audio files the TOC names, CD-TEXT titles, the picture file matches the image | how a burned disc reads. No software here can play a TOC file as a disc, so no CD player or burn is tested. |

None of this tests real hardware, a PS console or the hologram. The data and movie images carry no real picture, only
empty sectors where it would be.

One known fault is not ours: VLC with disc menus turned off (`dvdsimple://`, libdvdread) stops about a second before the
end of the video title. It does the same with a plain dvdauthor disc of the same clip, and VLC's normal DVD mode plays
it whole. The check reports it as KNOWN and fails if the plain disc ever stops doing it while ours still does.

The CD check also found that the Polish `ł` became `?` in CD-TEXT. It is now written as `l`.

libcdio skips the silence in our TOC file, so it cannot place the tracks. That is why cdrdao checks the lengths.

# Not checked

- Any real player (PS3, Blu-ray, DVD or CD player). Of the four, only the Blu-ray movie was burned to a real disc.
- `udfinfo`, `bd_info`, `cd-info`, `cdrdao`: not installed on the research machine. Only `cdrdao` was run later, on the server.
- tsMuxeR on arm64.
- AVCHD on a DVD: a real converted film in the image, and any player. Exactly 24 fps is copied as it is, but the "24p" of AVCHD
  may only mean 23.976. A player must also find the anchor at N-256 from the length of the burned disc, which is the image's
  length only when the drive reports it so.
- Whether the owner's drive accepts a mixed audio and data list from cdrdao.
- The official Blu-ray and AVCHD books. They are not public, so we rely on the papers, on UDF and on tsMuxeR.
