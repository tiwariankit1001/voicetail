#!/usr/bin/env python3
"""voicetail: remove the noise burst at the end of AI-generated voice files.

Some AI voice services add a hidden provenance block (C2PA) after the sound in a
WAV file. Software that treats the whole file as sound plays it as a loud burst.
voicetail keeps only the real sound, trims trailing silence and fades the edges.
"""
import argparse
import os
import shutil
import struct
import subprocess
import sys

__version__ = "0.1.0"

PCM, FLOAT, EXTENSIBLE = 1, 3, 0xFFFE
BURST_MS = 2.0            # more violent jumps than this at the end means noise
STREAMING = 0xFFFFFFFF  # size written by tools that stream and never go back


class VoiceTailError(Exception):
    """A file that cannot be read or cleaned."""


class Wav:
    def __init__(self, kind, channels, rate, bits, data, extra):
        self.kind, self.channels, self.rate, self.bits = kind, channels, rate, bits
        self.data = data      # bytearray holding the sound only
        self.extra = extra    # [(chunk id, payload)] for everything that is not sound
        self.width = bits // 8
        self.frame = self.width * channels

    @property
    def frames(self):
        return len(self.data) // self.frame

    @property
    def seconds(self):
        return self.frames / self.rate

    def get(self, frame, channel):
        """One sample, scaled to -1.0..1.0."""
        at = frame * self.frame + channel * self.width
        raw = self.data[at:at + self.width]
        if self.kind == FLOAT:
            return struct.unpack("<f" if self.width == 4 else "<d", raw)[0]
        if self.width == 1:
            return (raw[0] - 128) / 128
        return int.from_bytes(raw, "little", signed=True) / (1 << (self.bits - 1))

    def put(self, frame, channel, value):
        at = frame * self.frame + channel * self.width
        if self.kind == FLOAT:
            raw = struct.pack("<f" if self.width == 4 else "<d", value)
        elif self.width == 1:
            raw = bytes([max(0, min(255, round(value * 128) + 128))])
        else:
            top = 1 << (self.bits - 1)
            raw = max(-top, min(top - 1, round(value * top))).to_bytes(
                self.width, "little", signed=True)
        self.data[at:at + self.width] = raw


def _looks_like_chunk(blob, at):
    """True if a well-formed chunk starts here and fits in the file."""
    if at + 8 > len(blob):
        return False
    name, size = struct.unpack_from("<4sI", blob, at)
    return all(32 <= c < 127 for c in name) and at + 8 + size <= len(blob)


def parse_wav(blob):
    if blob[:4] == b"RF64":
        raise VoiceTailError("RF64 (very large WAV) files are not supported")
    if blob[:4] != b"RIFF" or blob[8:12] != b"WAVE":
        raise VoiceTailError("not a WAV file")
    fmt = data = None
    extra = []
    at = 12
    while at + 8 <= len(blob):
        name, size = struct.unpack_from("<4sI", blob, at)
        start = at + 8
        if name == b"data" and data is None:
            unknown = size == STREAMING or (
                size == 0 and start < len(blob) and not _looks_like_chunk(blob, start))
            end = len(blob) if unknown else min(start + size, len(blob))
            data = bytearray(blob[start:end])
        else:
            end = min(start + size, len(blob))
            payload = bytes(blob[start:end])
            if name == b"fmt " and fmt is None:
                fmt = payload
            else:
                extra.append((name, payload))
        at = end + ((end - start) & 1)
    if fmt is None or len(fmt) < 16 or data is None:
        raise VoiceTailError("damaged WAV file: no sound found")
    kind, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", fmt)
    if kind == EXTENSIBLE and len(fmt) >= 26:
        kind = struct.unpack_from("<H", fmt, 24)[0]
    good = (kind == PCM and bits in (8, 16, 24, 32)) or (kind == FLOAT and bits in (32, 64))
    if not good or not channels or not rate:
        raise VoiceTailError(f"unsupported WAV encoding (format {kind}, {bits}-bit)")
    wav = Wav(kind, channels, rate, bits, data, extra)
    del wav.data[wav.frames * wav.frame:]
    return wav


def build_wav(wav):
    data = bytes(wav.data)
    fmt = struct.pack("<HHIIHH", wav.kind, wav.channels, wav.rate,
                      wav.rate * wav.frame, wav.frame, wav.bits)
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
    if wav.kind == FLOAT:
        body += b"fact" + struct.pack("<II", 4, wav.frames)
    body += b"data" + struct.pack("<I", len(data)) + data + b"\0" * (len(data) & 1)
    return b"RIFF" + struct.pack("<I", len(body)) + body


def find_baked(data):
    """Find C2PA blocks that were already saved as if they were sound.

    Matches the whole signature (chunk name, a sane size, then a JUMBF box), so
    ordinary sound is not mistaken for one. Returns [(start, end)].
    """
    found, at = [], 0
    while True:
        at = data.find(b"C2PA", at)
        if at < 0:
            return found
        if data[at + 12:at + 16] == b"jumb":
            size = struct.unpack_from("<I", data, at + 4)[0]
            end = min(at + 8 + size + (size & 1), len(data))
            found.append((at, end))
            at = end
        else:
            at += 4


def tail_stats(wav, seconds=0.25):
    """Loudest sample, and milliseconds of violent sample-to-sample jumps, at the end.

    Noise jumps by more than half of full scale over and over. Speech does so only
    for a few samples, on sharp sounds such as "s".
    """
    first = max(0, wav.frames - int(wav.rate * seconds))
    peak, rough = 0.0, 0
    for ch in range(wav.channels):
        last = None
        for i in range(first, wav.frames):
            v = wav.get(i, ch)
            peak = max(peak, abs(v))
            if last is not None and abs(v - last) > 0.5:
                rough += 1
            last = v
    return peak, rough / wav.channels / wav.rate * 1000


def tail_is_bad(stats):
    return stats[1] > BURST_MS


def clean(wav, fade_ms=30, trim=True, pad_ms=150, threshold_db=-50):
    """Clean in place. Returns a list of plain-language notes on what changed."""
    notes = []
    names = sorted({n.decode("latin-1").strip() for n, _ in wav.extra})
    if names:
        notes.append("left out non-sound data: " + ", ".join(names))
    baked = find_baked(wav.data)
    for start, end in reversed(baked):
        del wav.data[start:end]
    if baked:
        del wav.data[wav.frames * wav.frame:]
        notes.append(f"cut {len(baked)} noise burst(s) saved inside the sound")

    if trim and wav.frames:
        limit = 10 ** (threshold_db / 20)
        last = wav.frames - 1
        while last >= 0 and all(abs(wav.get(last, c)) < limit for c in range(wav.channels)):
            last -= 1
        keep = last + 1 + int(wav.rate * pad_ms / 1000)
        if last >= 0 and keep < wav.frames:   # an all-silent file is left alone
            gone = (wav.frames - keep) / wav.rate
            del wav.data[keep * wav.frame:]
            if gone >= 0.01:
                notes.append(f"trimmed {gone:.2f}s of silence")

    n = min(int(wav.rate * fade_ms / 1000), wav.frames // 2)
    for i in range(n):
        for ch in range(wav.channels):
            for frame in (i, wav.frames - 1 - i):
                wav.put(frame, ch, wav.get(frame, ch) * i / n)
    return notes


def manifest(wav):
    """The C2PA provenance block, if the file carries one."""
    for name, payload in wav.extra:
        if name == b"C2PA":
            return payload
    for start, end in find_baked(wav.data):
        return bytes(wav.data[start + 8:end])
    return None


def _ffmpeg(args, blob):
    exe = shutil.which("ffmpeg")
    if not exe:
        raise VoiceTailError("this format needs ffmpeg, which is not installed")
    run = subprocess.run([exe, "-v", "error", *args], input=blob, capture_output=True)
    if run.returncode:
        lines = run.stderr.decode(errors="replace").strip().splitlines()
        raise VoiceTailError("ffmpeg failed: " + (lines[-1] if lines else "unknown error"))
    return run.stdout


def load(path):
    with open(path, "rb") as f:
        blob = f.read()
    if blob[:4] in (b"RIFF", b"RF64"):
        return parse_wav(blob)
    return parse_wav(_ffmpeg(["-i", os.path.abspath(path), "-map", "0:a:0",
                              "-c:a", "pcm_s16le", "-f", "wav", "-"], b""))


def save(wav, path):
    blob = build_wav(wav)
    if path.lower().endswith(".wav"):
        with open(path, "wb") as f:
            f.write(blob)
    else:
        _ffmpeg(["-y", "-f", "wav", "-i", "-", os.path.abspath(path)], blob)


def _describe(stats):
    return f"end peak {stats[0]:.0%}, noise {stats[1]:.1f} ms"


def _check(path):
    wav = load(path)
    problems = []
    if find_baked(wav.data):
        problems.append("a C2PA block is saved inside the sound")
    elif manifest(wav):
        problems.append("carries a hidden C2PA block that some software plays as noise")
    stats = tail_stats(wav)
    if tail_is_bad(stats):
        problems.append("the ending sounds like a noise burst")
    print(f"{'PROBLEM' if problems else 'ok':8}{path}  ({_describe(stats)})")
    for p in problems:
        print(f"        - {p}")
    return not problems


def _clean(path, args):
    out = args.output or os.path.splitext(path)[0] + ".clean.wav"
    if os.path.exists(out):
        if os.path.samefile(path, out):
            raise VoiceTailError("the output would replace the original; choose another name")
        if not args.force:
            raise VoiceTailError(f"{out} already exists (use --force to replace it)")
    wav = load(path)
    before, provenance = wav.seconds, manifest(wav)
    notes = clean(wav, args.fade, not args.no_trim)
    save(wav, out)
    result = load(out)            # measure the file on disk, not what we meant to write
    stats = tail_stats(result)
    ok = not tail_is_bad(stats) and not find_baked(result.data)
    print(f"{'ok' if ok else 'CHECK':8}{out}  {before:.2f}s -> {result.seconds:.2f}s  ({_describe(stats)})")
    for n in notes:
        print(f"        - {n}")
    if provenance:
        if args.save_manifest:
            with open(out + ".c2pa", "wb") as f:
                f.write(provenance)
            print(f"        - provenance saved to {out}.c2pa")
        print("        - note: the original was marked with provenance data. "
              "Tell listeners if the voice is AI-generated.")
    if not ok:
        print("        - there is still noise at the end; clean the original WAV if you have it")
    return ok


def main(argv=None):
    p = argparse.ArgumentParser(prog="voicetail", description="Remove the noise burst at the end of AI voice files.")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="report problems without changing anything")
    c.add_argument("files", nargs="+")
    c = sub.add_parser("clean", help="write a cleaned copy (never changes the original)")
    c.add_argument("files", nargs="+")
    c.add_argument("-o", "--output", help="output file, for a single input (.wav, or .mp3 etc. with ffmpeg)")
    c.add_argument("--fade", type=float, default=30, metavar="MS", help="fade length (default 30)")
    c.add_argument("--no-trim", action="store_true", help="keep trailing silence")
    c.add_argument("--save-manifest", action="store_true", help="save the C2PA block next to the output")
    c.add_argument("--force", action="store_true", help="replace an existing output file")
    args = p.parse_args(argv)
    if args.command == "clean":
        if args.output and len(args.files) > 1:
            p.error("--output works with one input file")
        if args.fade < 0:
            p.error("--fade cannot be negative")
    good = True
    for path in args.files:
        try:
            good &= _check(path) if args.command == "check" else _clean(path, args)
        except (VoiceTailError, OSError) as e:
            print(f"ERROR   {path}: {e}", file=sys.stderr)
            good = False
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
