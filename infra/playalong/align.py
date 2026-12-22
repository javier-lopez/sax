"""Fit the written score onto the recording: a structure-aware grid search.

The problem the DTW and beat-tracking experiments could not solve: a lead
sheet is not a transcription of the record. It omits accompaniment bars at the
head and compresses multi-bar breaks into a single written bar, so no monotone
warping of one onto the other exists. What does exist is a *steady* grid plus
a small integer description of what the paper left out.

So we grid-search that description directly -- (head bars, stretched bars,
quarter duration, start offset, transposition) -- and score each candidate by
how well the score's harmony template correlates with the audio chroma at the
quarters it predicts. Only quarters carrying melody are scored; rests are
evidence-free and would just dilute the correlation.
"""

import hashlib
import itertools
import json
import os

import librosa
import numpy as np

HOP = 512


def _sweep(spec):
    """A three-element list is a [start, stop, step] sweep; anything else is a
    literal list of candidates. Only continuous parameters use sweeps."""
    if len(spec) == 3 and isinstance(spec, list):
        return np.arange(spec[0], spec[1], spec[2])
    return np.asarray(spec, dtype=float)


def q_map(head_bars, stretches, beats_per_measure, q_total):
    """Score quarters -> recording quarters, as a piecewise-linear map.

    Breakpoints: the head insertion shifts everything by head_bars measures;
    each stretch expands one written measure over (1 + extra) real measures,
    which is what a chart means by a single bar labelled "guitar x4".
    """
    xs, ys = [0.0], [beats_per_measure * head_bars]
    off = beats_per_measure * head_bars
    for q_start, q_len, extra in sorted(stretches):
        xs.append(q_start)
        ys.append(q_start + off)
        off += beats_per_measure * extra
        xs.append(q_start + q_len)
        ys.append(q_start + q_len + off)
    tail = q_total + beats_per_measure
    xs.append(tail)
    ys.append(tail + off)
    return np.asarray(xs), np.asarray(ys)


def _stretch_combos(score, spec):
    """Cartesian product over each declared stretch's candidate bar counts."""
    if not spec:
        return [()]
    per = []
    for s in spec:
        idx = int(s["measure"]) - 1
        q_start = score.measure_q(idx)
        q_len = score.measure_q(idx + 1) - q_start
        per.append([(q_start, q_len, int(e)) for e in s["extra_bars"]])
    return list(itertools.product(*per))


def _anchor_q(score, m):
    """Score position of an anchor, in quarters. A fraction means part-way.

    `16.8` is four fifths of the way through bar 16 -- for this score, the
    start of its fifth beat. Measure resolution is enough for a performance
    that merely breathes, but not for a fermata: the hold sits at the END of
    its bar, and an anchor that can only be placed at the barline smears that
    time evenly across every beat, so the cursor crawls through the notes the
    player is actually reading and the error peaks right where the hold
    begins. A fraction puts the knot where the event is.
    """
    whole = int(m)
    frac = float(m) - whole
    q = score.measure_q(whole - 1)
    if frac:
        q += frac * (score.measure_q(whole) - q)
    return q


def search(score, wav_path, cfg, log=print):
    """Return the winning structure dict."""
    T = score.harmony_template()
    active = np.where(T.sum(axis=0) > 0)[0]
    Ta = librosa.util.normalize(T[:, active], norm=2, axis=0, fill=True)

    y, sr = librosa.load(wav_path, sr=None)
    audio_dur = len(y) / sr
    Y = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=HOP)
    Yn = librosa.util.normalize(Y, norm=2, axis=0, fill=True)
    n_frames = Yn.shape[1]
    fps = sr / HOP
    log(f"audio {audio_dur:.1f}s, {n_frames} chroma frames; "
        f"score {len(active)} active quarters of {int(round(score.q_total))}")

    ds = _sweep(cfg["quarter_dur"])
    t0s = _sweep(cfg["t0"])
    bpm_m = score.beats_per_measure
    q_entry = score.pitched[0][0]

    # The ear's window has to steer the search, not sift what it returns. Each
    # (head, stretch, transpose, quarter) keeps a single t0 -- the argmax below
    # -- so a window applied to the finished list can only accept or reject t0s
    # that already won their tempo, which are exactly the ones the ear is
    # overruling. Worse, the surviving rows differ by TEMPO, so constraining
    # where the melody enters would quietly re-tempo the song instead of moving
    # it: on `dancing-queen` that turned a declared and corroborated 102 bpm
    # into 96.84. Masking t0 before the argmax lets the window do what it says.
    window = cfg.get("entry_window")

    results = []
    for head in cfg["head_bars"]:
        for stretches in _stretch_combos(score, cfg["stretch"]):
            xs, ys = q_map(head, stretches, bpm_m, score.q_total)
            # sample each active quarter at its midpoint: most harmonically stable
            oq = np.interp(active + 0.5, xs, ys)
            q_last = float(np.interp(score.q_total, xs, ys))
            q_entry_q = float(np.interp(q_entry, xs, ys))
            for k in cfg["transpose"]:
                Tk = np.roll(Ta, int(k), axis=0)
                for d in ds:
                    times = t0s[:, None] + oq[None, :] * d
                    fr = np.clip((times * fps).astype(int), 0, n_frames - 1)
                    cos = np.einsum("ca,cta->ta", Tk, Yn[:, fr])
                    sc = np.mean(cos, axis=1)
                    fits = (t0s > -1.0) & (t0s + q_last * d <= audio_dur)
                    if window:
                        entries = t0s + q_entry_q * d
                        fits &= (entries >= window[0]) & (entries <= window[1])
                    sc = np.where(fits, sc, -np.inf)
                    j = int(np.argmax(sc))
                    if np.isfinite(sc[j]):
                        results.append((float(sc[j]), int(head), stretches,
                                        int(k), float(d), float(t0s[j])))
    if not results:
        raise RuntimeError(
            "no candidate grid fits inside the audio; "
            "widen quarter_dur/t0 or check the score length"
            + (f" -- or the entry_window {cfg['entry_window']} may be "
               "unreachable at any swept tempo" if cfg.get("entry_window") else ""))

    results.sort(key=lambda r: -r[0])
    log("\n corr    head  stretch  transp  quarter    bpm     t0     entry")
    for sc, head, st, k, d, t0 in results[:8]:
        xs, ys = q_map(head, st, bpm_m, score.q_total)
        entry = t0 + float(np.interp(q_entry, xs, ys)) * d
        log(f" {sc:.4f}   {head:>3}   {[e for *_, e in st]!s:>7}  {k:+3d}   "
            f"{d:.3f}s  {60/d:6.2f}  {t0:6.2f}s  {entry:6.2f}s")

    if window:
        log(f"\nevery candidate above is anchored inside the "
            f"{window[0]}-{window[1]}s entry window")

    sc, head, stretches, k, d, t0 = results[0]
    margin = sc - results[1][0] if len(results) > 1 else float("nan")
    log(f"\nwinner: head={head} bars, stretch={[e for *_, e in stretches]}, "
        f"transpose={k:+d}, {60/d:.2f} bpm, t0={t0:.2f}s, corr={sc:.4f} "
        f"(margin {margin:+.4f})")
    return {"head_bars": head, "stretch": [list(s) for s in stretches],
            "transpose": k, "quarter_dur": d, "t0": t0, "corr": sc}


def _locked(score, cfg):
    """A hand-tuned structure wins over anything the search would pick.

    Correlation maximises harmonic agreement, not playability; once the player
    has settled the numbers by ear, re-deriving them is a regression risk.
    """
    lock = dict(cfg["lock"])
    spec = cfg["stretch"]
    extras = lock.pop("extra_bars", None)
    if extras is not None:
        st = []
        for s, e in zip(spec, extras):
            idx = int(s["measure"]) - 1
            q_start = score.measure_q(idx)
            st.append([q_start, score.measure_q(idx + 1) - q_start, int(e)])
        lock["stretch"] = st
    lock.setdefault("stretch", [])
    lock.setdefault("head_bars", 0)
    lock.setdefault("transpose", 0)
    lock.setdefault("corr", None)
    return lock


def build_sync_map(score, structure):
    """Freeze the structure into the only artefact the renderer reads:
    quarter -> seconds knots, plus measure downbeats."""
    xs, ys = q_map(structure["head_bars"],
                   [tuple(s) for s in structure["stretch"]],
                   score.beats_per_measure, score.q_total)
    d, t0 = structure["quarter_dur"], structure["t0"]
    # Harmony correlation fixes tempo and key but not absolute phase: a backing
    # track holds one chord for whole bars, so nothing in the signal says where
    # inside the chord the beat is. This is the ear's knob. Positive = later.
    #
    # `anchors` generalises it. A real performance breathes -- the player
    # stretches a phrase, leans on a cadence -- while the score is square, so no
    # single straight line can track it. Each anchor pins one measure's offset by
    # ear and the rest interpolate, which turns one global constant into a curve
    # that follows the performance. A sequenced backing track needs none; a live
    # take needs several.
    off = structure.get("offset", 0.0)
    anchors = structure.get("anchors") or []
    if anchors:
        aq = [_anchor_q(score, m) for m, _ in anchors]
        av = [float(v) for _, v in anchors]
        order = np.argsort(aq)
        aq = np.asarray(aq)[order]
        av = np.asarray(av)[order]
        off_at = lambda q: float(np.interp(q, aq, av))
    else:
        off_at = lambda q: off

    def q_to_t(q):
        return float(t0 + np.interp(q, xs, ys) * d + off_at(q))

    nq = int(round(score.q_total))
    knots = [[float(q), q_to_t(q)] for q in range(nq + 1)]
    measures = [{"n": num, "q": mq, "t": round(q_to_t(mq), 3)}
                for num, mq in score.measures]
    data = {"q_total": score.q_total,
            "beats_per_measure": score.beats_per_measure,
            "structure": structure, "knots": knots, "measures": measures}
    return data


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _inputs(song, recording):
    """Everything a sync map depends on, stamped into the map itself.

    Files go in by content and not by date: a map is a settled thing, and a
    fresh checkout or a second download of the same bytes must not reopen it.
    """
    stamp = {"align": {k: v for k, v in song.align.items()
                       if not k.startswith("_")},
             "score": _sha256(song.score_file), "source": song.source,
             "recording": _sha256(recording),
             "trim_seconds": song.trim_seconds, "v": 1}
    return json.loads(json.dumps(stamp))


def _write(song, data, stamp):
    with open(song.sync_map, "w") as f:
        json.dump({**data, "inputs": stamp}, f, indent=1)


def disagreement(song, score, data):
    """What in this map contradicts song.json or the score, or None.

    For a map that carries no stamp, or one whose stamp no longer matches: the
    structure it records is enough to rebuild it and compare.
    """
    cfg, have = song.align, data["structure"]
    for key in ("offset", "anchors"):
        want = cfg.get(key) or (0.0 if key == "offset" else [])
        if (have.get(key) or type(want)()) != want:
            return f"{key} is {have.get(key)} in the map, {want} in song.json"
    if cfg.get("lock"):
        for key, want in _locked(score, cfg).items():
            if key != "corr" and have.get(key) != want:
                return f"{key} is {have.get(key)} in the map, {want} in the lock"
    else:
        for key in ("quarter_dur", "t0"):
            if np.min(np.abs(_sweep(cfg[key]) - have[key])) > 1e-6:
                return f"{key} {have[key]} is not among song.json's {cfg[key]}"
        for key in ("head_bars", "transpose"):
            if have[key] not in cfg[key]:
                return f"{key} {have[key]} is not among song.json's {cfg[key]}"
        combos = [[list(s) for s in c] for c in _stretch_combos(score, cfg["stretch"])]
        if have["stretch"] not in combos:
            return f"stretch {have['stretch']} is not among song.json's"
    fresh = build_sync_map(score, have)["knots"]
    if len(fresh) != len(data["knots"]):
        return "the score has a different length"
    worst = max(abs(a[1] - b[1]) for a, b in zip(fresh, data["knots"]))
    if worst > 1e-3:
        return f"its knots sit up to {worst:.3f}s from its own structure"
    return None


def current(song, score, recording, log=print):
    """The song's sync map, re-aligned first if its inputs have changed.

    A locked map is the exception: it was settled by hand, so one that no
    longer matches stops the run instead of being replaced.
    """
    if not os.path.exists(song.sync_map):
        return run(song, score, recording, log=log)
    with open(song.sync_map) as f:
        data = json.load(f)
    stamp, had = _inputs(song, recording), data.pop("inputs", None)
    if had == stamp:
        return data
    locked = bool(song.align.get("lock"))
    if had is None or locked:
        why = disagreement(song, score, data)
        if why is None:
            _write(song, data, stamp)
            return data
        if locked:
            raise RuntimeError(
                f"{song.sync_map} does not match song.json ({why}) and "
                "align.lock is set; run the align stage to rebuild it from the lock")
    else:
        why = ", ".join(k for k in stamp if had.get(k) != stamp[k]) + " changed"
    log(f"sync map is out of date ({why}); re-aligning")
    return run(song, score, recording, log=log)


def run(song, score, recording, log=print):
    cfg = song.align
    if cfg.get("lock"):
        structure = _locked(score, cfg)
        log(f"structure locked by song.json: {structure}")
    else:
        structure = search(score, song.wav, cfg, log=log)
    structure["offset"] = cfg.get("offset", 0.0)
    structure["anchors"] = cfg.get("anchors") or []
    if structure["anchors"]:
        log("ear anchors: " + ", ".join(f"m{m:g}{v:+.3f}s"
                                        for m, v in structure["anchors"]))
    elif structure["offset"]:
        log(f"applying ear offset {structure['offset']:+.3f}s to the whole map")
    data = build_sync_map(score, structure)
    _write(song, data, _inputs(song, recording))
    entry = float(np.interp(score.pitched[0][0],
                            [k[0] for k in data["knots"]],
                            [k[1] for k in data["knots"]]))
    log(f"melody entry at {entry:.2f}s; "
        f"m1 at {data['measures'][0]['t']:.2f}s, "
        f"last measure at {data['measures'][-1]['t']:.2f}s")
    return data
