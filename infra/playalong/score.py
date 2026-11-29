"""MusicXML: unpack, parse, and re-break into rows.

The four alignment experiments in the original reloj/ each carried their own
copy of this parser. It is the one piece every stage needs, so it lives here
and nowhere else.
"""

import os
import xml.etree.ElementTree as ET
import zipfile

STEP_TO_PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}


def extract(mxl_path, dest_xml):
    """Accept either a compressed .mxl or a bare .xml/.musicxml."""
    if not mxl_path.lower().endswith(".mxl"):
        with open(mxl_path, "rb") as src, open(dest_xml, "wb") as dst:
            dst.write(src.read())
        return dest_xml
    with zipfile.ZipFile(mxl_path) as z:
        root_path = "score.xml"
        try:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            rf = container.find(".//rootfile")
            if rf is not None and rf.get("full-path"):
                root_path = rf.get("full-path")
        except KeyError:
            pass
        with open(dest_xml, "wb") as dst:
            dst.write(z.read(root_path))
    return dest_xml


# A multi-measure rest shorter than this shares a row instead of taking one.
# Three because the shortest rest any settled song gives its own row spans
# three bars; below that the "wait N" block carries no information the player
# could not read from the bar itself.
MULTIREST_ROW_BARS = 3


class Score:
    """Flattened single-part view: quarter-note timeline, notes, measures."""

    def __init__(self, path):
        self.path = path
        root = ET.parse(path).getroot()
        part = root.find("part")
        if part is None:
            raise RuntimeError(f"{path}: no <part> element")

        divisions = None
        q = 0.0
        self.notes = []           # (onset_q, dur_q, midi or None for a rest)
        self.measures = []        # (number, onset_q)
        self.beats_per_measure = 4.0
        self.multirests = {}      # measure index -> bars the rest spans
        # measures whose downbeat attacks a note of a half or longer -- the
        # held note is where the eye has time to jump to the next row
        # measure index -> quarters the downbeat note lasts. A set would say
        # only "long enough"; the eye needs to know HOW long, because on a
        # stretch where every bar opens on a held note every break looks
        # equally good and the planner ends up choosing on width alone.
        self.long_downbeats = {}
        # measures that OPEN on a rest. Better than a held note for a page
        # turn, and a different kind of better: during a held note the fingers
        # are committed and only the eye is free, while a rest frees both. A
        # row that starts here costs the player nothing to arrive at.
        self.rest_downbeats = set()
        for i, m in enumerate(part.findall("measure")):
            span = m.findtext("attributes/measure-style/multiple-rest")
            if span:
                self.multirests[i] = int(span)
            first = True
            d = m.findtext("attributes/divisions")
            if d:
                divisions = int(d)
            beats = m.findtext("attributes/time/beats")
            beat_type = m.findtext("attributes/time/beat-type")
            if beats and beat_type:
                # measured in quarter notes, which is the unit of the whole pipeline
                self.beats_per_measure = 4.0 * int(beats) / int(beat_type)
            self.measures.append((m.get("number"), q))
            for el in m:
                if el.tag == "note":
                    if el.find("grace") is not None or el.find("chord") is not None:
                        continue
                    dur = int(el.findtext("duration")) / divisions
                    if first:
                        first = False
                        tied_in = any(t.get("type") == "stop"
                                      for t in el.findall("tie"))
                        if (el.find("rest") is None and not tied_in
                                and dur >= 2.0):
                            self.long_downbeats[i] = dur
                        # a quarter of silence is already enough to move the
                        # eye; shorter than that and the player is still
                        # counting rather than resting
                        if el.find("rest") is not None and dur >= 1.0:
                            self.rest_downbeats.add(i)
                    if el.find("rest") is not None:
                        self.notes.append((q, dur, None))
                    else:
                        midi = ((int(el.findtext("pitch/octave")) + 1) * 12
                                + STEP_TO_PC[el.findtext("pitch/step")]
                                + int(el.findtext("pitch/alter") or 0))
                        self.notes.append((q, dur, midi))
                    q += dur
                elif el.tag == "backup":
                    q -= int(el.findtext("duration")) / divisions
                elif el.tag == "forward":
                    q += int(el.findtext("duration")) / divisions
        self.q_total = q
        self.n_measures = len(self.measures)
        self.declared_bpm = self._declared_bpm(part)

    @staticmethod
    def _declared_bpm(part):
        """Quarter-note bpm the engraver wrote down, if any. Worth trusting as
        a search centre: a transcription is usually made against the recording,
        so its metronome mark lands within a few percent of the truth."""
        for sound in part.iter("sound"):
            if sound.get("tempo"):
                return float(sound.get("tempo"))
        for per in part.iter("per-minute"):
            try:
                return float(per.text)
            except (TypeError, ValueError):
                pass
        return None

    @property
    def pitched(self):
        return [n for n in self.notes if n[2] is not None]

    def measure_q(self, number_index):
        """Quarter offset of measure #index (1-based), clamped to the end."""
        if number_index >= self.n_measures:
            return self.q_total
        return self.measures[number_index][1]

    def rows(self, measures_per_row):
        """Row plan as (first, end) measure indices, end exclusive.

        A multi-measure rest of MULTIREST_ROW_BARS or more is one row of its
        own: verovio lays it out as a single element and drops any break
        encoded inside it, and one "wait 18" block reads better than the same
        wait chopped into rows. A shorter one flows into the row beside it --
        the argument above is about long waits, and a whole row carrying a
        block that reads "1" spends a page turn on a single empty bar.

        Between rests, rows are measures_per_row wide but may give or take one
        measure to keep a held note off the start of a row. The eye has to jump
        to the next row somewhere, and the only moment it can afford to is
        while a long note sounds -- so a row should end on that note, not open
        with it and leave the jump for the busy measure after.
        """
        rows, i = [], 0
        own = {k for k, n in self.multirests.items() if n >= MULTIREST_ROW_BARS}
        # A multi-measure rest short enough to share a row is still ONE element
        # to verovio, which drops any break encoded inside it. The planner
        # splits a segment by bar count and cannot see them, so a row boundary
        # landing mid-rest silently returns fewer pages than rows -- the count
        # check in render._render_strips is what catches it. Forbid those
        # indices as row starts instead.
        inner = set()
        for k, n in self.multirests.items():
            if n < MULTIREST_ROW_BARS:
                inner.update(range(k + 1, k + n))
        rests = sorted(own)
        while i < self.n_measures:
            if i in own:
                end = min(i + self.multirests[i], self.n_measures)
                rows.append((i, end))
            else:
                end = min([k for k in rests if k > i] + [self.n_measures])
                rows += self._plan_segment(i, end, measures_per_row, inner)
            i = end
        return rows

    def _plan_segment(self, start, end, width, unbreakable=frozenset()):
        """Cheapest split of [start, end) into rows, by dynamic programming.

        Costs: (bars off nominal) squared, 3 for a row that opens on a held
        note, a 0.5 credit for one that closes on one, and a 1.0 credit for one
        that opens on a rest. A row wider or narrower than the rest is worth it
        for one clean page turn, never for nothing.

        The width cost is squared rather than flat because being one bar off is
        nothing and being three bars off is a different thing entirely: a lone
        bar on a row sweeps the cursor across the full screen in one bar's
        time, four times its usual speed, which reads as a lurch. Flat, a
        one-bar row and a three-bar row cost the same and the planner had no
        reason to prefer splitting 33 bars as 7x4+5 over 8x4+1.

        The rest credit is 1.0 -- exactly one bar of width -- so the planner
        will stretch or shrink a row by a bar to land the next one on a rest,
        and no further. That is the trade a player asks for: jump the eye
        during silence rather than in the middle of a phrase."""
        OFF_WIDTH, BAD_START, GOOD_END, GOOD_REST = 0.25, 3.0, 0.5, 1.0
        SWEEP = 2.0
        best = {end: (0.0, [])}
        for i in range(end - 1, start - 1, -1):
            options = []
            for n in (width, width - 1, width + 1, *range(1, width - 1)):
                j = i + n
                if n < 1 or j > end or j not in best:
                    continue
                if n < width - 1 and j != end:
                    continue    # a stub row only as the segment's remainder
                if j in unbreakable:
                    continue    # verovio will not break inside a multi-rest
                # The burden of a row is how fast the cursor crosses it, and
                # that is width/n -- a row of one bar at a nominal four sweeps
                # the whole screen in a quarter of the usual time and reads as
                # a lurch. The relation is asymmetric: a WIDE row only slows
                # the cursor, which costs nothing to read, so it pays the tidy
                # -ness term alone. OFF_WIDTH is that small term, keeping
                # layouts even when nothing else is at stake.
                cost = (best[j][0] + OFF_WIDTH * abs(n - width)
                        + SWEEP * max(0.0, width / n - 1.0))
                # Weighted by how much time the note actually buys. A whole
                # note at 105 bpm gives the eye 2.3s to move and a dotted half
                # 1.7s; flat terms call those the same and the planner cannot
                # prefer the better break. Squaring the ratio to the two-
                # quarter threshold separates them by enough to outweigh a
                # bar of width, which is what it costs to move the break.
                if i != start and i in self.long_downbeats:
                    cost += BAD_START * (self.long_downbeats[i] / 2.0) ** 2
                if i != start and i in self.rest_downbeats:
                    cost -= GOOD_REST
                if j != end and (j - 1) in self.long_downbeats:
                    cost -= GOOD_END * (self.long_downbeats[j - 1] / 2.0) ** 2
                options.append((cost, [(i, j)] + best[j][1]))
            if options:
                best[i] = min(options, key=lambda o: o[0])
        return best[start][1]

    def harmony_template(self):
        """One 12-bin chroma column per quarter: melody pitch class plus its
        fifth, held for the note's duration. Rest quarters stay all-zero and
        are excluded from scoring — they carry no harmonic evidence."""
        import numpy as np

        nq = int(round(self.q_total))
        T = np.zeros((12, nq))
        for onset, dur, midi in self.notes:
            if midi is None:
                continue
            a, b = int(onset), min(int(np.ceil(onset + dur)), nq)
            T[midi % 12, a:b] += 1.0
            T[(midi + 7) % 12, a:b] += 0.33
        return T

    def melody_gaps(self, min_q):
        """Stretches of at least min_q quarters with no melody, as (start_q,
        end_q). These are where the player waits and wants a bar countdown."""
        gaps = []
        cursor = 0.0
        for onset, dur, midi in self.notes:
            if midi is None:
                continue
            if onset - cursor >= min_q:
                gaps.append((cursor, onset))
            cursor = max(cursor, onset + dur)
        return gaps


def build_row_score(src_xml, dest_xml, measures_per_row):
    """Force one system per row by encoding a page break at every row start.

    Verovio honours encoded breaks with one page per system; the renderer then
    rasterises each page as an independent strip. MuseScore's own line breaks
    are dropped first or they fight this layout.
    """
    tree = ET.parse(src_xml)
    part = tree.getroot().find("part")
    starts = {r[0] for r in Score(src_xml).rows(measures_per_row)}
    for i, m in enumerate(part.findall("measure")):
        for d in [d for d in m.findall("direction")
                  if d.find("direction-type/metronome") is not None]:
            # verovio emits the beat-unit as a music-font text glyph, which the
            # rasteriser has no font for; the header already carries the tempo
            m.remove(d)
        for pr in m.findall("print"):
            pr.attrib.pop("new-system", None)
            pr.attrib.pop("new-page", None)
        if i > 0 and i in starts:
            pr = m.find("print")
            if pr is None:
                pr = ET.Element("print")
                m.insert(0, pr)
            pr.set("new-page", "yes")
    os.makedirs(os.path.dirname(dest_xml), exist_ok=True)
    tree.write(dest_xml)
