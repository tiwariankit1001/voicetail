import contextlib
import io
import math
import os
import random
import struct
import tempfile
import unittest

import voicetail as v

RATE = 24000


def tone(kind=v.PCM, bits=16, channels=1, seconds=0.5, silence=0.5):
    n, quiet = int(RATE * seconds), int(RATE * silence)
    w = v.Wav(kind, channels, RATE, bits, bytearray(), [])
    w.data = bytearray((b"\x80" if bits == 8 else b"\0") * ((n + quiet) * w.frame))
    for i in range(n):
        for c in range(channels):
            w.put(i, c, 0.5 * math.sin(2 * math.pi * 220 * i / RATE))
    return w


def c2pa(size=6001):
    body = struct.pack(">I", size) + b"jumb" + random.Random(1).randbytes(size - 8)
    return b"C2PA" + struct.pack("<I", size) + body + b"\0" * (size & 1)


def sizes(blob, data_size):
    at = blob.index(b"data") + 4
    return blob[:at] + struct.pack("<I", data_size) + blob[at + 4:]


class Tests(unittest.TestCase):
    def test_every_encoding(self):
        for kind, bits in ((1, 8), (1, 16), (1, 24), (1, 32), (3, 32), (3, 64)):
            for ch in (1, 2):
                with self.subTest(kind=kind, bits=bits, ch=ch):
                    w = v.parse_wav(v.build_wav(tone(kind, bits, ch)) + c2pa())
                    self.assertEqual(w.seconds, 1.0)
                    v.clean(w)
                    w = v.parse_wav(v.build_wav(w))
                    self.assertAlmostEqual(w.seconds, 0.65, delta=0.02)
                    self.assertEqual(w.extra, [(b"fact", w.extra[0][1])] if kind == 3 else [])
                    self.assertFalse(v.tail_is_bad(v.tail_stats(w)))

    def test_middle_is_untouched(self):
        w = tone()
        a = bytes(w.data)
        v.clean(w)
        self.assertEqual(w.data[4000:20000], a[4000:20000])

    def test_burst_baked_into_sound(self):
        w = tone(silence=0)
        w.data += c2pa() + tone(silence=0).data + c2pa()
        self.assertTrue(v.tail_is_bad(v.tail_stats(w)))
        v.clean(w, trim=False)
        self.assertEqual(w.seconds, 1.0)
        self.assertFalse(v.tail_is_bad(v.tail_stats(w)))

    def test_streaming_sizes(self):
        blob = v.build_wav(tone())
        for size in (v.STREAMING, 0):
            with self.subTest(size=size):
                w = v.parse_wav(sizes(blob, size) + c2pa())
                v.clean(w, trim=False)
                self.assertEqual(w.seconds, 1.0)

    def test_text_c2pa_in_sound_is_not_a_burst(self):
        self.assertEqual(v.find_baked(bytearray(b"xxC2PA" + b"\1" * 50)), [])

    def test_silent_and_empty(self):
        for s in (0, 0.5):
            w = tone(seconds=0, silence=s)
            v.clean(w)
            self.assertEqual(w.seconds, s)

    def test_bad_files(self):
        for blob in (b"", b"RIFF", b"RIFF\0\0\0\0WAVE", b"RF64" + b"\0" * 40, b"hello" * 20):
            with self.assertRaises(v.VoiceTailError):
                v.parse_wav(blob)

    def test_command_line(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            src, out = os.path.join(d, "a.wav"), os.path.join(d, "a.clean.wav")
            blob = v.build_wav(tone()) + c2pa()
            with open(src, "wb") as f:
                f.write(blob)
            self.assertEqual(v.main(["check", src]), 1)
            self.assertEqual(v.main(["clean", src, "--save-manifest"]), 0)
            self.assertEqual(v.main(["check", out]), 0)
            self.assertTrue(os.path.exists(out + ".c2pa"))
            self.assertEqual(v.main(["clean", src]), 1)                       # will not overwrite
            self.assertEqual(v.main(["clean", src, "-o", src, "--force"]), 1)  # nor the original
            with open(src, "rb") as f:
                self.assertEqual(f.read(), blob)


if __name__ == "__main__":
    unittest.main()
