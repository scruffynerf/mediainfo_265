```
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

```
