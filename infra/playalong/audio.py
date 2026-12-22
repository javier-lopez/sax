"""Fetching and probing the accompaniment track.

Two representations of the same recording: the original compressed stream,
muxed into the video untouched, and a 22 kHz mono wav that the aligner reads.
Decoding once up front keeps librosa off the network.

A song may opt into a third: a levelled copy (see mix.py), which then takes
the original's place in the video.
"""

import glob
import json
import os
import subprocess
import urllib.parse

ANALYSIS_SR = 22050
# Containers a source may arrive in. Used only to recognise an extension in a
# URL, never to choose one.
MEDIA_EXT = ("webm", "mkv", "mp4", "m4a", "opus", "ogg", "mp3", "wav", "flac")


def _existing(build_dir):
    return sorted(glob.glob(os.path.join(build_dir, "audio.*")))


def _target(build_dir, stem, url):
    """build/<stem>.<ext>, taking the extension from the URL where it says one.

    yt-dlp names a download after the format it recognised, and a direct file
    URL has no format to recognise: a mirror of a source lands as
    `audio.unknown_video`, which every later stage then has to probe to find
    out what it is holding. The stable URL already carries the answer in its
    path -- the signed one it redirects to does not -- so read it there, and
    fall back to yt-dlp's guess for a site URL, where there is nothing to read.
    """
    ext = os.path.splitext(urllib.parse.urlparse(url or "").path)[1]
    ext = ext.lstrip(".").lower()
    return os.path.join(build_dir,
                        f"{stem}.{ext}" if ext in MEDIA_EXT else f"{stem}.%(ext)s")


# YouTube signs its media URLs with a JavaScript challenge. deno runs the
# challenge, but the solver script itself ships separately and yt-dlp will not
# fetch it unless asked -- without it the site answers with storyboard images
# and nothing else, which reads as "this video has no formats".
EJS = ["--js-runtimes", "deno", "--remote-components", "ejs:github"]


def _auth(cookies, log):
    if not cookies:
        return []
    log(f"using the signed-in session in {os.path.basename(cookies)}")
    return ["--cookies", cookies]


def fetch(url, build_dir, refetch=False, cookies=None, log=print):
    """Download the highest-quality audio stream into build/audio.<ext>.

    Idempotent: an already-downloaded track is reused, so re-rendering never
    re-hits YouTube and a song whose source URL is unknown still works from a
    file dropped in by hand. A real download clears the slot first, so two
    formats can never sit side by side for the muxer to choose between.
    """
    have = _existing(build_dir)
    if have and not refetch:
        return have[0]
    if not url:
        raise RuntimeError(
            f"song.json has no source URL and {build_dir} holds no audio.*; "
            "either set \"source\" or drop the recording in by hand")
    for stale in have:
        os.remove(stale)
    subprocess.run(
        ["yt-dlp", "--no-playlist", *EJS,
         *_auth(cookies, log),
         # bestaudio already means "highest quality audio-only stream"; the
         # explicit sort makes bitrate then sample rate the tie-breakers rather
         # than yt-dlp's container preferences
         "-f", "bestaudio/best", "-S", "abr,asr",
         "-o", _target(build_dir, "audio", url), url],
        check=True)
    have = _existing(build_dir)
    if not have:
        raise RuntimeError(f"yt-dlp produced no audio for {url}")
    return have[0]


def fetch_video(url, build_dir, refetch=False, cookies=None, log=print):
    """Download a finished video into build/video.<ext>.

    For a song the pipeline does not engrave: the picture is the input, not
    something to be produced. Muxed rather than separate streams, because the
    two are only ever re-encoded together here.
    """
    have = sorted(glob.glob(os.path.join(build_dir, "video.*")))
    if have and not refetch:
        return have[0]
    if not url:
        raise RuntimeError(
            f"song.json has no source URL and {build_dir} holds no video.*")
    for stale in have:
        os.remove(stale)
    subprocess.run(
        ["yt-dlp", "--no-playlist", *EJS,
         *_auth(cookies, log),
         "-f", "bestvideo+bestaudio/best", "--merge-output-format", "mkv",
         "-o", _target(build_dir, "video", url), url],
        check=True)
    have = sorted(glob.glob(os.path.join(build_dir, "video.*")))
    if not have:
        raise RuntimeError(f"yt-dlp produced no video for {url}")
    return have[0]


def trimmed(song, src, log=print):
    """`trim_seconds` removed from the front, as a derived file.

    The original is never touched: it is the mirror's copy, and the only thing
    that can still answer "what did the source actually sound like". The cut is
    a number in song.json, so it can be revised by ear the way the offset is,
    and the whole analysis chain downstream sees one trimmed recording rather
    than each stage having to remember to subtract.

    Cached against the source and the number, so re-rendering does not re-cut.
    """
    secs = song.trim_seconds
    if not secs:
        return src
    # .opus whatever the source container was: the cut is re-encoded, so the
    # name has to say what is actually inside rather than inherit a wrapper
    # that may not hold it
    dest = os.path.join(song.build, "trimmed.opus")
    stamp = {"src": os.path.getmtime(src), "seconds": secs, "v": 1}
    sidecar = dest + ".json"
    if os.path.exists(dest) and os.path.exists(sidecar):
        with open(sidecar) as f:
            if json.load(f) == stamp:
                return dest
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-ss", f"{secs:.3f}", "-i", src,
         "-c:a", "libopus", "-b:a", "192k", "-vn", dest],
        check=True)
    log(f"trimmed {secs:.2f}s off the front -> {os.path.basename(dest)} "
        f"({duration(dest):.1f}s)")
    with open(sidecar, "w") as f:
        json.dump(stamp, f)
    return dest


def local_or_fetch(song):
    """A recording supplied as an input wins over anything downloadable."""
    if song.audio_in:
        if not os.path.exists(song.audio_in):
            raise RuntimeError(f"song.json names audio {song.audio_in}, which is missing")
        return song.audio_in
    return fetch(song.source, song.build, cookies=song.cookies)


def to_wav(src, dest):
    """Decode src for the aligner, cached against which file it was: removing
    a trim swaps in the original, which is older than the wav of the cut."""
    stamp = {"src": os.path.basename(src), "mtime": os.path.getmtime(src),
             "sr": ANALYSIS_SR}
    sidecar = dest + ".json"
    if os.path.exists(dest) and os.path.exists(sidecar):
        with open(sidecar) as f:
            if json.load(f) == stamp:
                return dest
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", src,
         "-ac", "1", "-ar", str(ANALYSIS_SR), dest],
        check=True)
    with open(sidecar, "w") as f:
        json.dump(stamp, f)
    return dest


def duration(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "json", path],
        check=True, capture_output=True, text=True).stdout
    return float(json.loads(out)["format"]["duration"])

