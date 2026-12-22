"""The renderer reads positions out of verovio's SVG text, so every markup a
verovio release has used for the same drawing has to read the same."""

import os
import tempfile
import unittest

from playalong import render

HEAD = "M 0 -39 Q 0 20 56 76.5 Q 314 81 314 38 Z"
GROUPED = f'<g id="E0A4-abc"><path transform="scale(1,-1)" d="{HEAD}" /></g>'
FLAT = f'<path id="E0A4-abc" transform="scale(1,-1)" d="{HEAD}" />'
NOTE = """<svg><defs>{defs}</defs>
<g class="page-margin" transform="translate(300, 0)">
 <g id="n1" class="note">
  <g class="notehead">
   <use xlink:href="#E0A4-abc" transform="translate(1000, 990) scale(0.5, 0.5)" />
  </g>
 </g>
</g></svg>"""

ROW = """<score-partwise version="4.0">
<part-list><score-part id="P1"><part-name/></score-part></part-list>
<part id="P1"><measure number="1">
<attributes><divisions>1</divisions><time><beats>4</beats><beat-type>4</beat-type></time>
<clef><sign>G</sign><line>2</line></clef></attributes>
<note><pitch><step>A</step><octave>4</octave></pitch><duration>2</duration><type>half</type></note>
<note><pitch><step>C</step><alter>1</alter><octave>5</octave></pitch><duration>1</duration><type>quarter</type><accidental>sharp</accidental></note>
<note><pitch><step>G</step><octave>4</octave></pitch><duration>1</duration><type>quarter</type></note>
</measure></part></score-partwise>"""


class NoteCentre(unittest.TestCase):
    def centre(self, defs):
        svg = NOTE.format(defs=defs)
        return render._note_xy(svg, "n1", render._glyph_widths(svg))

    def test_glyph_wrapped_in_a_group(self):
        self.assertAlmostEqual(self.centre(GROUPED)[0], 1300 + 314 * 0.5 / 2)

    def test_glyph_as_a_bare_path(self):
        self.assertAlmostEqual(self.centre(FLAT)[0], 1300 + 314 * 0.5 / 2)

    def test_a_drawn_head_without_a_width_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "E0A4-abc"):
            self.centre('<symbol id="E0A4-abc" />')

    def test_a_note_that_is_not_on_the_page_is_not(self):
        self.assertIsNone(render._note_xy(NOTE, "elsewhere", {}))


class OtherMarks(unittest.TestCase):
    def test_courtesy_clef_goes_whatever_order_its_attributes_take(self):
        for tag in ('<g id="{}" class="clef">', '<g class="clef" id="{}">',
                    '<g id="{}" data-x="1" class="clef">'):
            svg = "".join(tag.format(i) + "<use/></g>" for i in "ab")
            self.assertEqual(render._drop_courtesy_clefs(svg).count("<use/>"), 1, tag)

    def test_final_barline(self):
        svg = '<g id="b" class="barLine">\n<path d="M1195 540 L1195 1260" /></g>'
        self.assertEqual(render._final_barline_x(svg), 1195)
        self.assertIsNone(render._final_barline_x("<svg/>"))

    def test_a_barline_that_cannot_be_read_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "barline"):
            render._final_barline_x('<g id="b" class="barLine"><rect x="9" /></g>')


class InstalledVerovio(unittest.TestCase):
    def strips(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "row.xml")
            with open(path, "w") as f:
                f.write(ROW)
            return render._render_strips(path, 1, 1920)

    def test_every_notehead_is_centred(self):
        _, svgs, onsets, _, _ = self.strips()
        widths = render._glyph_widths(svgs[0])
        self.assertEqual(len(onsets), 3)
        for _, nid in onsets:
            i = svgs[0].index(f'id="{nid}"')
            left = float(svgs[0][i:].split("translate(")[1].split(",")[0])
            left += render._ancestor_dx(svgs[0], i)
            self.assertGreater(render._note_xy(svgs[0], nid, widths)[0], left + 50)

    def test_the_music_font_is_really_there(self):
        self.strips()
        with self.assertRaisesRegex(RuntimeError, "NoSuchFace"):
            render._require_font(render.verovio.toolkit(), "NoSuchFace")


if __name__ == "__main__":
    unittest.main()
