#!/usr/bin/env python3
"""
mediainfo_265.py

Print a full mediainfo dump with a compact x265 re-encode summary spliced in
as its own aligned section above the "Writing library" settings wall.

This is a Python port of the zsh functions `mediainfo_x265` / `MI_x265`.
The summary logic (`summarize()`) plays the role of `MI_x265`; the full-dump
splicing (`splice_dump()`) plays the role of `mediainfo_x265`. It does not
reimplement mediainfo itself -- it just shells out to the `mediainfo` CLI
and post-processes its output, same as the original.

MI_x265 / summarize() reads an x265 encode's real settings from mediainfo's
Encoded_Library_Settings field and summarizes them in plain terms:

    Speed   : preset fingerprinted from x265 params
              The preset name is not stored, so it is inferred from settings.

    Quality : rate-control mode plus CRF / QP / bitrate
              Mode is shown first so CRF/QP/ABR is interpreted correctly.

    Tune    : grain / psnr-ssim / none
              Grain detection is anchored on rc-grain, not just psy-rd.

    Depth   : 8 / 10 / 12-bit

    Encoder : x265 build tag
              Printed so the preset fingerprint can be judged against the
              correct encoder version.

Usage:
    mediainfo_265 file.mp4 [file2.mkv ...]
    mediainfo_265 --summary file.mp4 [file2.mkv ...]   # MI_x265-only output
    mediainfo_265 --tag file.mp4 [file2.mkv ...]       # filename-tag output

Filename tag:
    --tag prints a compact "(codec bitrate speed quality depth)" string
    meant to be pasted straight into a filename, e.g.:

        (h265 12.34 slow CRF22 10bit)

    replacing a manually-typed "(h265 12.34)".

Needs:
    mediainfo CLI
    brew install mediainfo   (or apt/dnf install mediainfo)

Preset signatures are based on the x265 4.x table. On much older x265 builds,
the core preset spine usually still holds, especially rd/subme/me, but some
peripheral defaults may drift. That is why the encoder tag is printed.

Standalone install (no "python3 script.py" needed):
    chmod +x mediainfo_265.py
    mv mediainfo_265.py ~/.local/bin/mediainfo_265   # or any dir on your PATH
    mediainfo_265 file.mkv
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from dataclasses import dataclass

# ── ANSI colors ────────────────────────────────────────────────────────────
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
AMBER = "\x1b[38;5;208m"
LBLUE = "\x1b[94m"
RESET = "\x1b[0m"

# ── preset fingerprint table (x265 4.x) ────────────────────────────────────
# fields, in order: ctu rd subme me ref rc-lookahead rect amp merange
LABEL = ["ctu", "rd", "subme", "me", "ref", "rc-lookahead", "rect", "amp", "merange"]

PRESET: dict[str, list[str]] = {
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
ORDER = ["ultrafast", "superfast", "veryfast", "faster", "fast",
         "medium", "slow", "slower", "veryslow", "placebo"]


@dataclass
class Summary:
    speed: str = ""             # colored, human-readable ("slow  •  strong match • 8/9")
    speed_short: str = ""       # bare preset name for filenames ("slow")
    quality: str = ""           # "CRF 22 (multi-pass)"
    quality_short: str = ""     # "CRF22" for filenames
    tune: str = ""
    depth: str = ""             # "10-bit"
    depth_short: str = ""       # "10bit" for filenames
    encoder: str = ""
    format: str = ""            # e.g. "HEVC", "AVC"
    bitrate_mbps: str = ""      # e.g. "12.34", or "" if unknown
    has_settings: bool = False
    looks_like_hevc: bool = False
    looks_like_x265: bool = False


def check_mediainfo() -> None:
    if shutil.which("mediainfo") is None:
        print("mediainfo_x265: mediainfo not found -- install with:  brew install mediainfo",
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
    (happens with some VFR / muxed streams)."""
    raw = mi_field(path, "BitRate", track="Video")
    if not raw:
        raw = mi_field(path, "BitRate", track="General")
    if not raw or not raw.replace(".", "", 1).isdigit():
        return ""
    return f"{float(raw) / 1_000_000:.2f}"


def parse_settings(sett: str) -> dict[str, str]:
    """Parse the ' / '-joined Encoded_Library_Settings string into a dict."""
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


def fingerprint(P: dict[str, str]) -> tuple[str, str]:
    """Return (preset_name, colored_match_note) from the parsed settings dict."""

    def bit_or_q(key: str) -> str:
        if key in P:
            return "0" if P[key] == "off" else "1"
        return "?"

    rect_b = bit_or_q("rect")
    amp_b = bit_or_q("amp")

    fsig = [
        P.get("ctu", "?"),
        P.get("rd", "?"),
        P.get("subme", "?"),
        P.get("me", "?"),
        P.get("ref", "?"),
        P.get("rc-lookahead", "?"),
        rect_b,
        amp_b,
        P.get("merange", "?"),
    ]

    present = sum(1 for v in fsig if v != "?")

    compatible: list[str] = []
    best = ""
    bestscore = -1

    for name in ORDER:
        psig = PRESET[name]
        score = 0
        ok = True
        for i in range(9):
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
        # slower vs veryslow share a signature on the 9 discriminators --
        # split on limit-tu / limit-modes
        if pset in ("slower", "veryslow"):
            if P.get("limit-tu", "0") == "0" and P.get("limit-modes") == "off":
                pset = "veryslow"
            else:
                pset = "slower"

        if present == 9:
            mlabel, mcolor = "perfect match", GREEN
        elif present >= 7:
            mlabel, mcolor = "strong match", YELLOW
        else:
            mlabel, mcolor = "weak match", AMBER

        pnote = f"{mcolor}{mlabel}{RESET} \u2022 {present}/9"
    else:
        pset = best
        psig = PRESET[best]
        devs = [
            f"{LABEL[i]}={fsig[i]}"
            for i in range(9)
            if fsig[i] != "?" and fsig[i] != psig[i]
        ]
        pnote = f"{LBLUE}custom{RESET} \u2022 {bestscore}/9 \u2022 nearest {best} \u2022 overrides: {', '.join(devs)}"

    return pset, pnote


def rate_control(P: dict[str, str]) -> tuple[str, str]:
    """Return (human quality line, filename-safe short form)."""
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
    else:
        qline, qshort = f"rc={rc}", f"rc{rc}"

    if multi:
        qline += " (multi-pass)"
        qshort += "MP"

    return qline, qshort


def tune_line(P: dict[str, str]) -> str:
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


def summarize(path: str) -> Summary:
    """Equivalent of MI_x265 for a single file: gather + compute the summary fields."""
    lib = mi_field(path, "Encoded_Library")
    sett = mi_field(path, "Encoded_Library_Settings")
    depth = mi_field(path, "BitDepth")
    fmt = mi_field(path, "Format")
    bitrate = get_bitrate_mbps(path)

    looks_like_hevc = fmt.strip().upper() in ("HEVC", "H.265", "H265")
    looks_like_x265 = "x265" in lib.lower() if lib else False

    if not sett:
        return Summary(
            encoder=lib,
            format=fmt,
            bitrate_mbps=bitrate,
            has_settings=False,
            looks_like_hevc=looks_like_hevc,
            looks_like_x265=looks_like_x265,
        )

    P = parse_settings(sett)
    pset, pnote = fingerprint(P)
    qline, qshort = rate_control(P)
    tune = tune_line(P)
    dstr, dshort = depth_forms(depth)

    return Summary(
        speed=f"{pset}  \u2022  {pnote}",
        speed_short=pset,
        quality=qline,
        quality_short=qshort,
        tune=tune,
        depth=dstr,
        depth_short=dshort,
        encoder=lib,
        format=fmt,
        bitrate_mbps=bitrate,
        has_settings=True,
        looks_like_hevc=looks_like_hevc,
        looks_like_x265=True,
    )


def print_summary(path: str, s: Summary) -> None:
    print(f"\u2500\u2500 {path.rsplit('/', 1)[-1]} \u2500\u2500")
    if not s.has_settings:
        if s.looks_like_hevc:
            # It IS HEVC, so it's plausibly an x265 encode -- just distinguish
            # whether the library tag survived a remux/strip or genuinely
            # isn't x265 (hardware encoder, other software encoder, etc).
            if s.looks_like_x265:
                print("  HEVC/x265 stream detected, but the settings string is missing")
                print("  (SEI metadata was stripped, likely by a remux)")
            elif s.encoder:
                print(f"  HEVC stream, but encoder tag is '{s.encoder}', not x265")
                print("  (probably a hardware encoder or a different HEVC library)")
            else:
                print("  HEVC stream, but no encoder library tag at all")
                print("  (metadata stripped, or a hardware/closed encoder was used)")
        else:
            fmt_note = f" ({s.format})" if s.format else ""
            print(f"  not an HEVC/x265 stream{fmt_note}")
        if s.encoder:
            print(f"  Encoder : {s.encoder}")
        print()
        return
    print(f"  Speed   : {s.speed}")
    print(f"  Quality : {s.quality}")
    print(f"  Tune    : {s.tune}")
    print(f"  Depth   : {s.depth}")
    print(f"  Encoder : {s.encoder}")
    print()


def splice_dump(path: str, s: Summary) -> None:
    """Equivalent of mediainfo_x265: full dump with the summary spliced in."""
    lines = mi_full_dump(path)
    directory = path.rsplit("/", 1)[0] if "/" in path else "."

    for line in lines:
        if line.startswith("Complete name"):
            pad = len(line.split(" : ")[0])
            print(line)
            print(f"{'Directory':<{pad}} : {directory}")
            continue

        if line.startswith("Writing library") and s.has_settings and s.speed:
            pad = len(line.split(" : ")[0])
            print()
            print()
            print()
            print("x265 Re-Encode Info")
            print(f"{'Speed':<{pad}} : {s.speed}")
            print(f"{'Quality':<{pad}} : {s.quality}")
            print(f"{'Tune':<{pad}} : {s.tune}")
            print(f"{'Depth':<{pad}} : {s.depth}")
            print()

        print(line)


def codec_tag(s: Summary) -> str:
    if s.looks_like_x265 or s.looks_like_hevc:
        return "h265"
    fmt = s.format.strip()
    return fmt.lower() if fmt else "unk"


def build_tag(s: Summary) -> str:
    """Build the compact filename tag, e.g. '(h265 12.34 slow CRF22 10bit)'."""
    parts = [codec_tag(s), s.bitrate_mbps or "?"]
    if s.has_settings:
        parts += [s.speed_short, s.quality_short, s.depth_short]
    else:
        parts.append("unknown")
    return "(" + " ".join(parts) + ")"


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="mediainfo_265",
        description="Full mediainfo dump with a spliced-in x265 re-encode summary.",
    )
    parser.add_argument("files", nargs="+", help="media file(s) to inspect")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--summary", "-s", action="store_true",
        help="print only the compact x265 summary (like the original MI_x265), "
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
