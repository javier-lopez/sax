"""A sync map is a cache: it may only be used for the inputs it was built from."""

import json
import os
import tempfile
import unittest

import numpy as np
import soundfile

from playalong import align, audio, config
from playalong.score import Score

NOTE = ("<note><pitch><step>{}</step><octave>4</octave></pitch>"
        "<duration>4</duration><type>whole</type></note>")
SCORE = """<score-partwise version="4.0">
<part-list><score-part id="P1"><part-name/></score-part></part-list>
<part id="P1">
<measure number="1"><attributes><divisions>1</divisions>
<time><beats>4</beats><beat-type>4</beat-type></time></attributes>{}</measure>
<measure number="2">{}</measure></part></score-partwise>"""
PINNED = {"quarter_dur": [0.5], "t0": [1.0], "transpose": [0], "offset": 0.2,
          "_offset": "a note"}
LOCK = {"quarter_dur": 0.5, "t0": 1.0}


class SyncMap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.logs = []
        self.data = {"score": "s.xml", "audio": "rec.wav", "align": dict(PINNED)}
        self.write_score("CG")
        t = np.arange(8 * 22050) / 22050
        soundfile.write(os.path.join(self.dir, "rec.wav"),
                        0.3 * np.sin(2 * np.pi * 261.6 * t), 22050)

    def write_score(self, steps):
        with open(os.path.join(self.dir, "s.xml"), "w") as f:
            f.write(SCORE.format(*(NOTE.format(s) for s in steps)))

    def song(self):
        with open(os.path.join(self.dir, "song.json"), "w") as f:
            json.dump(self.data, f)
        return config.load(self.dir)

    def current(self):
        self.logs = []
        song = self.song()
        audio.to_wav(audio.trimmed(song, song.audio_in, log=self.logs.append),
                     song.wav)
        return align.current(song, Score(song.score_file), song.audio_in,
                             log=self.logs.append)

    def realigned(self):
        return any("winner" in m or "locked" in m for m in self.logs)

    def edit(self, fn):
        path = self.song().sync_map
        with open(path) as f:
            data = json.load(f)
        fn(data)
        with open(path, "w") as f:
            json.dump(data, f)

    def test_unchanged_inputs_reuse_the_map(self):
        first = self.current()
        self.assertTrue(self.realigned())
        self.assertEqual(self.current(), first)
        self.assertFalse(self.realigned())

    def test_a_note_to_the_reader_is_not_an_input(self):
        self.current()
        self.data["align"]["_offset"] = "another note"
        self.current()
        self.assertFalse(self.realigned())

    def test_an_edited_offset_reaches_the_map(self):
        before = self.current()["knots"][0][1]
        self.data["align"]["offset"] = -0.1
        self.assertAlmostEqual(self.current()["knots"][0][1], before - 0.3)

    def test_score_trim_source_and_recording_are_inputs(self):
        self.current()
        self.write_score("CA")
        self.current()
        self.assertTrue(self.realigned(), "score")
        self.data["trim_seconds"] = 0.5
        self.current()
        self.assertTrue(self.realigned(), "trim")
        self.data["source"] = "https://example.org/other.webm"
        self.current()
        self.assertTrue(self.realigned(), "source")
        soundfile.write(os.path.join(self.dir, "rec.wav"), np.ones(8 * 22050) * .1, 22050)
        self.current()
        self.assertTrue(self.realigned(), "recording")

    def test_a_map_from_before_the_stamp_is_kept_only_if_it_agrees(self):
        kept = self.current()["knots"]
        self.edit(lambda d: d.pop("inputs"))
        self.assertEqual(self.current()["knots"], kept)
        self.assertFalse(self.realigned())

        def stale(d):
            d.pop("inputs")
            d["structure"]["offset"] = 1.33
            d["knots"] = [[q, t + 1.13] for q, t in d["knots"]]
        self.edit(stale)
        self.assertEqual(self.current()["knots"], kept)
        self.assertTrue(self.realigned())

    def test_a_locked_map_is_never_rebuilt_behind_the_players_back(self):
        self.data["align"]["lock"] = LOCK
        kept = self.current()["knots"]
        self.edit(lambda d: d.pop("inputs"))
        self.data["source"] = "https://example.org/mirror.webm"
        self.assertEqual(self.current()["knots"], kept)
        self.assertFalse(self.realigned())

        self.edit(lambda d: d["knots"][3].__setitem__(1, 9.0))
        self.edit(lambda d: d.pop("inputs"))
        with self.assertRaisesRegex(RuntimeError, "align.lock"):
            self.current()
        with open(self.song().sync_map) as f:
            self.assertEqual(json.load(f)["knots"][3][1], 9.0)

    def test_removing_the_trim_redecodes_the_analysis_wav(self):
        self.data["trim_seconds"] = 2.0
        self.current()
        self.assertAlmostEqual(audio.duration(self.song().wav), 6.0, places=1)
        self.data["trim_seconds"] = 0.0
        self.current()
        self.assertAlmostEqual(audio.duration(self.song().wav), 8.0, places=1)


if __name__ == "__main__":
    unittest.main()
