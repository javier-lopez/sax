# infra — play-along video pipeline

Turns *a recording on YouTube* + *a lead sheet in MusicXML* into a karaoke-style
play-along video: two staff rows on screen, a cursor sweeping the one you are
playing, and a bar countdown over every wait.

Extracted from `reloj/`, which had grown the engine and the song into the same
directory. A song directory now holds only inputs and outputs.

```
./infra/run.sh new <dir> <youtube-url> <score.mxl> "Title" "Credit"
./infra/run.sh <song-dir> [stage ...]

./infra/run.sh reloj                      # fetch + align + render
./infra/run.sh reloj align preview        # re-fit and eyeball it
./infra/run.sh test                       # the pipeline's own tests
```

Nothing is installed on the host: `run.sh` builds `sax-playalong-infra` on first
use and runs everything inside it as the invoking user. It builds only when the
image is missing, so after editing `Dockerfile` or `requirements.txt` build it
yourself: `docker build -t sax-playalong-infra:latest infra`, then run the tests.

Python packages are pinned in `requirements.txt`. An unpinned rebuild once
brought verovio 6.5.0, whose wheel has no Leland font and whose SVG defines
glyphs differently: the scores came out in another face and the cursor lost its
centring, both without an error. Both now stop the render.

## Stages

| stage | reads | writes |
|---|---|---|
| `scaffold` | the score's metronome mark | `song.json` |
| `fetch` | `source` URL or the `audio` input | `build/audio.*`, `build/analysis.wav` |
| `align` | score + wav | `build/sync_map.json` |
| `preview` | sync map | `build/preview/*.png` |
| `clip F T` | sync map + audio | the `output` video, seconds F..T only |
| `render` | sync map + audio | the `output` video, and `build/levelled.opus` when the song sets `loudness` |

`run.sh new` is `scaffold` + `fetch` + `align` + a clip to listen to; it also
copies the score into the song directory. A bare `run.sh <song>` means `fetch`,
`align`, `render`.

Every invocation re-engraves the score first, whatever the stage: `build/score.xml`
is unpacked from the `.mxl` and `build/score_rows.xml` is the same score with a
page break at every row start. They are cheap and always current, so no stage has
to declare them.

Each stage reuses what the previous one left behind, so re-rendering never
re-downloads and re-aligning never re-fetches. Rebuilds **replace**: the output
video and the preview stills are cleared before they are written, and a real
download clears the audio slot first, so two formats can never sit side by side
for the muxer to pick between.

The sync map carries a stamp of what it was built from: the `align` block
(without its `_` notes), `source`, `trim_seconds`, and the contents of the score
and the recording. `preview`, `clip` and `render` compare it first and re-align
when something changed, so an `offset` edited by hand reaches the next render. A
map with no stamp is kept if it agrees with `song.json`. With `align.lock` set
nothing is re-aligned on its own: a map that contradicts the lock stops the run,
and only an explicit `align` rebuilds it. A new `source` re-aligns but does not
re-download; delete `build/audio.*` for that.

## A song directory

```
mysong/
  song.json          <- the only thing you author
  mysong.mxl         <- input
  mysong_playalong.mkv  <- output
  build/             <- everything derived; safe to delete
```

## song.json

```json
{
  "title": "El Círculo de la Vida",
  "credit": "Elton John",
  "instrument": "YDS-120: S11 (soprano, si bemol)",
  "source": "https://github.com/javier-lopez/sax/releases/download/mirror/el-rey-leon.webm",
  "score_source": "https://musescore.com/user/.../scores/...",
  "score": "el-rey-leon.mxl",
  "output": "el-rey-leon_playalong.mkv",
  "layout":  { "measures_per_row": 4, "countdown_label": "ESPERA",
               "countdown_min_bars": 2, "tail_seconds": 10.0,
               "cursor_lag_seconds": -0.28 },
  "align":   { "quarter_dur": [0.7147], "t0": [-4.0, 30.0, 0.02],
               "transpose": [10], "offset": 1.18 }
}
```

Every key has a default in `playalong/config.py`; a song states only what it
changes. Keys prefixed with `_` are free-text notes and are never read — the
scaffold leaves an `_tempo` note explaining the sweep it chose.

### Top level

| key | what it does |
|---|---|
| `title`, `credit` | the header's first two lines |
| `instrument` | the horn the chart is written for. Shown on the opening card, under the credit in the header, and on the closing card. A reader who grabs the wrong horn is off by a transposition before the first note |
| `source` | the URL `fetch` downloads. A site page, or a direct link to a file — see **The mirror** |
| `audio` | a recording already in the song directory, used *instead* of `source`. Then it is an input, not a download, and belongs beside the score rather than in `build/`. No song here uses it |
| `score_source` | where the `.mxl` was exported from. **Read by no code** — it is there so the next person can find the master |
| `score`, `output` | the `.mxl` in, the video out. **Omit `score`** and the song is passed through instead of engraved: its `source` is already a finished play-along, so `fetch` + `render` only wrap it in the card and the `lead_seconds` / `tail_seconds` silence. `align`, `preview` and `clip` refuse to run |
| `trim_seconds` | seconds to drop off the FRONT of the recording, for a source that opens with something that is not the music. Belongs here and not in the mirror; see **Cutting the front off** |
| `gain_db` | a plain trim in dB, and nothing else. For a song that only sits wrong *next to its neighbours* in a playlist; see **Two different volume knobs** |
| `loudness` | opt-in level shaping; see **Loudness** |

### `layout`

| key | default | what it does |
|---|---|---|
| `width`, `height`, `fps` | 1920, 1080, 30 | the frame |
| `measures_per_row` | 4 | *nominal* row width; see **Rows** |
| `countdown_label` | `"ESPERA"` | the word beside the count |
| `countdown_min_bars` | 2 | shortest wait that earns a countdown, in recording bars. Also gates which waits `loudness` lifts |
| `cursor_lag_seconds` | -0.48 | the player's lead; see **Where the cursor sits** |
| `tail_seconds` | 10.0 | silence this pipeline *adds* after the last note. **Negative cuts instead**, for a recording that ends on dead air the publisher left rather than on the music; so the video can sit in a playlist without the next one clipping its ending. It is a pad, not a target: it never describes how much silence the finished video ends with, only how much was appended. See **Silence is either added or inherited** |
| `lead_seconds` | 0.0 | silence held *before* the first note, for where the countdown is not enough time to get the horn up. The picture holds its opening frame and the audio is pushed back by real samples; see **Silence is either added or inherited** for why it may not be a timestamp offset |
| `intro_seconds` | 8.0 | how long the instrument card covers the staves at the start, fading out over the last second |

### `align`

`quarter_dur` and `t0` are `[start, stop, step]` sweeps; every other list is a
list of candidates to try. A one-element list pins a value.

| key | default | what it absorbs |
|---|---|---|
| `quarter_dur`, `t0` | `[0.45, 1.10, 0.002]`, `[-1.0, 30.0, 0.02]` | tempo, and where the form starts in the file |
| `head_bars` | `[0]` | accompaniment bars before the score's measure 1 |
| `transpose` | `[0]` | semitone rotation of the score's pitch classes to match the audio. **Matching only — the engraved score is never transposed** |
| `stretch` | `[]` | `{"measure": M, "extra_bars": [...]}` — a written measure the recording plays over more bars |
| `offset` | 0.0 | seconds added to every knot, settled by ear; see **Settling the offset** |
| `anchors` | `[]` | `[[measure, seconds], ...]` — a piecewise-linear offset curve, for a take that does not hold one tempo. Overrides the flat `offset`. Write one with `offset=<measure>:<seconds>` on the command line |
| `entry_window` | `null` | `[lo, hi]` seconds the melody entry must fall inside |
| `lock` | `null` | bypasses the search entirely; see **`lock`** |

## Rows

`measures_per_row` is a target, not a rule. `Score.rows` plans the rows and two
things override the width:

A **multi-measure rest of `MULTIREST_ROW_BARS` bars or more is one row of its
own**. Verovio lays a multi-rest out as a single element and drops any break
encoded inside it, so it cannot be cut anyway — and one "wait 18" block reads
better than the same wait chopped into rows.

A shorter one flows into the row beside it. The argument above is about *long*
waits: the block earns its row by replacing a count the player would otherwise
have to keep. A block reading "1" replaces nothing — the player can see one
empty bar — so it spends a whole page turn on a single bar of silence.
`tequila` is where this showed up: three one-bar rests cost it two rows out of
twenty-four, since the bars those rows held still have to sit somewhere. The
threshold is **3** because that is the shortest rest any settled song gives its
own row (`cant-help-falling-in-love`), which makes it the lowest value that
leaves every approved layout untouched.

A short rest also may not be **cut**. It is one element to verovio either way,
so a row boundary landing inside one silently yields fewer pages than rows;
`rows()` marks those indices unbreakable. The count check in
`render._render_strips` is what catches it when something slips — it did, the
day the costs below changed and the old plans' luck ran out.

Between rests, a dynamic program splits the stretch into rows. Every term in
`_plan_segment` answers the same question: what does the eye have to do here?

| term | value | what it buys |
|---|---|---|
| `SWEEP` | 2.0 x `max(0, width/n - 1)` | how fast the cursor crosses a row. A lone bar at a nominal four sweeps the screen in a quarter of the usual time and reads as a lurch; a *wide* row only slows the cursor, which costs nothing, so this term is one-sided |
| `OFF_WIDTH` | 0.25 x `abs(n - width)` | tidiness alone, small, for when nothing else is at stake |
| `BAD_START` | 3.0 | opening a row on a note of a half or longer: the held note is where the jump should have happened, and starting there spends it |
| `GOOD_END` | 0.5 credit | closing on one, for the same reason |
| `GOOD_REST` | 1.0 credit | opening on a rest. Better than a held note and a different kind of better: a held note frees the eye while the fingers stay committed, a rest frees both |

The rest credit is worth exactly one bar of width, so the planner will stretch
or shrink a row by a bar to land the next one on silence and no further. That
is the trade a player asks for: jump the eye during a rest rather than in the
middle of a phrase.

The width cost was flat at 1.0 until a player reported a bar sweeping past
"extremadamente rapido" — it was alone on its row, and a flat cost made a
one-bar row and a three-bar row equally priced, so the planner had no reason to
prefer splitting 33 bars as 7x4+5 over 8x4+1. Squaring the deviation fixed that
bar and cost `cant-help-falling-in-love` two extra mid-phrase jumps; a linear
cost did exactly the same, which is the tell that the *shape* was wrong rather
than the constant. Both punish a wide row, and a wide row is not a defect. The
ratio above is the model that survived: measured over every engraved song it
leaves none worse on any count — row totals equal or lower, rest landings up
from 0 to 34 across the repertoire, no row left alone with a single bar.

So the header prints `compás 12–16`, not a fixed count, and two rows on screen
can be different widths.

## Loudness

By default the downloaded stream is muxed untouched. A song that sets
`loudness` opts into level shaping instead: `playalong/mix.py` writes
`build/levelled.opus` and the render muxes that.

This exists because a backing track is mastered for listening, not for playing
over. Its quiet intro and its loud chorus are correct on their own terms and
wrong for a player who needs the sections they play to sit above the ones they
count through. The shaping is **score-driven**: it knows where the bars are,
so a change can land on a barline instead of drifting across one.

```json
"loudness": {
  "target": -14.0, "peak": -2.0, "rest_boost_db": 1.5, "ramp_bars": 2,
  "sections": [
    { "from_measure": 1,  "to_measure": 18, "db": -1.5, "to_db": 3.0, "flatten": true },
    { "from_measure": 19, "to_measure": 34, "db": 7.0 },
    { "from_measure": 51, "to_measure": 66, "db": 5.5, "enter_bars": 8 }
  ],
  "crescendo": { "from_measure": 75, "db": 1.0, "ramp_bars": 4 },
  "ending": { "fade_s": 1.5 }
}
```

The gain at any moment is two curves added:

1. **Levelling.** The recording's EBU R128 momentary loudness, smoothed by a
   sliding *median* five bars wide, inverted. A median ignores a single loud
   stab the way a mean cannot. Clipped to +24 / −12 dB.
2. **Intent**, read off the score: `rest_boost_db` over every melody gap long
   enough to earn a countdown, plus each `sections` entry, plus a closing
   `crescendo`.

| key | what it does |
|---|---|
| `target`, `peak` | final static shift to this integrated LUFS, then a limiter at this peak |
| `rest_boost_db` | lift over the waits, where nothing is being played over the track |
| `ramp_bars` | bars a section takes to arrive, by default |
| `sections[].from_measure`, `.to_measure` | inclusive, in written measures |
| `sections[].db`, `.to_db` | flat lift, or a ramp across the section |
| `sections[].flatten` | also squash the section's *internal* swings, on a one-bar window |
| `sections[].enter_bars` | override `ramp_bars` for this entry. `0` lands it on the barline |
| `crescendo` | a final lift starting at `from_measure`, reaching `db` over `ramp_bars` |
| `ending.fade_s` | seconds to fade after the recording's last hit |

Two behaviours are worth knowing because they are not obvious from the keys.
A **rise anticipates and a drop lands on the barline** (`max(step, ahead)`):
arriving at full level exactly when a loud section starts sounds late, while
dropping early cuts the bar that was still playing. And the gain **freezes at
the recording's last hit**, so the levelling cannot hunt for signal in the tail
and amplify the room — the boom sounds and stops, it does not ring.

Set it by ear in ≥3 dB steps. Below about 1 dB nothing is audible and the probe
is wasted.

## Audio quality

`fetch` asks for `bestaudio` sorted by bitrate then sample rate, and the render
muxes it with `-c:a copy` — a bitstream copy, never a re-encode. The render then
re-probes the output and fails if the codec changed, so a silent transcode
cannot ship.

When `loudness` is set that guarantee moves one file along: the shaped audio is
encoded once, to Opus at 192 kb/s, and *that* is what ships untouched. The
re-probe compares against it, so the check still holds — it just now promises
"the levelled copy shipped whole" rather than "the recording did". The result is
cached against a stamp of its inputs, so re-rendering does not re-level.

The image carries **deno** because yt-dlp needs a JavaScript runtime or it warns
that some formats may be missing, which would quietly cap the audio below the
best available. `--js-runtimes node` is accepted and then ignored by this
version; only deno is actually implemented.

## How the alignment works, and why it is not DTW

A lead sheet is not a transcription of the record. It leaves out the
accompaniment bars before the tune starts, and it compresses a multi-bar break
into one written measure labelled "guitar x4". No monotone warping of the paper
onto the recording exists, which is why the DTW and beat-tracking attempts in
`experiments/` all failed on real charts.

What does exist is a *steady grid* plus a small integer description of what the
paper left out. So the pipeline searches that description directly, over the
`head_bars`, `stretch`, `quarter_dur`, `t0` and `transpose` candidates above.

Each candidate is scored by the cosine between the score's harmony template and
the audio chroma at the quarters it predicts — only on quarters that carry
melody, since rests are evidence-free.

**Always check `transpose`.** An alto sax chart sounds three semitones from the
paper. Search a wrong key and the correlation still reports a confident winner;
it is just wrong. A trustworthy fit has a clear margin over the runner-up key,
and its recovered bpm agrees with the score's own metronome mark.

**And check the tempo, not just the phase.** A winner half a percent off the
true tempo still correlates well — chroma is forgiving over four bars — and
turns into a second of drift by the end of the piece. `el-rey-leon` won at 83.03
bpm against a true 83.95 and looked right for fifty bars. If a human reports the
cursor drifting further out the longer it plays, the offset is not the problem;
pin `quarter_dur` to a single measured value and re-derive the offset.

## `lock`

Correlation maximises harmonic agreement, not playability. Once the numbers are
settled by ear, put them in `align.lock` and the search is skipped entirely:

```json
"lock": { "head_bars": 6, "extra_bars": [1],
          "quarter_dur": 0.682, "t0": 1.358, "transpose": 0 }
```

`reloj` ships locked — those are hand-tuned values, and re-deriving them would
be a regression.

## Settling the offset by ear — the one manual step

**Every song here is a play-along: the melody is not in the recording, by
design.** That is not a quirk of one track, it is what the format is. The
player supplies the melody.

The consequence is structural. Harmony correlation reads the accompaniment, and
an accompaniment holds one chord for whole bars — so it pins down **tempo** and
**key** decisively, and says almost nothing about **absolute phase**. Measured
on `cant-help-falling-in-love`: the eight best candidates spanned `t0` from
1.24s to 2.74s while correlation moved 0.027, and a per-window sweep found
"best" offsets scattered over ±1s with correlation differences in the third
decimal. A flat surface is not a wrong answer, it is *no* answer.

Three sharper anchors were tried and none survives this material:

| anchor | why it fails here |
|---|---|
| melody f0 (`pyin`) | the melody is absent — 1 confident frame in 8142 |
| onset envelope | aliases onto the accompaniment's subdivision; on a triplet ballad it peaks every ~0.3s, and its global maximum pointed the wrong way |
| beat tracking | inherits the same subdivision ambiguity |

So the ear settles it, and `align.offset` is a first-class part of every song's
setup rather than an escape hatch. Positive moves the whole map later — cursor,
row flips and countdowns together, which is what you want: if the map is early,
everything is early.

The loop, roughly twenty seconds per try:

```
./infra/run.sh <song> align clip 8 30 offset=0.6    # writes it into song.json
# listen to the output video, adjust, repeat
./infra/run.sh <song> render                        # only when it sounds right
```

`offset=<measure>:<seconds>` instead writes an entry into `align.anchors`, for a
take whose tempo moves: the offset then interpolates between the measures you
have pinned rather than applying flat.

## Where the cursor sits

Verovio anchors a notehead at its **left edge**. Sweeping the cursor to that
anchor puts the bar on the note half a notehead early — about 0.1s at a ballad
tempo, which reads as "the bar says play, but the note starts a moment later".

The renderer therefore measures each notehead glyph from the SVG path and
centres the cursor on it. Being geometric, it is right at any tempo and any
scale, and it is per-glyph: a whole note is wider than a crotchet and gets a
bigger shift.

This is a separate, smaller term from `align.offset`: geometry moves the cursor
relative to the *notes*, the offset moves the whole map relative to the *audio*.
`layout.cursor_lag_seconds` is the third term and the player's own: it runs the
whole display ahead of the sound, rows included, so the cursor has crossed into
the next row before its first note is due. It defaults to `-0.48`.

The sign has been derived backwards three times, so here is the line that
settles it, from `Renderer.frame_at`:

    tc = t - self.cursor_lag

The cursor is drawn at score time `tc`. A **negative** lag makes `tc` later
than now, so the bar shows the future and runs **ahead** of the sound; a
**positive** lag makes `tc` earlier, so the bar lags **behind** and crosses
each note after it has sounded. The name is what misleads: a negative *lag*
is a lead, and reading it in prose costs a double negative every time.

Reach for `align.offset` first, since it is the one that moves the countdowns
too — and
never absorb a player's lead into it, because that is the only number in the
file with an external check.

The repo does not agree with itself on the lead, which is expected: each was
settled by ear on a different render.

**The sign in this table does not tell you which way the bar sits on screen.**
Read it as a correction, not as a position. Two numbers move the cursor and both
are settled by ear -- `align.offset` shifts the map against the audio, and
`cursor_lag_seconds` shifts the drawn bar against the map -- so whatever one did
not absorb, the other did. The three negative rows all sit on a large positive
offset (+1.18 to +1.35 s, against `tequila`'s +0.70 and `reloj`'s 0), and a
negative lag there is trimming a little off a delay the offset already
introduced, not pushing the bar ahead of the sound. Watched end to end, every
finished video has the cursor slightly **behind**, which is the project's
preference and what the player reports seeing.

The practical rule: a lag is only comparable to another song's when both songs'
offsets are comparable, and they are not. The authority on where the bar sits is
the render, so settle it by watching one -- never by reading this column.

| song | `cursor_lag_seconds` |
|---|---|
| `cant-help-falling-in-love` | -0.22 |
| `how-deep-is-your-love` | -0.22 |
| `el-rey-leon` | -0.28 |
| `tequila` | 0 |
| `reloj` | **+0.35** |

The lead is bounded on both sides, and the upper bound is the one that
surprises: the cursor is an opaque bar drawn over the staff, so a lead large
enough to park it on the notes being read hides them. Too little and the cue
arrives after the moment to attack; too much and it covers the music.

**A lead does not carry from one song to another by proportion of the beat.**
`reloj` runs at 88 bpm and settled at `+0.35`, which is 0.51 of a quarter.
`tequila` runs at 182 and settled at `0` — none at all. The first try on
`tequila` was `+0.15` precisely *because* it matched `reloj` proportionally, and
it read as a drag; the search then walked down through `+0.045`, `+0.04`,
`+0.035`, `+0.03`, `+0.025`, `+0.02`, `+0.015` and `+0.01` before landing on
zero, which is the clearest evidence the proportion carries nothing.

The reason is that the bar competes with the next note for the same space. At a
ballad tempo the following note is still far down the staff and a bar sitting
half a beat back costs nothing; at speed it is already arriving, and the bar is
parked where the eye needs to be. So the faster the song, the smaller the
*fraction* of a beat it tolerates — not the same fraction, and not the same
number of seconds either. Settle each song from zero rather than from another
song's value.

`reloj` is still the number to notice, and `tequila` is what sharpens why.
They are not the same finding. `tequila` is `0`: at 182 bpm the geometry of the
notehead is already the whole correction, and anything added reads as a drag.
`reloj` is `+0.35`, half a beat at its own tempo, far enough that the bar
reaches each note well after it sounds.

Zero is also worth naming as a legitimate settled value rather than an
unfinished one. The last steps on `tequila` were 5 ms apart, which at a
1920 px strip is under two pixels of bar travel -- below the width of the
cursor itself. A song can arrive at zero because the term it was correcting
for is not there, not because nobody looked.

So the diagnostic is not "across zero" but "far from the rest in beats". A lead
is the player's own constant, and a song that needs a *large* one is usually not
taste changing: it says that song's map is off by about that much and the lead
is absorbing it. `reloj` is locked with values hand-tuned against an older
renderer and carries no `align.offset` of its own, which is where to look. The
video is right either way -- the player judged it -- but the next person should
know the number is doing two jobs.

A row's cursor starts at the row's left edge and runs in to the first note, so
it is already moving when the note arrives — it does not materialise on top of
it. The run-in is measured back from that first note's glyph, not extrapolated
from the note spacing, because engraved spacing is not proportional to time.

On the final note the cursor sweeps across it for its written length, stops on
the closing barline, and the display stops advancing rows. A bar that keeps
moving reads as "the music continues"; a bar that stops reads as "hold this",
which is what the player still has to do while the recording plays out. The
empty slot beside it then carries a closing card with the piece's numbers.

## Countdowns

Any wait long enough to lose the pulse gets a bar countdown ending exactly on
the player's re-entry. The gate is in *recording* bars, not written ones: the
bars a chart omits are invisible on paper and are precisely the long ones.

The label and the number are measured and centred **as one block**, and nudged
off centre only if a long credit or a long instrument name reaches in. Pinning
each piece to its own offset from the centre leaves a one-digit count sitting
visibly left of a two-digit one.

## Silence is either added or inherited

`lead_seconds` and `tail_seconds` are **pads**, not targets. They say how much
silence this pipeline appends, never how much the finished video holds — a
published play-along usually arrives with silence of its own at one end or
both, and a backing track often ends on a long fade into nothing.

So before changing either one, measure what is already there:

    ffmpeg -i build/video.mkv -af silencedetect=noise=-45dB:d=0.4 -f null -

The threshold matters. At -60 dB the ring of the last note still counts as
sound and a real fifteen-second ending reads as eight; at -30 dB the room tone
of the backing track counts as silence and reports an ending that is not there.
-45 dB sits in the gap where a note has died but the noise floor has not risen.

The rule that falls out of this, and the reason it is worth writing down:

> **Only trim silence this pipeline added.** Silence that came with the source
> belongs to the performance — it is the ending, or the space the arranger left
> — and shortening it edits someone's music rather than this video's packaging.

`my-way` is the case that established it. Its source closes with 15.7s of its
own, so its `tail_seconds` is 0: there is no pad, and an instruction to take
five seconds off the end has nothing to act on. The answer is to leave it, not
to reach into the source for the difference.

`tequila` is the case that sharpened it. Its source ends on 22.5s of nothing --
no fade, no ring, the music simply stops at 133.6 of a 156.1s upload and the
channel leaves the rest standing. Read literally the rule protects that, which
is how a rule about respecting an ending turns into a rule about preserving
dead air. The distinction it was always making is **music against oversight**,
not added against inherited: a fade, a ritardando and the pause an arranger
wrote are the performance; a publisher's unedited tail is packaging that
happens to live inside the source file. A negative `tail_seconds` is for the
second, and the measurement above is what tells the two apart -- a real ending
decays through the threshold, an oversight sits flat under it from the last
note to the final frame.

### A lead is samples, never a timestamp

Setting `lead_seconds` on an engraved song costs one generation of opus, and
that is deliberate. The free way to delay audio is `-itsoffset`, which lets the
stream copy through bit for bit and moves only the first packet's timestamp:

    primer pts de audio: 10.000000     <- reloj, built this way
    primer pts de video:  0.000000

The file then carries no samples at all before ten seconds — just a hole.
ffmpeg and most players fill a hole with silence, but that is a convention they
choose, not something the file states, and a transcoder is free to pull the
audio forward to zero instead. These videos are uploaded to YouTube, which
transcodes everything it receives, and a decision that goes the other way puts
the whole song ten seconds ahead of a picture that starts on time — a failure
that only shows up after publishing.

So the render pays for `adelay` and a re-encode, and the head is silent by
construction. The levels are not touched; the codec, sample rate and channel
count are still asserted against the source afterwards. Verify a lead by
comparing where the first sound falls in `build/audio.*` against where it falls
in the finished video — the difference must equal `lead_seconds` exactly.
Checking `start_time` instead proves nothing: Matroska reports 0 either way.

### And so is a tail

The same argument applies at the other end, and for a long time the code only
honoured it at one. The engraved path sized the *picture* to
`lead + audio_len + tail` and left the audio ending where the recording did, so
four songs shipped with a stream that stopped short of their own last frame:

| song | `tail_seconds` | video minus audio |
|---|---|---|
| `cant-help-falling-in-love` | 8.0 | -7.96 s |
| `reloj` | 8.0 | -7.96 s |
| `how-deep-is-your-love` | 5.0 | -4.98 s |
| `el-rey-leon` | 10.0 | **+0.02 s** |

The gap is `tail_seconds` to the centisecond, and the one song that escaped is
the only engraved one carrying `loudness`: `mix.level` takes `tail` as an
argument and pads its own output. So the pad was living in the leveller rather
than in the chain, and every song that did not opt into levelling went without
it. `apad` now sits in the engraved chain beside `adelay`, where it belongs.

Why it counts as a defect and not a quirk: a hole at the end is readable two
ways exactly like a hole at the front. A player fills it with silence by
convention, and a transcoder may instead truncate the picture to match the
stream — which would cut the ending this pad exists to protect. The check is
the one in the table: compare the last audio packet's `pts_time` against the
last video packet's; `ffprobe -show_entries stream=duration` answers `N/A` on
Matroska and proves nothing.

## Two different volume knobs

`gain_db` and `loudness` both change how loud a song is, and reaching for the
wrong one does damage that is hard to hear as damage.

| | `gain_db` | `loudness` |
|---|---|---|
| answers | this song sits at the wrong level | this song fights the player |
| what it does | multiplies the whole track by one constant | re-levels by a rolling median, lifts the waits, applies the score's `sections`, shifts to `target`, limits to `peak` |
| what it preserves | everything: the arc, the accents, the dynamics | the level; not the shape |
| works on | any song, engraved or passed through | engraved only — `mix.level` needs a score and a sync map |
| cost | one opus generation at mux time | a full decode, analysis and re-encode |

**There is deliberately no tone control.** One was written and taken back out;
the section below is why, and it is the better answer to the case that asked
for it.

Reach for **`loudness`** when the recording fights the player: a whispered
intro that street noise swallows, a chorus that arrives as a jolt, a section
the player wants lifted. That is a mix problem, and it needs the score to solve.

Reach for **`gain_db`** when the song is fine on its own and only sits wrong
against its neighbours. This is the common case, and the temptation is to
"fix" it with `loudness` because that is the knob with a `target` in it.
Resist it: levelling a song that does not need levelling flattens the arc the
arranger wrote, and the result is a song at the right level that has stopped
going anywhere.

> A level difference between two songs is usually **intent**, not error. An
> energetic number is supposed to arrive loud; a ballad is supposed to open
> under the song before it. Measure before changing anything, and change only
> the junction that actually bothers someone playing the list.

`cant-help-falling-in-love` carries `"gain_db": -3.0` for exactly this reason:
it opens at −9.9 LUFS short-term, above the −11.1 that `el-rey-leon` climbs to
at its ending, so a ballad entered harder than the climax before it. Nothing
about the song itself was wrong.

## The measurements are written down

    ./infra/run.sh loudness            # the whole repertoire
    ./infra/run.sh loudness tequila    # same, with one song marked
    ./infra/run.sh loudness --force    # ignore the cache

Measuring every finished render is a full decode of every file, slow enough
that nobody does it in passing -- and then nobody knows the levels at all, and
a `gain_db` gets picked by ear against a neighbour nobody measured. So the
figures live in `loudness.json` at the repo root, one entry per song with its
integrated LUFS, true peak, LRA and duration.

**The cache key is the hash of the audio stream, not of the file and not the
commit.** Each is wrong in its own way:

| key | fails how |
|---|---|
| whole-file hash | a cursor moved 5 ms re-renders the picture and nothing else; the measurement would be thrown away on every pass of settling a song by ear |
| git commit | too eager *and* too lax: a README commit discards all thirteen figures, while the renders are gitignored, so two checkouts at one revision can hold different audio and the commit cannot tell |
| audio stream hash | moves for a new source, a new `trim_seconds` or a new `gain_db`; stands still for a new cursor, a new row plan, a new score |

The hash covers exactly what `ebur128` reads, which is the property a cache key
needs. `commit` is recorded beside each figure anyway, as provenance: it says
which revision of the recipe produced the number, so a level can be read
against the decision behind it. It is never consulted to decide whether to
measure again.

The report prints loudest first with the step to the next song, because the step
is the number a player in a playlist actually hears -- see **Two different
volume knobs** for which knob a bad step calls for.

Read `LRA` next to `LUFS` or the table misleads. `el-rey-leon` averages -14.9
with an LRA of 10.8, and its ending climbs far above that average, while a song
that never lets up has its average sitting against its own ceiling. The one that
measures quieter is the one that arrives harder, which is why a junction
complaint is never answered by the integrated figure alone.

A true peak above 0 dBTP is a defect rather than a preference, and the table is
where it shows up: `besame-mucho` sits at +1.6 and clips on any lossy transcode,
including the one YouTube performs on upload. No playback volume fixes it.

### The table can also say the opposite of what the ear says

`tequila` is the case worth knowing, because it looked like a `gain_db` problem
and was not one. It measured **-11.0 LUFS, the loudest of the thirteen**, and
the player reported it as the *quietest* song in the playlist. Both were true.

A spectrum of the render against five songs nobody complained about found the
cause in one column — share of energy from 250 Hz to 4 kHz, where the melody
lives and where the ear judges loudness:

| song | LUFS | low <250 Hz | mid | true peak |
|---|---|---|---|---|
| `tequila`, as uploaded | -11.0 | -0.4 | **-10.5** | +0.5 |
| `what-a-wonderful-world` | -14.0 | -7.2 | -0.9 | +0.6 |
| `besame-mucho` | -11.5 | -3.3 | -3.0 | +1.6 |
| `el-rey-leon` | -14.9 | -0.9 | -7.7 | -0.8 |

Three steps turn that into a quiet song. The track piles its energy under
200 Hz; the meter counts that energy, so it measures as the loudest thing in
the repertoire; YouTube normalises **downward only**, sees -11.0 against its
~-14 target and attenuates the whole song by 3 dB -- so the bass spends the
loudness budget and the midrange, already the thin part, pays the bill.

`gain_db` cannot answer this. On a service that only normalises downward, every
dB of gain added is a dB taken straight back, so the balance is the only thing
that could move. A `low_shelf_db` knob was written for exactly that, and the
numbers it produced were everything the analysis asked for: with a -6 dB shelf
under 200 Hz and a -1.0 dB trim the song measured -14.6, exactly the
repertoire's median, its true peak came off the rail at -0.8, the midrange share
rose from -10.5 to -6.7, and the LRA rose from 3.9 to 5.1 with no compressor in
the chain -- the constant bass had been a floor lifting every moment equally and
flattening the distance between the song's soft and loud.

**The player listened to it and it was worse.** What the shelf removed was the
song's vibrating low end, which is not a defect in the balance but the character
of the track; the uploaded version, measuring -11.0 and clipping, sounds better.
The knob was taken back out and `tequila` ships as it was.

So the finding is not "that song needs a shelf". It is the harder one:

> **The integrated figure can be right and still not describe what the listener
> values.** A meter counts energy; it cannot tell energy that is in the way from
> energy that *is* the piece. When the table and the ear disagree, the table has
> found something worth understanding -- it has not found a verdict.

The measurements above all still hold, and they are worth keeping for what they
explain rather than for what they prescribe: `tequila` really does spend its
loudness budget under 200 Hz, that really is why YouTube attenuates it 3 dB, and
that really is why it arrives quieter than songs measuring below it. The song is
allowed to be like that. What this section bought was an explanation of a
complaint, not a correction to a recording.

The true peak is the one part that remains a defect rather than a preference,
and it has a fix that touches no tone at all: `gain_db: -1.0` by itself. On a
service normalising to ~-14 the perceived level is unchanged -- both versions
are attenuated to the same place -- and only the clipping goes away. It is not
set; the song is the owner's.

## The mirror

Every song's `source` points at a release asset on this repo rather than at
YouTube:

    https://github.com/javier-lopez/sax/releases/download/mirror/<song>.<ext>

Those assets are the streams YouTube served, **byte for byte**, as yt-dlp
downloaded them — verified by md5 against the originals. Nothing is re-encoded,
so fetching from the mirror gives a render identical to fetching from the site.
Three things improve and nothing is given up:

- **A takedown stops mattering.** A `song.json` describes how to turn a URL into
  the finished video, which is what makes a song eleven lines instead of fifty
  megabytes — but the description began at a URL someone else controlled. If it
  stopped answering, the finished video survived and the ability to *change* it
  did not: the card, the silence and the gain are burned into the output.
- **No cookies.** The mirror is a plain file on a public repo. No signed-in
  session, no JS challenge, no bot check, no `cookies.txt` to re-export when it
  rotates. `--cookies` is still passed when the file is present, and is now only
  needed to fetch a *new* song from YouTube for the first time.
- **No format guessing.** `bestaudio` and `bestvideo+bestaudio` still apply to a
  site URL; a direct link has exactly one stream and that is the one stored.

The assets are a release rather than files in the tree because the repo is
131 KB and they are 85 MB: in git every clone would carry them forever, and a
replaced file would stay in history for good.

**Where each one came from is recorded in the release's own `README.txt`**, not
in `song.json` — once `source` points at the mirror, the repo has nowhere else
that remembers whose recording it is. Adding a song means fetching it from the
site first, then uploading what landed in `build/`:

    gh release upload mirror <song>/build/video.mkv --clobber

renaming it to the song's own name on the way, and pointing `source` at it.

## Cutting the front off

A backing track often opens with something that is not the music: a channel
sting, a spoken introduction, a logo card. `trim_seconds` drops it.

The cut happens **here and not before the mirror**, and that is the whole point
of the key existing. Trimming the file on the way to the release would be
simpler and is wrong twice over: the mirror stops being a faithful copy of what
the source served, and the number vanishes into a binary where nobody can see
it, question it or revise it. As a key it is a line of the recipe, settled by
ear and changed by editing one value — the same standing as `align.offset`.

On an engraved song the cut produces `build/trimmed.opus`, cached against the
source and the number, and every stage downstream sees that one file: the
analysis wav, the alignment and the mux all work in the trimmed timeline, so no
stage has to remember to subtract. On a passed-through song it is an `-ss` on
the input, which costs nothing because that path re-encodes both streams
anyway.

**The number is not the length of the thing you want gone — measure it.**
`tequila`'s sting looked like six seconds and runs to 6.669:

    ffmpeg -i build/audio.m4a -af silencedetect=noise=-50dB:d=0.1 -f null -

Cutting at a round 6.0 would have left two thirds of a second of it, which is
long enough to hear and short enough to blame on something else.

Trimming moves everything downstream, so do it **before** settling the
alignment: `align.t0` is measured in the trimmed timeline, and changing the trim
afterwards invalidates the offset that was settled by ear against it.
