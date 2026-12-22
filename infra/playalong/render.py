"""Karaoke-style play-along video: two score rows and a sweeping cursor.

The reading model is the one every karaoke screen uses and no page-turning
score viewer does: the eye never has to jump. Two strips are on screen at
once; when the cursor leaves a row, that slot is refilled with the row *after*
the next one, so the row you are about to play was already there and static
while you played the previous one. Rows are as wide as Score.rows made them,
which is not a fixed measure count.

The cursor sweeps continuously rather than hopping note to note, because a
hop tells you where you are and a sweep tells you where you are going.
"""

import io
import json
import os
import re
import shutil
import subprocess

import cairosvg
import numpy as np
import verovio
from PIL import Image, ImageDraw, ImageFont

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
# MuseScore's own face, so the video reads like the editor the scores are
# written in
MUSIC_FONT = "Leland"
RED = (204, 17, 17)
HEADER_H = 150
SLOT_GAP = 40
# how long the cursor may spend running into a row before its first note
ROW_RUN_IN = 0.6
# between the countdown's label and its number
COUNT_GAP = 40
# The header's left stack: title, then the credit, then the instrument. The two
# gaps are set independently because they are not the same gap: the instrument
# is a separate fact from the credit, and a single leading that opens both at
# once leaves it closer to the credit than the credit is to the title, which
# reads as one block rather than two. Measured ink to ink, not baseline to
# baseline -- the title is 44px and the grey lines 30px, so baselines lie.
TITLE_Y, SUB_Y, SUB_STEP = 26, 82, 44
BOTTOM_MARGIN = 40


_NUM = re.compile(r"-?\d*\.?\d+(?:[eE]-?\d+)?")
_CMD = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)")


def _path_right_edge(d):
    """Rightmost x an SVG path reaches, walking relative commands. Noteheads
    are a move plus a few cubics, so tracking the pen is enough."""
    x = right = 0.0
    for cmd, args in _CMD.findall(d):
        n = [float(v) for v in _NUM.findall(args)]
        rel = cmd.islower()
        up = cmd.upper()
        if up in ("M", "L", "T"):
            step = 2
        elif up == "C":
            step = 6
        elif up in ("S", "Q"):
            step = 4
        elif up == "H":
            step = 1
        elif up == "V":
            continue
        elif up == "A":
            step = 7
        else:
            continue
        for i in range(0, len(n) - step + 1, step):
            seg = n[i:i + step]
            # every x in the segment bounds the glyph; the last one moves the pen
            xs = [seg[0]] if up in ("H",) else seg[0::2] if up != "A" else [seg[5]]
            for cx in xs:
                right = max(right, x + cx if rel else cx)
            last = seg[0] if up == "H" else (seg[5] if up == "A" else seg[-2])
            x = x + last if rel else last
    return right


# the trailing group catches verovio's self-closing <g ... />, which opens
# nothing and must never be pushed onto the ancestor stack
_GTAG = re.compile(r"<(/?)g\b([^>]*?)(/?)>")


def _ancestor_dx(svg, upto):
    """Accumulated x-translate of the <g> elements still open at `upto`.

    Verovio wraps the whole page in a page-margin group carrying a translate.
    A <use> transform is therefore NOT the glyph's page position, and reading it
    alone puts every note in the score off by that margin -- uniformly, which is
    exactly why it hides: the cursor stays wrong by the same amount everywhere
    and only shows up where a note sits close to the staff's left edge.
    """
    dx = 0.0
    stack = []
    for m in _GTAG.finditer(svg, 0, upto):
        if m.group(3):
            continue
        if m.group(1):
            if stack:
                dx -= stack.pop()
        else:
            t = re.search(r'transform="[^"]*?translate\(([-0-9.]+)', m.group(2))
            v = float(t.group(1)) if t else 0.0
            stack.append(v)
            dx += v
    return dx


def _final_barline_x(svg):
    """Page x of the last barline: where the music stops, as opposed to where
    the strip stops."""
    hits = list(re.finditer(r'class="barLine"[^>]*>\s*<path d="M([0-9.]+)', svg))
    if not hits:
        if 'class="barLine"' in svg:
            raise RuntimeError("verovio drew a barline this parser cannot read; "
                               "the cursor would stop in the wrong place")
        return None
    m = hits[-1]
    return float(m.group(1)) + _ancestor_dx(svg, m.start())


def _drop_courtesy_clefs(svg):
    """Remove every clef after the first one on the page.

    Verovio restates the clef at the end of a multi-measure rest, which is an
    engraving convention but reads as a duplicate on a two-row play-along --
    and with a block multi-rest the bar spans straight through it. These lead
    sheets never change clef mid-piece, so any clef past the first is that
    courtesy restatement. Whole <g> pairs are removed so ancestor bookkeeping
    stays balanced.
    """
    out = []
    pos = 0
    seen = 0
    for m in re.finditer(r'<g\b[^>]*\bclass="clef"[^>]*(?<!/)>', svg):
        if m.start() < pos:
            continue
        seen += 1
        if seen == 1:
            continue
        depth = 0
        i = m.start()
        for t in _GTAG.finditer(svg, m.start()):
            if t.group(3):
                continue
            depth += -1 if t.group(1) else 1
            if depth == 0:
                i = t.end()
                break
        out.append(svg[pos:m.start()])
        pos = i
    out.append(svg[pos:])
    return "".join(out)


def _glyph_widths(svg):
    """Width of each music glyph defined in this SVG, in glyph units.

    Up to 6.4 verovio defines a glyph as a <g id> around a <path>; from 6.5 the
    id sits on the <path> itself.
    """
    out = {}
    for gid, d in re.findall(r'<(?:g|path)\b[^>]*?\bid="(E[0-9A-F]{3}-[^"]+)"[^>]*?'
                             r'(?:>\s*<path\b[^>]*?)?\sd="([^"]+)"', svg):
        out[gid] = _path_right_edge(d)
    return out


def _note_xy(svg, nid, widths):
    """Horizontal centre of a note's head, in SVG units.

    Verovio anchors a notehead at its LEFT edge. Sweeping the cursor to that
    anchor makes it touch the note half a notehead early -- ~0.1s at a ballad
    tempo, which reads as "the bar says play before the note actually sounds".
    Centring on the glyph fixes it at any tempo or scale.

    A head whose width cannot be found is an error, not a head to leave
    uncentred: every note would be off by the same half, which no count of
    located notes can show.
    """
    i = svg.find(f'<g id="{nid}"')
    if i < 0:
        return None
    dx = _ancestor_dx(svg, i)
    window = svg[i:i + 2000]
    m = re.search(r'translate\(([-0-9.]+),\s*([-0-9.]+)\)', window)
    if not m:
        return None
    x, y = float(m.group(1)) + dx, float(m.group(2))
    href = re.search(r'xlink:href="#(E[0-9A-F]{3}-[^"]+)"', window)
    sc = re.search(r'scale\(([-0-9.]+)', window[m.end():m.end() + 60])
    if not href or not widths.get(href.group(1)):
        raise RuntimeError(
            f"no width for notehead {href.group(1) if href else '(no glyph)'} of "
            f"note {nid}: verovio's SVG changed shape and the cursor would touch "
            "every note half a head early; fix _glyph_widths")
    x += widths[href.group(1)] * (float(sc.group(1)) if sc else 1.0) / 2.0
    return x, y


def _require_font(tk, name):
    """Verovio only warns when it does not have the face it was asked for, and
    engraves in another one."""
    if not os.path.exists(os.path.join(tk.getResourcePath(), f"{name}.xml")):
        raise RuntimeError(
            f"verovio {tk.getVersion()} ships without the {name} music font; "
            "use the version requirements.txt pins")


def _render_strips(rows_xml, n_rows, width):
    tk = verovio.toolkit()
    _require_font(tk, MUSIC_FONT)
    tk.setOptions({
        "breaks": "encoded",
        "pageWidth": 1650,
        "pageHeight": 900,
        "scale": 100,
        "adjustPageHeight": True,   # each page shrink-wraps its single system
        "header": "none",
        "footer": "none",
        "pageMarginTop": 30,
        "pageMarginBottom": 30,
        "pageMarginLeft": 30,
        "pageMarginRight": 30,
        # a solid bar spanning the measure, which is what a player reads as
        # "wait this many bars"; the default glyph form draws a stub
        "multiRestStyle": "block",
        "font": MUSIC_FONT,
        # verovio's default ties between adjacent notes are hairline cups that
        # vanish at reading distance; these read as arcs
        "tieMidpointThickness": 0.9,
        "tieEndpointThickness": 0.2,
        "tieMinLength": 3.5,
        "slurMidpointThickness": 0.9,
        "slurEndpointThickness": 0.2,
    })
    if not tk.loadFile(rows_xml):
        raise RuntimeError(f"verovio failed to load {rows_xml}")
    got = tk.getPageCount()
    if got != n_rows:
        raise RuntimeError(f"expected {n_rows} row-pages from verovio, got {got}")

    svgs = [_drop_courtesy_clefs(tk.renderToSVG(p))
            for p in range(1, n_rows + 1)]
    vbw = float(re.search(r'viewBox="0 0 ([0-9.]+) ', svgs[0]).group(1))
    strips = []
    for svg in svgs:
        png = cairosvg.svg2png(bytestring=svg.encode(), output_width=width,
                               background_color="white")
        strips.append(Image.open(io.BytesIO(png)).convert("RGB"))

    timemap = tk.renderToTimemap()
    if isinstance(timemap, (str, bytes)):
        timemap = json.loads(timemap)
    onsets = sorted((e["qstamp"], e["on"][0]) for e in timemap if e.get("on"))
    pages = {nid: tk.getPageWithElement(nid) for _, nid in onsets}
    return strips, svgs, onsets, pages, width / vbw


class Renderer:
    def __init__(self, song, score, sync, log=print):
        self.song, self.score, self.log = song, score, log
        lay = song.layout
        self.W, self.H, self.fps = lay["width"], lay["height"], lay["fps"]
        self.cursor_lag = lay["cursor_lag_seconds"]
        self.n_slots = max(2, int(lay["rows_on_screen"]))
        self.row_span = score.rows(lay["measures_per_row"])
        self.n_rows = len(self.row_span)

        knots = sync["knots"]
        self.kq = [k[0] for k in knots]
        self.kt = [k[1] for k in knots]
        self.structure = sync["structure"]
        self.bar = score.beats_per_measure * sync["structure"]["quarter_dur"]
        self.bpm = 60.0 / sync["structure"]["quarter_dur"]

        strips, svgs, onsets, pages, svg_scale = _render_strips(
            song.rows_xml, self.n_rows, self.W)

        # fit every slot vertically; shrink uniformly if the systems are tall
        n = self.n_slots
        max_h = max(s.height for s in strips)
        avail = self.H - HEADER_H - BOTTOM_MARGIN
        fit = min(1.0, (avail - (n - 1) * SLOT_GAP) / (n * max_h))
        if fit < 1.0:
            strips = [s.resize((int(s.width * fit), int(s.height * fit)),
                               Image.LANCZOS) for s in strips]
            max_h = max(s.height for s in strips)
        self.strips = strips
        self.strip_w = strips[0].width
        self.x0 = (self.W - self.strip_w) // 2
        block = n * max_h + (n - 1) * SLOT_GAP
        top = HEADER_H + max(0, (avail - block) // 2)
        self.slot_y = tuple(top + i * (max_h + SLOT_GAP) for i in range(n))
        self.log(f"{self.n_rows} rows, strip {self.strip_w}x{max_h} "
                 f"(fit {fit:.2f}), slots at y={self.slot_y}")

        self._build_cursor_track(svgs, onsets, pages, svg_scale * fit)
        self._build_countdowns()

        f = ImageFont.truetype
        self.f_big, self.f_mid, self.f_sml = f(FONT_BOLD, 150), f(FONT_BOLD, 44), f(FONT_BOLD, 30)
        self.f_end = f(FONT_BOLD, 120)

    def q_to_t(self, q):
        return float(np.interp(q, self.kq, self.kt))

    def _build_cursor_track(self, svgs, onsets, pages, scale):
        """Per row, a monotone (time -> x) track through the note heads, pinned
        to the row's own start and end so the sweep spans the full system."""
        row_pts = [[] for _ in range(self.n_rows)]
        widths = [_glyph_widths(s) for s in svgs]
        located = 0
        for q, nid in onsets:
            page = pages[nid]
            xy = _note_xy(svgs[page - 1], nid, widths[page - 1])
            if xy is None:
                continue
            located += 1
            row_pts[page - 1].append((self.q_to_t(q), xy[0] * scale + self.x0))
        self.log(f"notes located: {located}/{len(onsets)}")
        if located < 0.8 * len(onsets):
            raise RuntimeError("verovio SVG note positions not readable; "
                               "the cursor would be wrong")

        x_left = 0.055 * self.strip_w + self.x0
        x_right = 0.985 * self.strip_w + self.x0
        # The row holding the final note is where the video ends, visually. Its
        # track gets no right-edge pin, so the bar crosses the last note over its
        # written length and stops on the closing barline. Sweeping to the strip
        # edge would carry the eye off the staff; freezing on the note's onset
        # would hide the note itself.
        self.last_row = max(r for r in range(self.n_rows) if row_pts[r])
        last_note = self.score.pitched[-1]
        end_t = self.end_t = self.q_to_t(last_note[0] + last_note[1])
        bl = _final_barline_x(svgs[self.last_row])
        end_x = (bl * scale + self.x0) if bl else max(x for _, x in row_pts[self.last_row])

        def edge(pts, t, fallback):
            """Where the row's own timeline reaches at t.

            With proportional spacing x is linear in time, so a line through the
            row's notes extrapolates its start and end honestly. Fixed fractions
            of the strip cannot: they ignore the clef, and they made the cursor
            enter every row behind its first note and overshoot its last one.
            """
            if len(pts) < 2:
                return fallback
            a, b = np.polyfit([p[0] for p in pts], [p[1] for p in pts], 1)
            return float(np.clip(a * t + b, 0.02 * self.W, 0.99 * self.W))

        self.rows_t, self.track = [], []
        for r, (first, end) in enumerate(self.row_span):
            t0 = self.q_to_t(self.score.measure_q(first))
            t1 = self.q_to_t(self.score.measure_q(end))
            pts_r = sorted(row_pts[r])
            # A row whose first note is on the downbeat gives the cursor nowhere
            # to come from: it materialises already sitting on the note. So the
            # row opens early, at the blank left of the staff, and the bar runs
            # into the first note at the row's own speed -- an entry at any other
            # rate would read as the cursor lurching.
            #
            # The run-in is measured back from the first note, not from the
            # row's fitted line. Engraved spacing is not proportional: a dotted
            # half takes the room of a couple of eighths, so a line fitted
            # through a row of eighths lands left of the staff at the downbeat
            # and the run-in collapsed to nothing on every such row.
            t_in, entry_x = t0, edge(pts_r, t0, x_left)
            if len(pts_r) >= 2:
                a, _ = np.polyfit([p[0] for p in pts_r], [p[1] for p in pts_r], 1)
                if a > 0:
                    t_first, x_first = pts_r[0]
                    t_in = float(np.clip(t_first - (x_first - x_left) / a,
                                         t0 - ROW_RUN_IN, t0))
                    entry_x = float(np.clip(x_first - a * (t_first - t_in),
                                            0.02 * self.W, x_first))
            self.rows_t.append((t_in, t1))
            edges = [(t_in, entry_x)]
            edges.append((end_t, end_x) if r == self.last_row
                         else (t1, edge(pts_r, t1, x_right)))
            pts = sorted(pts_r + edges)
            ts = np.maximum.accumulate([p[0] for p in pts])
            xs = np.maximum.accumulate([p[1] for p in pts])
            self.track.append((ts, xs))

    def _build_countdowns(self):
        """A bar countdown over every wait long enough to lose the pulse.

        Counted backwards from the entry in whole recording bars, so the "1"
        always lands on the bar immediately before the player comes in --
        including the bars the chart never wrote down: the lead-in before
        measure 1, and any measure the recording stretches.
        """
        min_bars = self.song.layout["countdown_min_bars"]
        head_lead = self.structure["head_bars"] * self.bar
        # Gate on the wait the player actually sits through, in recording bars.
        # Score quarters cannot decide this: the bars a chart omits at the head,
        # or compresses into one written measure, are invisible on paper and are
        # precisely the ones long enough to lose the pulse.
        self.counts = []
        waits = 0
        for q_start, q_end in self.score.melody_gaps(1.0):
            t_end = self.q_to_t(q_end)
            t_start = self.q_to_t(q_start)
            if q_start <= 0.0:
                t_start -= head_lead
            n = int(round((t_end - t_start) / self.bar))
            if n < min_bars:
                continue
            waits += 1
            for k in range(n):
                self.counts.append((t_end - (n - k) * self.bar,
                                    t_end - (n - 1 - k) * self.bar, n - k))
        self.log(f"countdown windows: {len(self.counts)} "
                 f"over {waits} waits")

    def frame_at(self, t):
        img = Image.new("RGB", (self.W, self.H), "white")
        dr = ImageDraw.Draw(img, "RGBA")

        # The cursor runs ahead of the sound so the player reads the cue before
        # attacking it. The row has to turn on that same clock: switching on t
        # would drop the cursor into the new row already a full lead inside it,
        # skipping its first notes.
        tc = t - self.cursor_lag
        r = 0
        for i, (t0, _) in enumerate(self.rows_t):
            if tc >= t0:
                r = i
        r = min(r, self.last_row)   # never advance past the note being held
        # the row being played keeps its slot and the ones after it fill the
        # slots below, wrapping: a slot is only ever rewritten while the eye is
        # elsewhere, which is what makes the next row already static when the
        # cursor arrives
        n = self.n_slots
        cur_slot = r % n
        slots = {(cur_slot + k) % n: r + k
                 for k in range(n) if r + k < self.n_rows}
        for slot, row in slots.items():
            img.paste(self.strips[row], (self.x0, self.slot_y[slot]))
        for y in self.slot_y[1:]:
            dr.line([(0, y - SLOT_GAP // 2), (self.W, y - SLOT_GAP // 2)],
                    fill=(210, 210, 210), width=2)

        # the header stacks what identifies the piece down the left edge and
        # keeps the right edge for the one thing that changes, so the middle
        # stays free for the countdown: a single line across the top left the
        # count nowhere to sit that was both centred and clear of the text
        dr.text((40, TITLE_Y), self.song.title, font=self.f_mid, fill=(40, 40, 40))
        sub = ["  ·  ".join(x for x in (self.song.credit,
                                        f"{self.bpm:.0f} bpm") if x)]
        if self.song.instrument:
            sub.append(self.song.instrument)
        for i, line in enumerate(sub):
            dr.text((40, SUB_Y + i * SUB_STEP), line, font=self.f_sml,
                    fill=(120, 120, 120))
        w_sub = max(dr.textlength(line, font=self.f_sml) for line in sub)
        m0, m1 = self.row_span[r][0] + 1, self.row_span[r][1]
        label = f"compás {m0}–{m1}" if m1 > m0 else f"compás {m0}"
        dr.text((self.W - 40 - dr.textlength(label, font=self.f_sml), 40),
                label, font=self.f_sml, fill=(120, 120, 120))

        ts, xs = self.track[r]
        cx = float(np.interp(tc, ts, xs))
        y0 = self.slot_y[cur_slot]
        y1 = y0 + self.strips[r].height
        dr.rectangle([cx - 34, y0, cx + 10, y1], fill=(255, 40, 40, 46))
        dr.rectangle([cx - 3, y0, cx + 3, y1], fill=(220, 30, 30, 150))

        for t0, t1, n in self.counts:
            if t0 <= t < t1:
                # label, bar and number read as one block, so the block is
                # centred and its pieces measured: pinning each to its own
                # offset from the centre left a one-digit count sitting off to
                # the left of a two-digit one
                lab = self.song.layout["countdown_label"]
                num = str(n)
                w_lab = dr.textlength(lab, font=self.f_mid)
                w_num = dr.textlength(num, font=self.f_big)
                block = w_lab + COUNT_GAP + w_num
                x = (self.W - block) / 2
                # the number is tall enough to reach both header lines, so it
                # gives way to them: centred where there is room, nudged off
                # centre only where a long credit or a long instrument reaches
                # in
                left = 40 + w_sub + COUNT_GAP
                right = (self.W - 40 - dr.textlength(label, font=self.f_sml)
                         - COUNT_GAP - block)
                x = min(max(x, left), max(right, left))
                dr.text((x, 18), lab, font=self.f_mid, fill=RED + (255,))
                dr.text((x + w_lab + COUNT_GAP, -10), num, font=self.f_big,
                        fill=RED + (255,))
                frac = (t - t0) / (t1 - t0)
                dr.rectangle([x, 80, x + w_lab * (1 - frac), 96],
                             fill=(230, 30, 30, 130))

        intro = self.song.layout["intro_seconds"]
        if self.song.instrument and t < intro:
            # fades over its last second so the staff underneath does not pop in
            a = min(1.0, intro - t)
            y0, y1 = self.slot_y[0], self.slot_y[-1] + self.strips[0].height
            dr.rectangle([0, y0, self.W, y1], fill=(255, 255, 255, int(235 * a)))
            cy = (y0 + y1) / 2
            w = dr.textlength(self.song.instrument, font=self.f_mid)
            dr.text(((self.W - w) / 2, cy - 22), self.song.instrument,
                    font=self.f_mid, fill=RED + (int(255 * a),))

        if t >= self.end_t:
            self._closing_card(dr, (self.last_row + 1) % self.n_slots,
                               min(1.0, (t - self.end_t) / 0.5))
        return img

    def _closing_card(self, dr, slot, a):
        """Fills the slot the last row leaves empty once the final note ends:
        with no next row to show, a summary reads as an ending rather than a
        rendering gap."""
        y0 = self.slot_y[slot]
        span = self.q_to_t(self.score.q_total) - self.q_to_t(0.0)
        facts = [f"{self.score.n_measures} compases", f"{self.bpm:.0f} bpm",
                 f"{int(span // 60)}:{int(span % 60):02d}", self.song.instrument]
        for text, font, dy, col in (("Fin", self.f_end, 30, (40, 40, 40)),
                                    ("  ·  ".join(x for x in facts if x),
                                     self.f_sml, 190, (120, 120, 120))):
            w = dr.textlength(text, font=font)
            dr.text(((self.W - w) / 2, y0 + dy), text, font=font,
                    fill=col + (int(255 * a),))


def preview(song, score, sync, times=None, log=print):
    """Stills at interesting moments: every countdown, the entry, each row edge
    sampled. Cheaper than a full render when checking alignment by eye."""
    r = Renderer(song, score, sync, log=log)
    if not times:
        entry = r.q_to_t(score.pitched[0][0])
        times = [entry - 2.0, entry + 0.5]
        times += [t0 + 0.4 for t0, _, n in r.counts if n in (1, 3)]
        times += [r.rows_t[i][0] + 1.0
                  for i in (r.n_rows // 3, 2 * r.n_rows // 3, r.n_rows - 1)]
    # a re-preview replaces the old stills; stale ones from a previous
    # alignment are indistinguishable from current ones by eye
    shutil.rmtree(song.preview_dir, ignore_errors=True)
    os.makedirs(song.preview_dir, exist_ok=True)
    out = []
    for t in sorted(set(round(max(t, 0.0), 2) for t in times)):
        path = os.path.join(song.preview_dir, f"t{t:07.2f}.png")
        r.frame_at(t).save(path)
        out.append(path)
    log(f"{len(out)} preview stills in {song.preview_dir}")
    return out


def _probe_video(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate", "-of", "json", path],
        check=True, capture_output=True, text=True).stdout
    st = json.loads(out)["streams"][0]
    num, den = st["r_frame_rate"].split("/")
    return st["width"], st["height"], float(num) / float(den)


def passthrough(song, src, dest, log=print):
    """A song whose video is already finished: add the card and the silence.

    Some backing tracks are published as play-alongs already -- staff, cursor
    and audio in one file. Re-engraving one would replace a reading that works
    with a worse one, so the only things missing are what every song here
    carries anyway: the horn named up front, silence at the end so the video
    can sit in a playlist without the next one clipping its ending, and, for a
    track that opens straight onto the tune, silence at the front to stand in
    for the countdown an engraved song would have had.
    """
    w, h, fps = _probe_video(src)
    intro = song.layout["intro_seconds"] if song.instrument else 0.0
    lead = song.layout["lead_seconds"]
    tail = song.layout["tail_seconds"]
    # Both pads go on before the card does, so that the card covers the added
    # silence rather than the first phrase -- which is the whole reason a
    # passed-through song wants a lead at all. A frozen first frame reads as
    # "not started yet"; the same frame under a red label reads as an opening
    # title, which is what it is.
    # the trim seeks the input rather than filtering it: this path re-encodes
    # both streams anyway, so the cut is free here and frame-accurate
    inputs = (["-ss", f"{song.trim_seconds:.3f}"] if song.trim_seconds
              else []) + ["-i", src]
    afilt = [f"adelay={round(lead * 1000)}:all=1"]
    if song.gain_db:
        afilt.append(f"volume={song.gain_db:+.2f}dB")
    afilt.append(f"apad=pad_dur={tail:.3f}")
    chain = [f"[0:v]tpad=start_mode=clone:start_duration={lead:.3f}"
             f":stop_mode=clone:stop_duration={tail:.3f}[p]",
             "[0:a]" + ",".join(afilt) + "[a]"]
    vlabel = "[p]"

    if intro > 0:
        card = Image.new("RGBA", (w, h), (255, 255, 255, 235))
        dr = ImageDraw.Draw(card)
        # the name sets its own size: one that fits a soprano's long label would
        # leave a short one lost in the middle of a 1080p frame
        size = max(20, int(h * 0.06))
        while size > 20:
            font = ImageFont.truetype(FONT_BOLD, size)
            if dr.textlength(song.instrument, font=font) <= 0.8 * w:
                break
            size -= 2
        tw = dr.textlength(song.instrument, font=font)
        dr.text(((w - tw) / 2, (h - size) / 2), song.instrument,
                font=font, fill=RED + (255,))
        card_path = os.path.join(song.build, "card.png")
        card.save(card_path)
        inputs += ["-loop", "1", "-framerate", f"{fps:.4f}", "-t", str(intro),
                   "-i", card_path]
        fade = min(1.0, intro / 2)
        chain += [f"[1:v]format=rgba,fade=out:st={intro - fade:.2f}"
                  f":d={fade:.2f}:alpha=1[c]",
                  # pass, not the default repeat: once the card's single frame
                  # runs out the source has to show through untouched
                  "[p][c]overlay=0:0:eof_action=pass[v]"]
        vlabel = "[v]"

    if os.path.exists(dest):
        os.remove(dest)             # iterate in place, never accumulate
    log(f"{w}x{h} at {fps:.2f} fps; lead {lead:.1f}s, card {intro:.0f}s, "
        f"tail {tail:.1f}s"
        + (f", gain {song.gain_db:+.1f} dB" if song.gain_db else ""))
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", *inputs,
         "-filter_complex", ";".join(chain), "-map", vlabel, "-map", "[a]",
         "-c:v", "libx264", "-preset", "medium", "-crf", "18",
         "-pix_fmt", "yuv420p", "-c:a", "libopus", "-b:a", "192k", dest],
        check=True)
    log(f"wrote {dest} ({os.path.getsize(dest) / 1e6:.1f} MB)")
    return dest


def render_video(song, score, sync, audio_path, audio_len, log=print,
                 span=None):
    """span=(from, to) renders just those seconds -- the fast loop for settling
    align.offset by ear, thirty seconds instead of four minutes.

    A segment writes to the SAME path as the full render. One filename per song,
    always overwritten, is what a person can keep open in a player and re-watch;
    a new name per run makes them hunt for the file every time. A clip re-encodes
    its audio so the seek is sample-accurate; the full render stream-copies.
    """
    r = Renderer(song, score, sync, log=log)
    tail = song.layout["tail_seconds"]
    # An engraved song's lead is normally its countdown, which is as long as
    # the recording's own intro and no longer. Where that is not enough time to
    # get the horn up, this holds the opening frame before the backing track
    # starts. A clip does not take it: a clip's span is score time, and pushing
    # it down by the lead would spend a quarter of a 40-second window on a
    # still frame instead of on the bars being judged.
    lead = 0.0 if span else song.layout["lead_seconds"]
    # a clip carries the trim too: it is judged by playing along with it, and a
    # clip at a level the finished video will not have is judged against the
    # wrong thing
    gain = [f"volume={song.gain_db:+.2f}dB"] if song.gain_db else []
    if span:
        t_from, t_to = span
        out = song.output
        audio_args = ["-ss", str(t_from), "-t", str(t_to - t_from), "-i", audio_path]
        codec = (["-af", ",".join(gain)] if gain else []) \
            + ["-c:a", "libopus", "-b:a", "160k"]
    else:
        # A negative tail cuts instead of padding, for a recording that ends on
        # dead air the publisher left rather than on the music. Capping the
        # output is the whole mechanism: the frame loop already stops at t_to,
        # and -t makes the audio stop with it instead of running on alone.
        t_from, t_to = 0.0, lead + audio_len + tail
        out = song.output
        audio_args = ["-i", audio_path]
        # A lead has to be real samples. -itsoffset would be free -- the stream
        # would still copy through bit for bit -- but all it moves is the first
        # packet's timestamp, and what the gap MEANS is then up to whatever
        # opens the file: ffmpeg and most players hold silence, and a
        # transcoder that instead pulls the audio forward to zero drops the
        # whole song ten seconds out of step with a picture that starts on
        # time. This file is uploaded to be transcoded, so it must not be
        # readable two ways. One generation of opus is the price, and it buys
        # a head that is silent by construction. Levels are untouched: this is
        # a transcode, not a re-level.
        # The tail has to be real samples for the same reason the lead does.
        # Padding only the video leaves a stream that stops before the picture,
        # and what that gap MEANS is then up to the transcoder: silence, a
        # truncated video, or a complaint. mix.level pads its own output, which
        # is why a song with `loudness` never showed this and the four without
        # it did -- the pad belonged to the chain, not to the leveller.
        af = ([f"adelay={round(lead * 1000)}:all=1"] if lead else []) + gain \
            + ([f"apad=pad_dur={tail:.3f}"] if tail > 0 else [])
        codec = (["-af", ",".join(af), "-c:a", "libopus", "-b:a", "192k"]
                 if af else ["-c:a", "copy"])
    if os.path.exists(out):
        os.remove(out)             # iterate in place, never accumulate
    n_frames = int((t_to - t_from) * r.fps)
    cmd = ["ffmpeg", "-y", "-v", "error",
           "-f", "rawvideo", "-pix_fmt", "rgb24",
           "-s", f"{r.W}x{r.H}", "-r", str(r.fps), "-i", "-",
           *audio_args, "-map", "0:v", "-map", "1:a",
           "-c:v", "libx264", "-preset", "medium", "-crf", "18",
           "-pix_fmt", "yuv420p", *codec,
           *(["-t", f"{t_to:.3f}"] if tail < 0 and not span else []), out]
    log(f"encoding {n_frames} frames ({t_from:.0f}-{t_to:.0f}s"
        + (f", {lead:.0f}s lead" if lead else "") + f") -> {out}")
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    for i in range(n_frames):
        # clamped, not shifted: every frame inside the lead is the frame the
        # song opens on, so the picture waits with the player
        proc.stdin.write(
            r.frame_at(max(0.0, t_from + i / r.fps - lead)).tobytes())
        if i % (r.fps * 30) == 0:
            log(f"  {i}/{n_frames} frames ({i / r.fps:.0f}s)")
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg exited {proc.returncode}")
    out_codec = _audio_codec(out)
    if not span:
        src_codec = _audio_codec(audio_path)
        # The guard still holds with a lead: the codec, rate and channel count
        # have to survive the silence being prepended, even though the samples
        # no longer do.
        if src_codec != out_codec:
            raise RuntimeError(f"audio was re-encoded: {src_codec} -> {out_codec}")
        why = ([f"{lead:.0f}s of real silence at the head"] if lead else []) \
            + ([f"{tail:.0f}s of it at the tail"] if tail > 0 else []) \
            + ([f"a {song.gain_db:+.1f} dB trim"] if song.gain_db else [])
        how = (f"audio {out_codec}, re-encoded once to carry "
               + " and ".join(why) if why
               else f"audio {out_codec} copied through untouched")
        log(f"wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB), {how}")
    else:
        log(f"wrote {out} ({os.path.getsize(out) / 1e6:.1f} MB)")
    return out


def _audio_codec(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=codec_name,sample_rate,channels", "-of", "csv=p=0", path],
        check=True, capture_output=True, text=True).stdout.strip()
    return out
