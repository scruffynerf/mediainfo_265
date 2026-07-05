#!/usr/bin/env python3
"""
mediainfo_265

Print a full mediainfo dump with a compact re-encode summary spliced in
as its own aligned section above the "Writing library" settings wall.

Originally x265/HEVC-only, this now recognizes three encoder families:

    x265 (HEVC) -- full preset fingerprint, as before
    x264 (AVC)  -- full preset fingerprint, same technique, different table
    AV1         -- AV1 encoders (SVT-AV1, libaom, rav1e, ...) generally don't
                   embed a settings string the way x264/x265 do, so there's
                   no preset table for it. Whatever mediainfo does expose
                   (encoder name/version, bitrate, depth, and a best-effort
                   rate-control read if a settings string happens to exist)
                   is still surfaced instead of just saying "unknown".

Any other/unrecognized encoder falls back the same way AV1 does: show
whatever real info is available rather than a blank "unknown".

This is a Python port of the original zsh functions `mediainfo_x265` /
`MI_x265`. The summary logic (`summarize()`) plays the role of `MI_x265`;
the full-dump splicing (`splice_dump()`) plays the role of `mediainfo_x265`.
It does not reimplement mediainfo itself -- it just shells out to the
`mediainfo` CLI and post-processes its output, same as the original.

summarize() reads an encode's real settings (when available) from
mediainfo's Encoded_Library_Settings field and reports:

    Speed   : preset fingerprinted from encoder params (x265/x264 only)
              The preset name is not stored, so it is inferred from settings.

    Quality : rate-control mode plus CRF / QP / bitrate

    Tune    : grain / psnr-ssim / none (x265 only -- x264/AV1 don't expose
              an equivalent tune the same way)

    Depth   : 8 / 10 / 12-bit

    Encoder : library/build tag, e.g. "x265 core 168" or "SVT-AV1 v1.7.0"

Usage:
    mediainfo_265 file.mp4 [file2.mkv ...]
    mediainfo_265 --summary file.mp4 [file2.mkv ...]   # MI_x265-only output
    mediainfo_265 --tag file.mp4 [file2.mkv ...]       # filename-tag output

Filename tag:
    --tag prints a compact "(codec bitrate ...)" string meant to be pasted
    straight into a filename, e.g.:

        (h265 12.34 slow CRF22 10bit)
        (h264 8.10 medium CRF20.0 8bit)
        (av1 4.50 SVT-AV1 10bit)          # no preset table for AV1
        (h265 12.34 10bit)                # HEVC but settings were stripped

    It always includes whatever real info is available (codec, bitrate,
    preset + quality when fingerprintable, encoder name otherwise, depth)
    rather than falling back to a blank "unknown".

Needs:
    mediainfo CLI
    brew install mediainfo   (or apt/dnf install mediainfo)

Preset signatures are best-effort fingerprints based on documented x265 4.x
and x264 preset defaults. Older/newer encoder builds may drift on
peripheral settings -- the match-confidence note (perfect/strong/weak/
custom) reflects how many discriminating fields were actually available
and agreed, and the encoder build tag is always printed so you can judge
the fingerprint against the right version.

Standalone install (no "python3 script.py" needed):
    chmod +x mediainfo_265
    mv mediainfo_265 ~/.local/bin/mediainfo_265   # or any dir on your PATH
    mediainfo_265 file.mkv
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable, Optional

# ── ANSI colors ────────────────────────────────────────────────────────────
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
AMBER = "\x1b[38;5;208m"
LBLUE = "\x1b[94m"
RESET = "\x1b[0m"

Transform = Optional[Callable[[str], str]]


def onoff_to_bit(val: str) -> str:
    return "0" if val == "off" else "1"


# ── x265 preset fingerprint table (x265 4.x) ────────────────────────────────
# fields, in order: ctu rd subme me ref rc-lookahead rect amp merange
X265_FIELDS: list[tuple[str, Transform, str]] = [
    ("ctu", None, "ctu"),
    ("rd", None, "rd"),
    ("subme", None, "subme"),
    ("me", None, "me"),
    ("ref", None, "ref"),
    ("rc-lookahead", None, "rc-lookahead"),
    ("rect", onoff_to_bit, "rect"),
    ("amp", onoff_to_bit, "amp"),
    ("merange", None, "merange"),
]
X265_PRESET: dict[str, list[str]] = {
    "ultrafast": "32 2 0 0 1 5 0 0 57".split(),
    "superfast": "32 2 1 1 1 10 0 0 57".split(),
    "veryfast":  "64 2 1 1 2 15 0 0 57".split(),
    "faster":    "64 2 2 1 2 15 0 0 57".split(),
    "fast":      "64 2 2 1 3 15 0 0 57".split(),
    "medium":    "64 3 2 1 3 20 0 0 57".split(),
    "slow":      "64 4 3 3 4 25 1 0 57".split(),
    "slower":    "64 6 4 3 5 40 1 1 57".split(),
    "veryslow":  "64 6 4 3 5 40 1 1 57".split(),  # tie w/ slower -- split by limit-tu below
    "placebo":   "64 6 5 3 5 60 1 1 92".split(),
}
X265_ORDER = ["ultrafast", "superfast", "veryfast", "faster", "fast",
              "medium", "slow", "slower", "veryslow", "placebo"]


def x265_tiebreak(pset: str, P: dict[str, str]) -> str:
    # slower vs veryslow share a signature on the 9 discriminators --
    # split on limit-tu / limit-modes
    if pset not in ("slower", "veryslow"):
        return pset
    if P.get("limit-tu", "0") == "0" and P.get("limit-modes") == "off":
        return "veryslow"
    return "slower"


# ── x264 preset fingerprint table ───────────────────────────────────────────
# fields, in order: ref subme me trellis 8x8dct mixed_ref weightp rc_lookahead
# Defaults are the well-documented x264 preset spine. x264's dump uses
# underscore keys (rc_lookahead, mixed_ref) unlike x265's hyphenated ones.
X264_FIELDS: list[tuple[str, Transform, str]] = [
    ("ref", None, "ref"),
    ("subme", None, "subme"),
    ("me", None, "me"),
    ("trellis", None, "trellis"),
    ("8x8dct", None, "8x8dct"),
    ("mixed_ref", None, "mixed_ref"),
    ("weightp", None, "weightp"),
    ("rc_lookahead", None, "rc-lookahead"),
]
X264_PRESET: dict[str, list[str]] = {
    "ultrafast": "1 0 dia 0 0 0 0 0".split(),
    "superfast": "1 1 dia 0 1 0 0 0".split(),
    "veryfast":  "1 2 dia 0 1 0 1 10".split(),
    "faster":    "2 4 hex 0 1 1 1 20".split(),
    "fast":      "2 6 hex 1 1 1 1 30".split(),
    "medium":    "3 7 hex 1 1 1 2 40".split(),
    "slow":      "5 8 hex 1 1 1 2 50".split(),
    "slower":    "8 9 umh 2 1 1 2 60".split(),
    "veryslow":  "16 10 umh 2 1 1 2 60".split(),
    "placebo":   "16 11 tesa 2 1 1 2 60".split(),
}
X264_ORDER = X265_ORDER  # same preset names


@dataclass
class FingerprintResult:
    preset: str
    note: str          # colored match-confidence note
    matched: bool       # True if a compatible preset was found (not "custom")


@dataclass
class Summary:
    family: str = "other"        # "x265" | "x264" | "av1" | "other"
    fingerprinted: bool = False  # True only if preset fingerprinting ran (x265/x264)
    speed: str = ""              # colored, human-readable ("slow  •  strong match • 8/9")
    speed_short: str = ""        # bare preset name for filenames ("slow")
    quality: str = ""            # "CRF 22 (multi-pass)"
    quality_short: str = ""      # "CRF22" for filenames
    tune: str = ""
    depth: str = ""              # "10-bit"
    depth_short: str = ""        # "10bit" for filenames
    encoder: str = ""            # raw Encoded_Library string
    format: str = ""             # e.g. "HEVC", "AVC", "AV1"
    bitrate_mbps: str = ""       # e.g. "12.34", or "" if unknown
    has_settings: bool = False   # Encoded_Library_Settings was non-empty
    settings_recognized: bool = False  # settings string belonged to a family we parse


def check_mediainfo() -> None:
    if shutil.which("mediainfo") is None:
        print("mediainfo_265: mediainfo not found -- install with:  brew install mediainfo",
              file=sys.stderr)
        sys.exit(1)


def mi_field(path: str, field_name: str, track: str = "Video") -> str:
    """Run `mediainfo --Output='<track>;%Field%' file` and return the trimmed result."""
    try:
        out = subprocess.run(
            ["mediainfo", f"--Output={track};%{field_name}%", path],
            capture_output=True, text=True, check=False,
        ).stdout
    except FileNotFoundError:
        return ""
    return out.strip()


def mi_full_dump(path: str) -> list[str]:
    """Run plain `mediainfo file` and return its output as a list of lines."""
    out = subprocess.run(["mediainfo", path], capture_output=True, text=True, check=False).stdout
    return out.splitlines()


def get_bitrate_mbps(path: str) -> str:
    """Video-track bitrate in Mbps, formatted to 2 decimals. Falls back to
    the overall (General) bitrate if the video track doesn't report one
    (happens with some VFR / muxed streams, common on AV1 files)."""
    raw = mi_field(path, "BitRate", track="Video")
    if not raw:
        raw = mi_field(path, "BitRate", track="General")
    if not raw or not raw.replace(".", "", 1).isdigit():
        return ""
    return f"{float(raw) / 1_000_000:.2f}"


def parse_settings(sett: str) -> dict[str, str]:
    """Parse the ' / '-joined Encoded_Library_Settings string into a dict.
    Works for both x265-style bare flags ('rect', 'no-amp') and x264-style
    key=value-only flags ('mixed_ref=1')."""
    P: dict[str, str] = {}
    for tok in sett.split(" / "):
        tok = tok.strip()
        if not tok:
            continue
        if "=" in tok:
            k, v = tok.split("=", 1)
            P[k] = v
        elif tok.startswith("no-"):
            P.setdefault(tok[3:], "off")
        else:
            # only set if not already present -- first occurrence wins
            if tok not in P:
                P[tok] = "on"
    return P


def get_field(P: dict[str, str], key: str, transform: Transform) -> str:
    if key not in P:
        return "?"
    return transform(P[key]) if transform else P[key]


def fingerprint_generic(
    P: dict[str, str],
    fields: list[tuple[str, Transform, str]],
    preset_table: dict[str, list[str]],
    order: list[str],
    tiebreak: Optional[Callable[[str, dict[str, str]], str]] = None,
) -> FingerprintResult:
    """Best-effort preset match against a family's discriminator table.
    Presence-aware: a field that never appeared in the settings string is
    '?' and never counts as a conflict -- absence isn't a deviation, it's
    just something we couldn't check."""
    n = len(fields)
    fsig = [get_field(P, k, t) for k, t, _ in fields]
    present = sum(1 for v in fsig if v != "?")

    compatible: list[str] = []
    best = ""
    bestscore = -1

    for name in order:
        psig = preset_table[name]
        score = 0
        ok = True
        for i in range(n):
            if fsig[i] == "?":
                continue
            elif fsig[i] == psig[i]:
                score += 1
            else:
                ok = False
        if ok:
            compatible.append(name)
        if score > bestscore:
            bestscore = score
            best = name

    if compatible:
        pset = compatible[0]
        if tiebreak:
            pset = tiebreak(pset, P)

        ratio = present / n if n else 0
        if present == n:
            mlabel, mcolor = "perfect match", GREEN
        elif ratio >= 0.75:
            mlabel, mcolor = "strong match", YELLOW
        else:
            mlabel, mcolor = "weak match", AMBER

        note = f"{mcolor}{mlabel}{RESET} \u2022 {present}/{n}"
        return FingerprintResult(preset=pset, note=note, matched=True)

    psig = preset_table[best]
    devs = [
        f"{fields[i][2]}={fsig[i]}"
        for i in range(n)
        if fsig[i] != "?" and fsig[i] != psig[i]
    ]
    note = f"{LBLUE}custom{RESET} \u2022 {bestscore}/{n} \u2022 nearest {best} \u2022 overrides: {', '.join(devs)}"
    return FingerprintResult(preset=best, note=note, matched=False)


def rate_control(P: dict[str, str]) -> tuple[str, str]:
    """Return (human quality line, filename-safe short form). Key names
    (rc/crf/qp/bitrate) are shared between x264 and x265's settings strings,
    so this works unmodified for either family, and is tried as a
    best-effort fallback for anything else that happens to expose one."""
    rc = P.get("rc", "?")
    multi = P.get("stats-read") == "2" or P.get("stats-write") == "1"

    if rc == "crf":
        val = P.get("crf", "?")
        qline, qshort = f"CRF {val}", f"CRF{val}"
    elif rc == "abr":
        val = P.get("bitrate", "?")
        qline, qshort = f"ABR {val} kbps", f"ABR{val}"
    elif rc == "cqp":
        val = P.get("qp", "?")
        qline, qshort = f"CQP {val}", f"CQP{val}"
    elif rc == "?":
        return "", ""
    else:
        qline, qshort = f"rc={rc}", f"rc{rc}"

    if multi:
        qline += " (multi-pass)"
        qshort += "MP"

    return qline, qshort


def tune_line(P: dict[str, str]) -> str:
    """x265-specific tune detection (grain / psnr-ssim). x264 and AV1 don't
    expose an equivalent signal the same way, so this is only meaningful
    for the x265 family."""
    if P.get("rc-grain") == "on":
        return "grain"
    if P.get("aq-mode") == "0" and P.get("cutree") == "off" and P.get("psy-rdoq") == "10.00":
        return "grain (likely)"
    if P.get("psy-rd") == "0.00" and P.get("psy-rdoq") == "0.00":
        return "psnr/ssim (psy off)"
    return "none"


def depth_forms(depth: str) -> tuple[str, str]:
    """Return (human '10-bit', short '10bit')."""
    if depth and depth.isdigit():
        return f"{depth}-bit", f"{depth}bit"
    return "?", "?bit"


def detect_family(fmt: str, lib: str) -> str:
    """Classify the stream's encoder family from Format + Encoded_Library.
    Only x265/x264 get preset fingerprinting; everything else (AV1 and
    anything unrecognized) is reported with whatever raw info is available."""
    fmt_up = fmt.strip().upper()
    lib_low = lib.lower()

    if fmt_up in ("HEVC", "H.265", "H265") and "x265" in lib_low:
        return "x265"
    if fmt_up in ("AVC", "H.264", "H264") and "x264" in lib_low:
        return "x264"
    if fmt_up in ("AV1",):
        return "av1"
    return "other"


def short_encoder(lib: str) -> str:
    """Compact, filename-safe encoder label, e.g. 'SVT-AV1 v1.7.0.0' -> 'SVT-AV1'."""
    if not lib:
        return ""
    return lib.split()[0]


def summarize(path: str) -> Summary:
    """Gather mediainfo fields for a file and, where possible, fingerprint
    the encoder preset. Always fills in whatever real info is available
    (bitrate, encoder name, depth, best-effort quality) even when a full
    preset match isn't possible."""
    lib = mi_field(path, "Encoded_Library")
    sett = mi_field(path, "Encoded_Library_Settings")
    depth = mi_field(path, "BitDepth")
    fmt = mi_field(path, "Format")
    bitrate = get_bitrate_mbps(path)
    dstr, dshort = depth_forms(depth)

    family = detect_family(fmt, lib)

    s = Summary(
        family=family,
        encoder=lib,
        format=fmt,
        bitrate_mbps=bitrate,
        depth=dstr,
        depth_short=dshort,
        has_settings=bool(sett),
    )

    if not sett:
        return s

    P = parse_settings(sett)

    if family == "x265":
        fp = fingerprint_generic(P, X265_FIELDS, X265_PRESET, X265_ORDER, x265_tiebreak)
        qline, qshort = rate_control(P)
        s.settings_recognized = True
        s.fingerprinted = True
        s.speed = f"{fp.preset}  \u2022  {fp.note}"
        s.speed_short = fp.preset
        s.quality, s.quality_short = qline, qshort
        s.tune = tune_line(P)
        return s

    if family == "x264":
        fp = fingerprint_generic(P, X264_FIELDS, X264_PRESET, X264_ORDER)
        qline, qshort = rate_control(P)
        s.settings_recognized = True
        s.fingerprinted = True
        s.speed = f"{fp.preset}  \u2022  {fp.note}"
        s.speed_short = fp.preset
        s.quality, s.quality_short = qline, qshort
        s.tune = "n/a (x264)"
        return s

    # AV1 and anything unrecognized: no preset table, but still try to pull
    # a rate-control read out of the settings string on the off chance it's
    # there (e.g. some AV1 pipelines do echo rc/crf-style fields through).
    qline, qshort = rate_control(P)
    if qline:
        s.quality, s.quality_short = qline, qshort
    return s


def print_summary(path: str, s: Summary) -> None:
    print(f"\u2500\u2500 {path.rsplit('/', 1)[-1]} \u2500\u2500")

    if s.fingerprinted:
        print(f"  Speed   : {s.speed}")
        print(f"  Quality : {s.quality}")
        print(f"  Tune    : {s.tune}")
        print(f"  Depth   : {s.depth}")
        print(f"  Encoder : {s.encoder}")
        print()
        return

    # No preset fingerprint available -- explain why, then show whatever we do know.
    if s.family == "other" and s.format.strip().upper() in ("HEVC", "H.265", "H265"):
        if s.encoder:
            print(f"  HEVC stream, but encoder tag is '{s.encoder}', not x265")
            print("  (probably a hardware encoder or a different HEVC library)")
        elif s.has_settings:
            print("  HEVC stream with a settings string mediainfo doesn't attribute to x265")
        else:
            print("  HEVC stream, but no encoder library tag at all")
            print("  (metadata stripped, or a hardware/closed encoder was used)")
    elif s.family == "other" and s.format.strip().upper() in ("AVC", "H.264", "H264"):
        if s.encoder:
            print(f"  AVC stream, but encoder tag is '{s.encoder}', not x264")
            print("  (probably a hardware encoder or a different AVC library)")
        else:
            print("  AVC stream, but no encoder library tag at all")
    elif s.family == "av1":
        print(f"  AV1 stream (encoder: {s.encoder or 'unknown'})")
        print("  AV1 encoders don't typically embed a settings string, so there's")
        print("  no preset to fingerprint -- showing what mediainfo does expose.")
    elif s.has_settings and s.encoder:
        print(f"  {s.format or 'Unrecognized'} stream (encoder: {s.encoder}) -- no fingerprint table for this encoder")
    else:
        fmt_note = f" ({s.format})" if s.format else ""
        print(f"  no encoder settings found{fmt_note}")

    if s.encoder:
        print(f"  Encoder : {s.encoder}")
    if s.quality:
        print(f"  Quality : {s.quality}")
    print(f"  Depth   : {s.depth}")
    print()


def splice_dump(path: str, s: Summary) -> None:
    """Full mediainfo dump with the summary spliced in above 'Writing library'."""
    lines = mi_full_dump(path)
    directory = path.rsplit("/", 1)[0] if "/" in path else "."

    for line in lines:
        if line.startswith("Complete name"):
            pad = len(line.split(" : ")[0])
            print(line)
            print(f"{'Directory':<{pad}} : {directory}")
            continue

        if line.startswith("Writing library") and (s.fingerprinted or s.quality or s.encoder):
            pad = len(line.split(" : ")[0])
            print()
            print()
            print()
            print("Re-Encode Info")
            if s.fingerprinted:
                print(f"{'Speed':<{pad}} : {s.speed}")
                print(f"{'Quality':<{pad}} : {s.quality}")
                print(f"{'Tune':<{pad}} : {s.tune}")
            elif s.quality:
                print(f"{'Quality':<{pad}} : {s.quality}")
            print(f"{'Depth':<{pad}} : {s.depth}")
            print()

        print(line)


def codec_tag(s: Summary) -> str:
    if s.family == "x265":
        return "h265"
    if s.family == "x264":
        return "h264"
    if s.family == "av1":
        return "av1"
    fmt = s.format.strip()
    return fmt.lower() if fmt else "unk"


def build_tag(s: Summary) -> str:
    """Build the compact filename tag, e.g. '(h265 12.34 slow CRF22 10bit)'.
    Always includes whatever real info is available -- codec, bitrate,
    preset+quality when fingerprintable, encoder name otherwise, depth --
    rather than collapsing to a blank 'unknown' for anything non-x265."""
    parts = [codec_tag(s), s.bitrate_mbps or "?"]

    if s.fingerprinted:
        parts += [s.speed_short, s.quality_short]
    elif s.quality_short:
        parts.append(s.quality_short)
    else:
        enc = short_encoder(s.encoder)
        if enc:
            parts.append(enc)

    if s.depth_short and s.depth_short != "?bit":
        parts.append(s.depth_short)

    # Only if we truly found nothing else identifying beyond codec+bitrate.
    if len(parts) == 2:
        parts.append("unknown")

    return "(" + " ".join(parts) + ")"


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mediainfo_265",
        description="Full mediainfo dump with a spliced-in x265/x264/AV1 re-encode summary.",
    )
    parser.add_argument("files", nargs="+", help="media file(s) to inspect")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--summary", "-s", action="store_true",
        help="print only the compact encoder summary (like the original MI_x265), "
             "skip the full mediainfo dump",
    )
    mode.add_argument(
        "--tag", "-t", action="store_true",
        help="print a filename-ready tag, e.g. '(h265 12.34 slow CRF22 10bit)'",
    )
    args = parser.parse_args()

    check_mediainfo()

    multiple = len(args.files) > 1

    for f in args.files:
        try:
            with open(f, "rb"):
                pass
        except OSError:
            print(f"mediainfo_265: no such file: {f}", file=sys.stderr)
            continue

        s = summarize(f)

        if args.tag:
            tag = build_tag(s)
            if multiple:
                print(f"{f.rsplit('/', 1)[-1]}: {tag}")
            else:
                print(tag)
        elif args.summary:
            print_summary(f, s)
        else:
            splice_dump(f, s)


if __name__ == "__main__":
    main()
