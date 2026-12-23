import os
import struct
import unittest

os.environ["JAMREC_RATE"] = "8000"  # keep the tests small and fast
import jamrec  # noqa: E402

FRAME = jamrec.FRAME
RATE = jamrec.RATE


def frames(start, n):
    """n stereo frames whose left sample counts up from `start` (mod 30000)."""
    return b"".join(struct.pack("<hh", (start + i) % 30000, 0) for i in range(n))


class RingTests(unittest.TestCase):
    def test_empty_snapshot_is_none(self):
        self.assertIsNone(jamrec.Ring(2).snapshot())

    def test_partial_fill_keeps_everything(self):
        r = jamrec.Ring(2)
        r.write(frames(0, RATE))
        s = r.snapshot()
        self.assertEqual(s.frames, RATE)
        self.assertEqual(bytes(s.pcm), frames(0, RATE))
        self.assertEqual(len(s.peaks), 10)

    def test_wraparound_returns_newest_in_order(self):
        r = jamrec.Ring(2)  # capacity 2 s
        total = int(RATE * 3.37)  # wraps, ends mid-block
        sent = 0
        while sent < total:
            n = min(777, total - sent)  # odd chunking
            r.write(frames(sent, n))
            sent += n
        s = r.snapshot()
        # newest frames, oldest <100 ms dropped to align with peak blocks
        self.assertLessEqual(r.capacity - s.frames, jamrec.BLOCK)
        first = total - s.frames
        self.assertEqual(bytes(s.pcm), frames(first, s.frames))
        self.assertEqual(len(s.peaks), -(-s.frames // jamrec.BLOCK))

    def test_unaligned_writes_do_not_split_frames(self):
        r = jamrec.Ring(1)
        data = frames(0, 5000)
        for i in range(0, len(data), 7):  # 7-byte chunks cut frames apart
            r.write(data[i:i + 7])
        self.assertEqual(r.head, 5000)
        self.assertEqual(bytes(r.snapshot().pcm), data)

    def test_peaks_follow_loudness(self):
        r = jamrec.Ring(2)
        quiet = struct.pack("<hh", 100, 100) * jamrec.BLOCK
        loud = struct.pack("<hh", 20000, -20000) * jamrec.BLOCK
        r.write(quiet + loud + quiet)
        peaks = r.snapshot().peaks
        self.assertEqual(len(peaks), 3)
        self.assertGreater(peaks[1], peaks[0] * 3)
        self.assertEqual(peaks[0], peaks[2])

    def test_silence_fill_keeps_timeline(self):
        r = jamrec.Ring(2)
        r.write(frames(1, 100))
        r.write_silence(RATE)
        self.assertEqual(r.head, 100 + RATE)

    def test_snapshot_is_frozen(self):
        r = jamrec.Ring(1)
        r.write(frames(0, 2000))
        s = r.snapshot()
        before = bytes(s.pcm)
        r.write(frames(9, RATE * 2))  # overwrite the whole ring
        self.assertEqual(bytes(s.pcm), before)


class ServingTests(unittest.TestCase):
    def test_wav_slice_ranges(self):
        r = jamrec.Ring(1)
        r.write(frames(0, 4000))
        s = r.snapshot()
        w = jamrec.WavSlice(s, 1000, 3000)
        whole = b"".join(w.chunks(0, w.size - 1))
        self.assertEqual(len(whole), 44 + 2000 * FRAME)
        self.assertEqual(whole[:4], b"RIFF")
        self.assertEqual(struct.unpack("<I", whole[40:44])[0], 2000 * FRAME)
        self.assertEqual(whole[44:], frames(1000, 2000))
        # ranges straddling the header/data boundary and the end
        for a, b in [(0, 10), (40, 50), (44, 44), (100, w.size - 1), (w.size - 1, w.size - 1)]:
            self.assertEqual(b"".join(w.chunks(a, b)), whole[a:b + 1])

    def test_parse_range(self):
        self.assertIsNone(jamrec.parse_range(None, 100))
        self.assertEqual(jamrec.parse_range("bytes=0-", 100), (0, 99))
        self.assertEqual(jamrec.parse_range("bytes=10-19", 100), (10, 19))
        self.assertEqual(jamrec.parse_range("bytes=90-500", 100), (90, 99))
        self.assertEqual(jamrec.parse_range("bytes=-10", 100), (90, 99))
        self.assertEqual(jamrec.parse_range("bytes=100-", 100), "bad")
        self.assertEqual(jamrec.parse_range("bytes=20-10", 100), "bad")

    def test_safe_name(self):
        self.assertEqual(jamrec.safe_name("../../etc/passwd"), "etc_passwd")
        self.assertEqual(jamrec.safe_name("jam 2026-12-20 riff!"), "jam_2026-12-20_riff")
        self.assertEqual(jamrec.safe_name(""), "jam")


if __name__ == "__main__":
    unittest.main()
