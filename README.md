# mediainfo_265

A wrapper around the `mediainfo` CLI that decodes an encode's actual x265/x264
settings string into plain English (preset, quality mode, tune, bit depth),
splices that summary into the full `mediainfo` dump, and can spit out a
compact tag for renaming files.

Python port of an original zsh function pair (`mediainfo_x265` / `MI_x265`),
since extended to also handle x264/AVC and to degrade gracefully for AV1 and
anything else.

## Why this exists

`mediainfo` will show you a raw `Encoded_Library_Settings` string like:

```
cpuid=1111039 / frame-threads=6 / wpp / pmode / pme / psy-rd=2.00 / ...
rd=4 / ctu=64 / ... / rect / no-amp / rc-lookahead=25 / rc=crf / crf=20.0 / ...
```

That's everything the encoder actually used, but the **preset name itself
isn't stored anywhere** — x265/x264 presets are just bundles of defaults, and
once encoding is done there's no `preset=slow` field to read back. This tool
reconstructs the preset by fingerprinting a handful of settings that are
unique per preset, and reports rate control (CRF/ABR/CQP), tune, and bit
depth in one glance instead of hunting through 200+ tokens.

## Requirements

- Python 3.9+ (uses `from __future__ import annotations`; developed/tested
  on 3.12)
- The `mediainfo` CLI on your `PATH`
  - macOS: `brew install mediainfo`
  - Debian/Ubuntu: `sudo apt install mediainfo`
  - Fedora: `sudo dnf install mediainfo`

The script checks for `mediainfo` on startup and prints an install hint if
it's missing.

## Install

```bash
chmod +x mediainfo_265
mv mediainfo_265 ~/.local/bin/mediainfo_265   # any directory on your PATH works
```

No `.py` extension, no `python3` prefix needed — just run:

```bash
mediainfo_265 movie.mkv
```

(Make sure `~/.local/bin` — or wherever you put it — is actually on your
`PATH`. If it isn't: `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc`
or the equivalent for your shell.)

## Usage

```
mediainfo_265 file.mp4 [file2.mkv ...]              # full mediainfo dump + spliced summary
mediainfo_265 --summary file.mp4 [...]              # summary only, no full dump
mediainfo_265 --tag file.mp4 [...]                  # filename-ready tag only
mediainfo_265 -s file.mp4     # short flag for --summary
mediainfo_265 -t file.mp4     # short flag for --tag
```

`--summary` and `--tag` are mutually exclusive. Multiple files are processed
in sequence; with `--tag` and more than one file, each line is prefixed with
the filename so you can tell which tag belongs to which.

### Mode 1: full dump (default)

Runs the equivalent of plain `mediainfo file.mkv`, but:

- adds a `Directory` line right under `Complete name`
- inserts a **Re-Encode Info** block above the `Writing library` settings
  wall, so the human-readable summary sits right next to the raw settings
  it was derived from

```
$ mediainfo_265 movie.mkv
General
Complete name                           : movie.mkv
Directory                               : /home/user/videos
Format                                  : Matroska
...

Video
ID                                       : 1
Format                                   : HEVC
...


Re-Encode Info
Writing library                          : slow  •  perfect match • 9/9
Quality                                  : CRF 20.0
Tune                                     : none
Depth                                    : 10-bit

Writing library                          : x265 - 3.5+1-f0c1022b6[...]
Encoding settings                        : cpuid=1111039 / frame-threads=6 / ...
```

(Field alignment in the spliced block matches whatever column width
`mediainfo` used for that file — it reads the padding directly off the
`Writing library` line so it lines up regardless of locale/language field
name lengths.)

### Mode 2: `--summary` / `-s`

Just the decoded fields, one file at a time, no full dump:

```
$ mediainfo_265 --summary movie.mkv
── movie.mkv ──
  Speed   : slow  •  perfect match • 9/9
  Quality : CRF 20.0
  Tune    : none
  Depth   : 10-bit
  Encoder : x265 - 3.5+1-f0c1022b6
```

### Mode 3: `--tag` / `-t`

A compact string meant to be pasted directly into a filename:

```
$ mediainfo_265 --tag movie.mkv
(h265 12.34 slow CRF20.0 10bit)
```

This replaces manually typing something like `(h265 12.34)` — the bitrate,
preset, quality, and depth are all pulled from the file automatically.

## Encoder families

The original tool only understood x265. It now recognizes three tiers of
support, and always reports whatever real information is available rather
than falling back to a blank "unknown":

| Family | Detection | Preset fingerprint? | Tune? |
|---|---|---|---|
| **x265** (HEVC) | `Format=HEVC` and `Encoded_Library` contains `x265` | Yes — full 9-field table | Yes (grain / psnr-ssim / none) |
| **x264** (AVC) | `Format=AVC` and `Encoded_Library` contains `x264` | Yes — full 8-field table | No (`n/a (x264)`) |
| **AV1** | `Format=AV1` | No — see below | No |
| **Other/unrecognized** | anything else (hardware encoders, closed-source libraries, HEVC/AVC without a matching library tag, etc.) | No | No |

### Why AV1 doesn't get a preset fingerprint

x264 and x265 embed their full settings string as SEI/user-data inside the
bitstream itself, which is how `mediainfo` recovers it after the fact. AV1
encoders (SVT-AV1, libaom, rav1e, aomenc) generally don't do this — there's
no standardized equivalent, so `Encoded_Library_Settings` is typically
empty for AV1 files even though the encode absolutely had a preset/speed
setting at encode time. That information just isn't recoverable after the
fact the way it is for x264/x265.

Instead of pretending otherwise, the tool falls back to whatever mediainfo
*does* expose:

```
$ mediainfo_265 --summary anime.mkv     # SVT-AV1, no settings string
── anime.mkv ──
  AV1 stream (encoder: SVT-AV1 v1.7.0)
  AV1 encoders don't typically embed a settings string, so there's
  no preset to fingerprint -- showing what mediainfo does expose.
  Encoder : SVT-AV1 v1.7.0
  Depth   : 10-bit

$ mediainfo_265 --tag anime.mkv
(av1 4.50 SVT-AV1 10bit)
```

If a settings string *does* happen to exist and contains `rc=`/`crf=`-style
fields (some AV1 pipelines echo this through), the tool will still pick up
quality info as a best-effort bonus:

```
(av1 3.20 CRF30 10bit)
```

### Other/unrecognized encoders

Covers things like hardware encoders (NVENC, QuickSync, VideoToolbox) or any
HEVC/AVC library that isn't x265/x264. These also get the honest fallback
treatment — encoder name, bitrate, and depth, with a message explaining why
no fingerprint was attempted:

```
$ mediainfo_265 --summary hwenc.mkv     # HEVC via NVENC
── hwenc.mkv ──
  HEVC stream, but encoder tag is 'NVENC', not x265
  (probably a hardware encoder or a different HEVC library)
  Encoder : NVENC
  Depth   : 10-bit

$ mediainfo_265 --tag hwenc.mkv
(hevc 15.00 NVENC 10bit)
```

## Field reference (x265 / x264 fingerprinted output)

| Field | Meaning |
|---|---|
| **Speed** | The fingerprinted preset name, plus a match-confidence note (see below). The preset name is inferred — it was never stored — so the confidence note tells you how much to trust it. |
| **Quality** | Rate-control mode and value: `CRF 20.0`, `ABR 8000 kbps`, or `CQP 22`. `(multi-pass)` is appended if 2-pass stats were used. |
| **Tune** | x265 only. `grain` (confirmed via `rc-grain`), `grain (likely)` (inferred from psy settings), `psnr/ssim (psy off)`, or `none`. |
| **Depth** | Bit depth read from mediainfo's `BitDepth` field: `8-bit`, `10-bit`, `12-bit`. |
| **Encoder** | The raw `Encoded_Library` string — always shown so you can judge the preset fingerprint against the actual build/version. |

## How the preset fingerprint works

x265 and x264 presets are bundles of ~8–9 internal settings (reference
frames, motion estimation algorithm, subpel refinement level, rate-control
lookahead, etc.) that are unique enough in combination to reverse-engineer
which preset produced them. The tool:

1. Parses the `Encoded_Library_Settings` string into a `key=value` dict
   (handling both x265's bare-flag style like `rect` / `no-amp` and x264's
   key=value-only style like `mixed_ref=1`).
2. Pulls out the discriminating fields for that family (9 for x265, 8 for
   x264). Any field that's simply absent from the string is marked `?` and
   **never counts as a conflict** — absence isn't a deviation, it's just
   something that couldn't be checked.
3. Compares against every preset in the family's table. A preset is
   "compatible" if every field it *was possible to check* agrees.
4. If exactly one (or more, first-in-order) preset is fully compatible,
   that's the match, with a confidence label based on how many of the
   discriminators were actually present:
   - **perfect match** — every field present and correct
   - **strong match** — ≥75% of fields present and correct
   - **weak match** — fewer than 75%, but still zero conflicts
5. If no preset is fully compatible (a real conflict exists somewhere),
   it's reported as **custom**, along with the nearest preset and exactly
   which fields deviate from it — e.g. someone took `medium` and manually
   bumped `ref` and `subme`.

x265's `slower` and `veryslow` presets share an identical signature on the
9 discriminating fields, so they're disambiguated separately using
`limit-tu`/`limit-modes`.

### Fingerprint field tables

**x265** (9 fields): `ctu`, `rd`, `subme`, `me`, `ref`, `rc-lookahead`,
`rect`, `amp`, `merange`

**x264** (8 fields): `ref`, `subme`, `me`, `trellis`, `8x8dct`, `mixed_ref`,
`weightp`, `rc_lookahead`

Both tables are based on documented preset defaults for their respective
encoder's 4.x-era releases. Much older or newer builds may drift on
peripheral settings — the confidence note and the always-printed encoder
build tag are there specifically so you can sanity-check the result against
the real version rather than trusting the preset name blindly.

## Filename tag format

`--tag` builds: `(codec bitrate [preset] [quality] [depth])`

- **codec**: `h265`, `h264`, `av1`, or the lowercased `Format` field for
  anything else
- **bitrate**: video-track bitrate in Mbps to 2 decimal places (falls back
  to the overall/General bitrate if the video track doesn't report its
  own — happens on some VFR/muxed streams), or `?` if neither is available
- **preset + quality**: only present when the encoder was fully
  fingerprinted (x265/x264) — e.g. `slow CRF20.0`. For anything else, this
  slot is filled by a best-effort quality read if one exists, otherwise
  by the short encoder name (e.g. `SVT-AV1`, `NVENC`)
- **depth**: `10bit`, `8bit`, `12bit` — omitted if unknown
- The literal token `unknown` only appears if truly nothing beyond codec
  and bitrate could be determined

Examples:

```
(h265 12.34 slow CRF20.0 10bit)     # x265, fully fingerprinted
(h264 8.10 medium CRF18.0 8bit)     # x264, fully fingerprinted
(h265 12.34 custom-slow 10bit)      # x265, fingerprint mismatch — see note below
(av1 4.50 SVT-AV1 10bit)            # AV1, no preset table, real info shown
(hevc 15.00 NVENC 10bit)            # HEVC via NVENC, not x265
(mpeg-4 2.10 unknown)               # nothing usable found beyond codec + bitrate
```

Note: when a file's settings are flagged "custom" rather than matched to a
named preset, `--tag`/`--summary` still print the *nearest* preset name —
check `--summary`'s full output (not `--tag`) if you want to see the actual
deviating fields, since the tag intentionally stays terse.

## Known limitations

- **No preset table for AV1.** This is a structural limitation of how AV1
  encoders report metadata, not a gap in this tool — see above.
- **Preset tables are best-effort.** They reflect documented defaults for
  x265/x264 4.x-era releases. If your encode used a very old or very new
  build, or a heavily patched fork, some peripheral fields may not match
  even though the "spine" (ref/subme/me) usually still holds. Always check
  the `Encoder` line against the fingerprint.
  - Really old x265 builds may not have the discriminator table cross-check
    disambiguated by newer flags — you may see more "weak match" or
    "custom" results than expected.
- **Two-pass and constrained-VBV encodes** report their primary rate-control
  mode (`CRF`/`ABR`/`CQP`) plus a `(multi-pass)` note, but don't currently
  decode VBV buffer settings.
- **`rate_control()`'s generic fallback for AV1/other** only works if the
  encoder happened to expose `rc=`/`crf=`/`qp=`/`bitrate=` keys in its
  settings string, which most AV1 encoders don't do. This is a bonus path,
  not something to rely on.
- Colored output (match-confidence notes) uses raw ANSI escape codes and
  assumes a terminal that supports them; piping to a file will leave the
  escape sequences in the text.

## File layout / internals (for anyone extending this)

- `parse_settings()` — turns the raw `Encoded_Library_Settings` string into
  a `dict`, handling both x265-style bare flags and x264-style key=value
  pairs.
- `fingerprint_generic()` — the shared matching engine; takes a field list,
  a preset table, an order, and an optional tie-breaker, and returns a
  `FingerprintResult` (preset name, confidence note, matched bool). Both
  x265 and x264 fingerprinting call into this rather than duplicating logic.
- `detect_family()` — classifies a stream into `x265` / `x264` / `av1` /
  `other` from the `Format` and `Encoded_Library` fields.
- `summarize()` — orchestrates the above for one file into a `Summary`
  dataclass, which every output mode (`print_summary`, `splice_dump`,
  `build_tag`) reads from.
- `codec_tag()` / `build_tag()` — filename tag construction.

To add support for another encoder family (e.g. VP9), you'd add a new
`X…_FIELDS` / `X…_PRESET` table, a branch in `summarize()`, and update
`detect_family()`/`codec_tag()` accordingly — the matching/confidence
machinery is already generic.
