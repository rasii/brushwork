"""Brushwork helper — runs on the PC.

  py -3.8 brushwork.py serve            start the helper (the viewer finds it at http://127.0.0.1:8777;
                                        an iPad on the same network opens http://<this PC>:8777)
  py -3.8 brushwork.py process <path>   analyze + prep a video, or every .mp4 in a folder

For each video it writes, in a "brushwork" folder next to the video:
  <name>.brushwork.json   the analysis the viewer reads (painting / palette / talking timeline)
  <name> (prepped).mp4    a 1080p copy with a keyframe every second, so skipping is instant

Needs ffmpeg/ffprobe on PATH and numpy.
"""
import base64, hashlib, json, math, ntpath, os, re, shutil, subprocess, sys, threading, time, traceback
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

import numpy as np

VERSION = 4                                           # 2: stretches carry 5-second pieces
                                                      # 3: colour, and the canvas is watched without the palette window
                                                      # 4: people on camera aren't painting; stretches cut short are judged
PORT = 8777
HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.dirname(HERE)                       # the viewer's files, served at /
DATA = os.environ.get("BW_DATA", HERE)               # config, saved places and thumbnails
CONFIG = os.path.join(DATA, "config.json")
POSITIONS = os.path.join(DATA, "positions.json")     # where you were in each video, shared by every device
IN_DOCKER = os.path.exists("/.dockerenv")
STEP = 0.5                                            # seconds per sample
W, H = 384, 216                                       # analysis frame size
PIECE = 10                                            # samples per piece of a stretch (5 s)
HALF = 6                                              # a clean canvas is the median of +-HALF samples
FINE = 2                                              # pieces are judged at FINE x the analysis size
SHIFT = int(os.environ.get("BW_SHIFT", 1))           # a pixel must differ from all within SHIFT px...
DIFF = int(os.environ.get("BW_DIFF", 12))            # ...by more than DIFF grey levels to count as paint
CDIFF = int(os.environ.get("BW_CDIFF", 8))           # ...or by more than CDIFF in colour (same lightness, new hue)
CEDGE = 10                                            # colour step that counts as an edge of the palette window
VIEWCHANGE = 0.6                                      # a stretch changing more of the canvas than this was a zoom or pan
PIECEMAX = 0.2                                        # ...and so was a 5-second piece changing more than this
LATER = 60                                            # ...and checked again this many samples later (30 s)
                                                      # (a highlight in an eye is a pixel or two at 384x216)
NOWIN = 0x08000000 if os.name == "nt" else 0          # no console window for child processes


# ----------------------------------------------------------------------------- files

def side_dir(video):
    return os.path.join(os.path.dirname(video), "brushwork")


def stem(video):
    return os.path.splitext(os.path.basename(video))[0]


def analysis_path(video):
    return os.path.join(side_dir(video), stem(video) + ".brushwork.json")


def redo_path(video):
    """Where a redone analysis is written while the old, finished one stays readable."""
    return os.path.join(side_dir(video), stem(video) + ".brushwork.redo.json")


def marks_path(video):
    """What the viewer was told by hand: [start, end, 1 painting | 0 not, when marked] for parts
    of the video. They override the analysis there, survive it being redone, and are the answer
    key for checking changes to the analysis."""
    return os.path.join(side_dir(video), stem(video) + ".brushwork.marks.json")


def read_marks(video):
    try:
        with open(marks_path(video), encoding="utf-8") as f:
            return json.load(f).get("marks", [])
    except Exception:
        return []


def clean_marks(raw):
    out = []
    for m in raw[:5000]:
        a, b = round(float(m[0]), 2), round(float(m[1]), 2)
        if b > a >= 0:
            out.append([a, b, 1 if m[2] else 0, int(m[3]) if len(m) > 3 else 0])
    return sorted(out)


def prepped_path(video):
    return os.path.join(side_dir(video), stem(video) + " (prepped).mp4")


def probe(video):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration:stream=codec_type,width,height,avg_frame_rate",
                          "-of", "json", video], capture_output=True, text=True,
                         creationflags=NOWIN).stdout
    j = json.loads(out)
    info = {"duration": float(j["format"]["duration"]), "width": 0, "height": 0, "fps": 25.0, "audio": False}
    for s in j["streams"]:
        if s["codec_type"] == "video" and not info["width"]:
            info["width"], info["height"] = s["width"], s["height"]
            n, d = s.get("avg_frame_rate", "25/1").split("/")
            info["fps"] = float(n) / float(d) if float(d) else 25.0
        if s["codec_type"] == "audio":
            info["audio"] = True
    return info


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)


# ----------------------------------------------------------------------------- layout

def grab_small(video, t):
    out = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.2f}", "-i", video, "-frames:v", "1",
                          "-vf", f"scale={W}:{H}:flags=area,format=gray", "-f", "rawvideo", "-"],
                         capture_output=True, creationflags=NOWIN).stdout
    if len(out) < W * H:
        return None
    return np.frombuffer(out[:W * H], np.uint8).reshape(H, W).astype(np.int16)


def runs_from(m):
    """Per row: length of the run of True starting at column 0 (breaks of up to 3 px allowed)."""
    b = ~m
    k = np.ones(4, int)
    # a break is 4 False in a row
    brk = np.zeros_like(m)
    if m.shape[1] >= 4:
        c = np.apply_along_axis(lambda r: np.convolve(r, k, "valid"), 1, b.astype(int)) == 4
        brk[:, :c.shape[1]] = c
    has = brk.any(axis=1)
    return np.where(has, brk.argmax(axis=1), m.shape[1])


def find_main(frames):
    med = np.median(np.stack(frames), axis=0)
    bright = med > 22
    cols = np.where(bright.mean(axis=0) > 0.6)[0]
    rows = np.where(bright.mean(axis=1) > 0.6)[0]
    if len(cols) and len(rows):
        return [int(cols.min()), int(rows.min()), int(cols.max()) + 1, int(rows.max()) + 1]
    return [0, 0, W, H]


def edges(f, axis):
    """Steps between neighbouring pixels: in lightness, and (for a colour frame [Y, U, V]) in
    colour too, so a light palette in front of a light yellow background still has an edge."""
    if f.ndim == 2:
        return np.abs(np.diff(f, axis=axis)) > 14
    c = np.maximum(np.abs(np.diff(f[1], axis=axis)), np.abs(np.diff(f[2], axis=axis)))
    return (np.abs(np.diff(f[0], axis=axis)) > 14) | (c > CEDGE)


def find_inset(f, main):
    """Find a picture-in-picture rectangle in one of the main view's corners in a single
    frame: a straight horizontal edge running in from the left or right side, meeting a
    straight vertical edge running to the top or bottom. Returns [x0,y0,x1,y1] or None."""
    mx0, my0, mx1, my1 = main
    w, h = mx1 - mx0, my1 - my0
    ey = edges(f, 0)                              # row y = edge between y and y+1
    ex = edges(f, 1)                              # col x = edge between x and x+1
    best = None
    for side in ("l", "r"):
        sub = ey[my0:my1 - 1, mx0 + 1:mx1 - 1]
        if side == "r":
            sub = sub[:, ::-1]
        run = runs_from(sub)
        for yy in np.where((run >= w * 0.15) & (run <= w * 0.75))[0]:
            y = my0 + yy
            n = run[yy]
            x = mx0 + 1 + n if side == "l" else mx1 - 1 - n
            for vert in ("t", "b"):
                if vert == "t" and y - my0 < h * 0.15 or vert == "b" and my1 - y < h * 0.15:
                    continue
                if vert == "t" and y > my0 + h * 0.75 or vert == "b" and y < my0 + h * 0.25:
                    continue
                ys = slice(my0 + 3, y - 2) if vert == "t" else slice(y + 3, my1 - 3)
                # the vertical edge is where the horizontal one ends -- or a little short of it,
                # when an edge in the painting carries straight on from the window's edge
                frac, k = 0.0, 0
                for kk in range(0, int(w * 0.08) + 1):
                    xc = x - kk if side == "l" else x + kk
                    band = ex[ys, max(xc - 3, 0):min(xc + 2, W - 1)]
                    if band.size and band.any(axis=1).mean() > frac + 0.05:
                        frac, k = band.any(axis=1).mean(), kk
                if frac < 0.7:
                    continue
                xv = x - k if side == "l" else x + k
                score = (n - k) * frac
                if side == "l":
                    rect = [mx0, my0 if vert == "t" else y + 1, xv + 1, y + 1 if vert == "t" else my1]
                else:
                    rect = [xv + 1, my0 if vert == "t" else y + 1, mx1, y + 1 if vert == "t" else my1]
                # a camera picture-in-picture is about 16:9 — rejects paint marks on the palette
                # being taken for its edge
                aspect = (rect[2] - rect[0]) / max(1, rect[3] - rect[1])
                if not 1.45 <= aspect <= 2.15:
                    continue
                if best is None or score > best[0]:
                    best = (score, rect)
    return best[1] if best else None


def same_rect(a, b, tol=4):
    return a is not None and b is not None and all(abs(p - q) <= tol for p, q in zip(a, b))


def detect_layout(video, duration, log=print):
    """Main view from frames across the video; the palette inset is tracked during analysis."""
    ts = [duration * (i + 0.5) / 16 for i in range(16)]
    with ThreadPoolExecutor(4) as ex:              # each is its own ffmpeg; four at a time
        frames = [f for f in ex.map(lambda t: grab_small(video, t), ts) if f is not None]
    main = find_main(frames)
    found = [find_inset(f, main) for f in frames]
    log(f"layout: main {main}; inset in sample frames: {found}")
    return main, found


# ----------------------------------------------------------------------------- analysis

class Job:
    """Progress of one video's analysis + prep, shared with the HTTP server."""
    def __init__(self, video):
        self.video = video
        self.analyze = {"state": "waiting", "progress": 0.0, "message": ""}
        self.prep = {"state": "waiting", "progress": 0.0, "message": ""}


def audio_levels(video, duration, job=None):
    """Loudness (dB) per STEP of the audio, from 8 kHz mono."""
    sr = 8000
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", video, "-vn", "-ac", "1", "-ar", str(sr),
                          "-af", "highpass=f=100,lowpass=f=3500", "-f", "s16le", "-"],
                         stdout=subprocess.PIPE, creationflags=NOWIN)
    n = int(sr * STEP)
    db = []
    while True:
        buf = p.stdout.read(n * 2)
        if not buf:
            break
        a = np.frombuffer(buf, np.int16).astype(np.float32) / 32768
        db.append(round(float(10 * np.log10(np.mean(a * a) + 1e-10)), 1))
        if job and len(db) % 2000 == 0:
            job.analyze["message"] = f"listening {100 * len(db) * STEP / duration:.0f}%"
    p.wait()
    return db


def shrink(big):
    """The fine frame [3, H*FINE, W*FINE] averaged down to [3, H, W] -- the same numbers as
    mean().round() (halves go to the even one), a good deal faster."""
    if FINE != 2:
        return big.reshape(3, H, FINE, W, FINE).mean(axis=(2, 4)).round().astype(np.int16)
    s = big[:, ::2, ::2].astype(np.uint16)
    s += big[:, 1::2, ::2]; s += big[:, ::2, 1::2]; s += big[:, 1::2, 1::2]
    q, r = s >> 2, s & 3
    return (q + (r == 3) + ((r == 2) & (q & 1))).astype(np.int16)


def make_masks(main, inset):
    """Canvas area (main view minus the inset) and palette area, plus the inset's inner
    border lines used to check it's still there."""
    mx0, my0, mx1, my1 = main
    canvas = np.zeros((H, W), bool)
    canvas[my0 + 2:my1 - 2, mx0 + 2:mx1 - 2] = True
    if inset is None:
        return canvas, None, None
    ix0, iy0, ix1, iy1 = inset
    canvas[max(iy0 - 4, 0):iy1 + 4, max(ix0 - 4, 0):ix1 + 4] = False
    pal = np.zeros((H, W), bool)
    pal[iy0 + 3:iy1 - 3, ix0 + 3:ix1 - 3] = True
    hy = iy1 - 1 if iy0 <= my0 + 2 else iy0 - 1          # horizontal border: bottom edge if inset is at the top
    vx = ix1 - 1 if ix0 <= mx0 + 2 else ix0 - 1          # vertical border: right edge if inset is on the left
    border = (hy, slice(ix0 + 4, ix1 - 4), vx, slice(iy0 + 4, iy1 - 4))
    return canvas, pal, border


def border_present(fr, border):
    hy, xs, vx, ys = border
    planes = [fr] if fr.ndim == 2 else list(fr)

    def step(p, q):
        m = None
        for k, P in enumerate(planes):
            d = np.abs(P[p] - P[q]) > (10 if k == 0 else CEDGE)
            m = d if m is None else m | d
        return m
    a = step((hy + 1, xs), (hy, xs)) if 0 <= hy < H - 1 else np.zeros(1, bool)
    b = step((ys, vx + 1), (ys, vx)) if 0 <= vx < W - 1 else np.zeros(1, bool)
    return (a.mean() + b.mean()) / 2 > 0.45


def people_view(big, main, skip=None):
    """True when the frame shows people on camera (Zoom's gallery or speaker view) and not the
    painting. Zoom fills what the tiles leave over with pure black: whole blocks of it around
    a few tiles, or a thin frame around one that nearly fills the picture. The camera on the
    painting has neither inside the main view. big is the fine frame [Y, U, V]; skip is the
    palette window, where a black sleeve can fill a good part of the picture."""
    x0, y0, x1, y1 = (v * FINE for v in main)
    y, u, v = (p[y0:y1, x0:x1] for p in big)
    black = (y <= 8) & (u >= 122) & (u <= 134) & (v >= 122) & (v <= 134)
    if skip is not None:
        black[max(skip[1] * FINE - y0, 0):max(skip[3] * FINE - y0, 0), max(skip[0] * FINE - x0, 0):max(skip[2] * FINE - x0, 0)] = False
    c = 8 * FINE
    h, w = black.shape[0] // c * c, black.shape[1] // c * c
    if h < 2 * c or w < 2 * c:
        return False
    if black[:h, :w].reshape(h // c, c, w // c, c).all(axis=(1, 3)).mean() > 0.08:
        return True

    def both_ends(lines):          # black lines at both ends: the frame around a single tile
        k = 3 * FINE // 2
        return bool(lines[:k].all() and lines[-k:].all())
    return both_ends(black.mean(axis=0) > 0.97) or both_ends(black.mean(axis=1) > 0.97)


def analyze(video, job=None, log=print):
    job = job or Job(video)
    os.makedirs(side_dir(video), exist_ok=True)
    final = analysis_path(video)
    try:
        had = json.load(open(final)).get("complete", False)
    except Exception:
        had = False
    # redoing a finished analysis (made by an older version): keep the old one until the new one is
    # done, so a video can still be watched with its skipping while it's redone
    out = redo_path(video) if had else final
    info = probe(video)
    dur = info["duration"]
    job.analyze.update(state="running", message="finding the layout")
    main, _ = detect_layout(video, dur, log)

    job.analyze["message"] = "listening"
    db = audio_levels(video, dur, job) if info["audio"] else []
    if db:
        d_ = np.array(db); floor = np.percentile(d_, 10); loud = d_[d_ > floor + 20]
        med = float(np.median(loud)) if len(loud) else -30.0
        speech_thr = float(round(max(-55.0, min(-25.0, med - 16)), 1))   # same rule as the viewer
    else:
        speech_thr = 0.0

    frac = lambda r: None if r is None else [round(v / (W if k % 2 == 0 else H), 4) for k, v in enumerate(r)]
    res = {
        "app": "brushwork", "version": VERSION, "video": {"name": os.path.basename(video), **info},
        "step": STEP, "layout": {"main": frac(main), "insets": [], "people": []},
        "analyzedUntil": 0.0, "complete": False,
        "audio": {"db": db, "speechThreshold": speech_thr},
        "samples": {"canvas": [], "palette": [], "layout": []},
        "stretches": [],
        "settings": {"canvasMotion": 0.004, "paletteMotion": 0.01, "gap": 3.0},
    }
    write_json(out, res)

    job.analyze["message"] = "watching"
    # colour frames as Y, U, V planes; Y is stretched to full range so it matches the grey
    # the thresholds were tuned on
    p = subprocess.Popen(["ffmpeg", "-v", "error", "-i", video, "-an",
                          "-vf", f"fps={1 / STEP},scale={W * FINE}:{H * FINE}:flags=area,format=yuv444p",
                          "-pix_fmt", "yuv444p", "-f", "rawvideo", "-"], stdout=subprocess.PIPE,
                         bufsize=W * H * FINE * FINE * 48, creationflags=NOWIN)
    YLUT = np.clip(np.round((np.arange(256) - 16) * 255 / 219), 0, 255).astype(np.uint8)
    C_ACT, GAP = 0.004, int(3.0 / STEP)
    S = res["samples"]
    # open_st: [start_index, last_active_index, before_frame, clean canvas before, [(index, clean canvas)]]
    prev, ring, fring, open_st = None, [], [], None
    inset, cand, cand_n, misses = None, None, 0, 0
    ghost = None                 # where the palette window was last seen, while it can't be found
    canvas, pal, border = make_masks(main, None)
    i, last_write = 0, time.time()
    was_people = False
    pending, quiet_n = [], 0     # stretches waiting for their check 30 s later; samples without a stretch
    history = []                 # (index, clean canvas) from quiet moments, the last couple of minutes

    def clean(frames):
        """The canvas with a moving hand mostly gone: the per-pixel median of a few frames
        (each frame is [Y, U, V])."""
        return np.median(np.stack(frames), axis=0).astype(np.int16)

    def differs(X, Y, cmask, R=SHIFT, T=DIFF, TC=CDIFF):
        """Where colour canvas X differs from Y -- by more than T in lightness, or more than TC
        in colour -- even allowing Y to shift up to R pixels (the camera shakes when the panel
        is touched, and the board's grain is full of edges) and allowing for an overall change
        of brightness or colour cast."""
        X = X - np.array([int(np.median((X[k] - Y[k])[cmask])) for k in range(3)], np.int16)[:, None, None]
        light = np.ones(X.shape[1:], bool)
        colour = np.ones(X.shape[1:], bool)
        for dy in range(-R, R + 1):
            for dx in range(-R, R + 1):
                d = np.abs(X - np.roll(Y, (dy, dx), axis=(1, 2)))
                light &= d[0] > T
                colour &= np.maximum(d[1], d[2]) > TC
        return light | colour

    def close(st, after, after_clean=None, cut=None):
        """cut: the clean canvas just before the view changed, when that's what ended the stretch."""
        s_i, last_i, before, before_clean, bounds, earlier = st
        change = -1.0
        if after is not None and before is not None:
            change = float((np.abs(after - before)[canvas] > 18).mean())
        rec = [round((s_i - 1) * STEP, 2), round(last_i * STEP, 2), round(change, 5)]
        res["stretches"].append(rec)
        if after_clean is not None and before_clean is not None and change > VIEWCHANGE:
            rec.append([[rec[0], rec[1], 0.0]])    # the camera zoomed or panned: no paint to judge
            settle_all()
            history.clear()
        elif after_clean is not None and before_clean is not None:
            judge(rec, before_clean, bounds, after_clean, last_i, earlier)
            remember(after_clean, i)
        elif after_clean is None:
            # the camera or the layout moved: a later look would compare different views. What was
            # painted up to the move can still be judged, against the canvas just before it
            if cut is not None and before_clean is not None:
                judge(rec, before_clean, bounds, cut, last_i, earlier)
            settle_all()
            history.clear()

    def judge(rec, A0, bounds, F, last_i, E):
        """Split a stretch into 5-second pieces and find the paint each one added.

        Everything is measured against the clean canvas just before the stretch (A0). A pixel
        counts as paint when it differs from A0 just after the stretch (F), still differs 30 s
        later (L, see settle), and also differs from a canvas at least 30 s *before* the
        stretch (E) -- so a hand that passes over the painting while pointing, that rests
        there just after the stretch, or that was resting there just before it, doesn't count.
        Each such pixel belongs to the piece in which it first changed."""
        cmask = np.repeat(np.repeat(canvas, FINE, axis=0), FINE, axis=1)
        pts = [(rec[0], A0)] + [(b * STEP, c) for b, c in bounds if b * STEP < rec[1] - 1.0] + [(rec[1], F)]
        parts, seen = [], np.zeros(A0.shape[1:], bool)
        for (t0, A), (t1, B) in zip(pts, pts[1:]):
            now = differs(B, A0, cmask)
            parts.append((t0, t1, now & ~seen))
            seen |= now
        pending.append((rec, cmask, parts, last_i, A0, F, E))

    def settle(item, L):
        rec, cmask, parts, _, A0, F, E = item
        if L is None:
            L = F
        lasting = differs(F, A0, cmask) & differs(L, A0, cmask)
        if E is not None:
            lasting &= differs(L, E, cmask)
        def score(m):
            v = float((m & lasting)[cmask].mean())
            return 0.0 if v > PIECEMAX else round(v, 7)    # that much in 5 s: the camera moved
        rec.append([[round(t0, 2), round(t1, 2), score(m)] for t0, t1, m in parts])

    def remember(C, at_i):
        """A clean canvas from a quiet moment: the second look for stretches 30 s or more
        before, and the earlier canvas for stretches starting 30 s or more after."""
        history.append((at_i, C))
        while len(history) > 2 and history[1][0] < at_i - 4 * LATER:
            history.pop(0)
        for item in [x for x in pending if x[3] + LATER <= at_i]:
            settle(item, C); pending.remove(item)

    def earlier_canvas(at_i):
        old = [c for k, c in history if k <= at_i - LATER]
        return old[-1] if old else (history[0][1] if history else None)

    def settle_all(L=None):
        for item in pending:
            settle(item, L)
        pending.clear()

    while True:
        buf = p.stdout.read(W * H * FINE * FINE * 3)
        if len(buf) < W * H * FINE * FINE * 3:
            break
        big = np.frombuffer(buf, np.uint8).reshape(3, H * FINE, W * FINE).copy()
        big[0] = YLUT[big[0]]
        fr3 = shrink(big)
        fr = fr3[0]                                   # lightness, for movement
        fring.append(big); fring = fring[-(2 * HALF + 1):]

        # track the palette inset: look every 2 s; switch after 5 matching sightings in a row,
        # drop it after a minute without seeing it
        people = people_view(big, main, inset or ghost)
        if people != was_people:
            if people:
                res["layout"]["people"].append([round(i * STEP, 1), None])
            else:
                res["layout"]["people"][-1][1] = round(i * STEP, 1)
            was_people = people
            if open_st:               # cut away to the people: judge what was painted before
                close(open_st, None, cut=clean(fring[-6:-1]) if len(fring) >= 4 else None); open_st = None
            else:                     # canvases from before and after the change can't be compared
                settle_all(); history.clear()
        if i % 4 == 0 and not people:     # (tiles of people have corners that look like the window's)
            r = find_inset(fr3, main)
            if r is not None and same_rect(r, inset):
                misses = 0
            elif r is not None:
                if same_rect(r, cand):
                    cand_n += 1
                else:
                    cand, cand_n = r, 1
                if cand_n >= 5:
                    if open_st:
                        close(open_st, None); open_st = None
                    inset, cand, cand_n, misses = cand, None, 0, 0
                    ghost = None
                    canvas, pal, border = make_masks(main, inset)
                    res["layout"]["insets"].append([round(i * STEP, 1), frac(inset)])
                    log(f"  palette inset at {i * STEP / 60:.1f} min: {inset}")
            else:
                misses += 1
                if inset is not None and misses >= 30:
                    # not seen for a minute -- it may be hidden, or just hard to make out. Keep
                    # watching the canvas, still leaving out where the window was, so paint going
                    # onto the palette isn't taken for paint going onto the painting
                    ghost, inset = inset, None
                    pal = border = None
                    res["layout"]["insets"].append([round(i * STEP, 1), None])

        ok = inset is not None and not people and border_present(fr3, border)     # the palette window is showing
        if prev is None:
            cf = pf = 0.0
        else:
            d = np.abs(fr - prev)
            cf = float((d[canvas] > 20).mean())
            pf = float((d[pal] > 20).mean()) if inset is not None else 0.0
        S["canvas"].append(int(round(cf * 10000)))
        S["palette"].append(int(round(pf * 10000)))
        S["layout"].append(int(ok))

        # with the palette window known, a hand over its border means he's at the palette;
        # without it (hidden, or a close-up) the canvas is still watched
        # a lot of the picture moving at once is the camera being moved, or his hand close to the
        # lens: the stretch runs on either way, and its pieces tell the two apart
        active = not people and (ok if inset is not None else True) and cf > C_ACT
        if active:
            if open_st is None:
                open_st = [i, i, ring[-2] if len(ring) >= 2 else None,
                           clean(fring[-5:-1]) if len(fring) >= 2 else None, [], earlier_canvas(i)]
            else:
                open_st[1] = i
        elif open_st and i - open_st[1] > GAP:
            # the GAP + 1 quiet frames since the last movement give the clean canvas after
            close(open_st, fr, clean(fring[-(GAP + 1):])); open_st = None
        # a clean canvas every PIECE samples through the stretch (+-HALF samples around each point)
        if open_st and i - HALF > open_st[0] and (i - HALF - open_st[0]) % PIECE == 0:
            open_st[4].append((i - HALF, clean(fring)))
        # long quiet spells give second looks too
        quiet_n = 0 if open_st or people else quiet_n + 1
        if quiet_n >= 2 * HALF + 1 and i % PIECE == 0 and not people:
            remember(clean(fring), i)

        ring.append(fr); ring = ring[-4:]
        prev = fr
        i += 1
        if i % 200 == 0:
            job.analyze["progress"] = min(0.999, i * STEP / dur)
            if time.time() - last_write > 20:
                # an open stretch isn't judged yet; the viewer plays unanalysed time normally
                res["analyzedUntil"] = round(min([((open_st[0] - 1) if open_st else i) * STEP] +
                                                 [x[0][0] for x in pending]), 1)
                write_json(out, res)
                last_write = time.time()
    p.wait()
    settle_all(clean(fring[-(GAP + 1):]) if fring else None)
    if open_st:
        close(open_st, None)
    if was_people:
        res["layout"]["people"][-1][1] = round(i * STEP, 1)
    res["analyzedUntil"] = round(i * STEP, 1)
    res["complete"] = True
    write_json(out, res)
    if out != final:
        os.replace(out, final)
    job.analyze.update(state="done", progress=1.0, message="")
    log(f"analysis written: {final}")
    return res


def prep(video, job=None, log=print):
    job = job or Job(video)
    os.makedirs(side_dir(video), exist_ok=True)
    out = prepped_path(video)
    tmp = out[:-4] + ".partial.mp4"
    dur = probe(video)["duration"]
    job.prep.update(state="running", message="")
    vf = "scale=-2:'min(1080,ih)'"
    # ~1.1 Mbit/s: a mostly still canvas needs little, and the copy should be small enough for an iPad
    for enc in (["-c:v", "h264_nvenc", "-preset", "p6", "-rc", "vbr", "-b:v", "1100k", "-maxrate", "1800k", "-bufsize", "3600k"],
                ["-c:v", "libx264", "-preset", "veryfast", "-b:v", "1100k", "-maxrate", "1800k", "-bufsize", "3600k"]):
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", video, "-vf", vf, *enc,
               "-g", "25", "-keyint_min", "25", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart",
               "-progress", "pipe:1", "-nostats", tmp]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                             errors="replace", creationflags=NOWIN)
        said = []                                  # ffmpeg's own messages, for the log if it fails
        for line in p.stdout:
            if line.startswith("out_time_us="):
                try:
                    job.prep["progress"] = min(0.999, int(line.split("=")[1]) / 1e6 / dur)
                except ValueError:
                    pass
            elif "=" not in line[:24]:             # not one of the progress report's key=value lines
                said = (said + [line.strip()])[-6:]
        p.wait()
        if p.returncode == 0:
            os.replace(tmp, out)
            job.prep.update(state="done", progress=1.0)
            log(f"prepped copy written: {out}")
            return out
        log(f"encoder {enc[1]} failed: {' | '.join(said)[-300:]}")
    job.prep.update(state="error", message="ffmpeg failed")
    return None


def busy_elsewhere(path, secs=90):
    """A file another helper/batch run is still writing (changed in the last minute or so)."""
    return os.path.exists(path) and time.time() - os.path.getmtime(path) < secs


_META = {}


def analysis_meta(video):
    """What the video's analysis file says about itself -- read again only when the file changes
    (the list of videos asks about every one of them, every few seconds while processing)."""
    a = analysis_path(video)
    try:
        st = os.stat(a)
    except OSError:
        _META.pop(a, None)
        return None
    key = (st.st_mtime_ns, st.st_size)
    hit = _META.get(a)
    if hit and hit[0] == key:
        return hit[1]
    try:
        with open(a) as fh:
            j = json.load(fh)
        m = {"complete": bool(j.get("complete")), "version": j.get("version", 1),
             "dur": j.get("video", {}).get("duration"), "until": j.get("analyzedUntil", 0)}
    except Exception:
        m = {"complete": False, "version": 0, "dur": None, "until": 0}
    _META[a] = (key, m)
    return m


def analysis_complete(video):
    """Finished, and made by this version of the analysis (an older one is redone by process)."""
    m = analysis_meta(video)
    return bool(m and m["complete"] and m["version"] >= VERSION)


IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif")
VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv")


def walk(folder):
    """A folder and everything under it, in order, leaving out the "brushwork" output folders."""
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted((d for d in dirs if d.lower() != "brushwork"), key=str.lower)
        yield root, sorted(files, key=str.lower)


def painting_of(video):
    """The folder of the painting a video belongs to: the one directly inside the video folder,
    however deep in it the video is."""
    for top in load_config()["folders"]:
        top = os.path.normpath(top)
        if os.path.normcase(video).startswith(os.path.normcase(top) + os.sep):
            parts = video[len(top) + 1:].split(os.sep)
            return os.path.join(top, parts[0]) if len(parts) > 1 else top
    return os.path.dirname(video)


def is_top(folder):
    return any(os.path.normcase(os.path.normpath(t)) == os.path.normcase(folder) for t in load_config()["folders"])


def image_names(folder):
    """The images in a painting's folder and its subfolders ("more photos"), as paths from it
    with "/": the folder's own first."""
    out = []
    for root, files in walk(folder):
        rel = os.path.relpath(root, folder).replace(os.sep, "/")
        out += [f if rel == "." else rel + "/" + f for f in files if f.lower().endswith(IMG_EXT)]
        if is_top(folder):       # videos right in the video folder: its subfolders are other paintings
            break
    return out


def images_for(folder, video=None):
    """A painting's images. With a video, the ones to have beside it: only those right in the
    painting's folder (what's put in a subfolder is kept out of the way while watching), the
    ones named after the video first ("Session 1 ...jpg"). Without one, all of them."""
    s = stem(video).lower() if video else None
    def mine(n):
        f = n.rsplit("/", 1)[-1].lower()
        return s is not None and (f.startswith(s + " ") or os.path.splitext(f)[0] == s)
    names = [n for n in image_names(folder) if not video or "/" not in n]
    return [{"name": n, "session": mine(n)} for n in sorted(names, key=lambda n: not mine(n))]


def cover_for(folder, names=None):
    """The picture that stands for a folder's painting in the list: the finished painting if
    one is named so, else the reference photo, else the first image; from the folder itself
    when it has any, else from its subfolders."""
    names = [n for n in (image_names(folder) if names is None else names) if not n.lower().endswith(".gif")]
    def rank(n):
        f = n.rsplit("/", 1)[-1].lower()
        if re.search(r"final|fnl|finish", f) and "frame" not in f:
            return 0
        return 1 if "ref" in f else 2
    names.sort(key=lambda n: ("/" in n, rank(n), n.lower()))
    return os.path.join(folder, *names[0].split("/")) if names else None


THUMBS = os.path.join(DATA, "thumbs")


def thumb(src, side=720, quality=85):
    """A smaller JPEG of an image (long side at most `side`), made once and kept in helper/thumbs."""
    st = os.stat(src)
    key = hashlib.sha1(f"{os.path.normcase(src)}|{st.st_mtime}|{st.st_size}|{side}".encode()).hexdigest()[:20]
    dst = os.path.join(THUMBS, key + ".jpg")
    if not os.path.exists(dst):
        import cv2
        img = cv2.imdecode(np.fromfile(src, dtype=np.uint8), cv2.IMREAD_COLOR)   # applies EXIF rotation
        if img is None:
            return None
        k = side / max(img.shape[:2])
        if k < 1:
            img = cv2.resize(img, (round(img.shape[1] * k), round(img.shape[0] * k)), interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            return None
        os.makedirs(THUMBS, exist_ok=True)
        tmp = f"{dst}.{threading.get_ident()}.tmp"
        buf.tofile(tmp)
        os.replace(tmp, dst)
    return dst


IPAD_IMG_MAX = 4096   # long side of the copies in the brushwork folder; the originals can be 24 MP


def copy_images(video, log=print):
    """Put the course's images in the brushwork folder too, so that one folder has everything
    the iPad needs. Big photos are scaled down to IPAD_IMG_MAX on the long side."""
    import cv2
    sd = side_dir(video)
    os.makedirs(sd, exist_ok=True)
    n, seen, folder = 0, set(), painting_of(video)
    for im in images_for(folder, video):
        name = im["name"].rsplit("/", 1)[-1]          # all side by side, to pick together on the iPad
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        src, dst = os.path.join(folder, *im["name"].split("/")), os.path.join(sd, name)
        if os.path.exists(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            continue
        img = cv2.imdecode(np.fromfile(src, dtype=np.uint8), cv2.IMREAD_COLOR)   # applies EXIF rotation
        ext = os.path.splitext(src)[1].lower()
        if img is None or ext == ".gif" or max(img.shape[:2]) <= IPAD_IMG_MAX:
            shutil.copy2(src, dst)
        else:
            k = IPAD_IMG_MAX / max(img.shape[:2])
            img = cv2.resize(img, (round(img.shape[1] * k), round(img.shape[0] * k)), interpolation=cv2.INTER_AREA)
            params = [cv2.IMWRITE_JPEG_QUALITY, 90] if ext in (".jpg", ".jpeg") else []
            ok, buf = cv2.imencode(ext if ext != ".jpeg" else ".jpg", img, params)
            if not ok:
                shutil.copy2(src, dst)
            else:
                buf.tofile(dst)
        n += 1
    if n:
        log(f"copied {n} image(s) to {sd}")


def process(video, job=None, log=print):
    """Analysis and prep run side by side."""
    job = job or Job(video)
    try:
        copy_images(video, log)
    except Exception as e:
        log(f"couldn't copy the images: {e}")
    threads = []
    partial_prep = prepped_path(video)[:-4] + ".partial.mp4"
    if not analysis_complete(video) and (busy_elsewhere(analysis_path(video)) or busy_elsewhere(redo_path(video))):
        job.analyze.update(state="elsewhere", message="being analysed by another run")
    elif not analysis_complete(video):
        threads.append(threading.Thread(target=_safe, args=(analyze, video, job, log, "analyze")))
    else:
        job.analyze.update(state="done", progress=1.0)
    if not os.path.exists(prepped_path(video)) and busy_elsewhere(partial_prep):
        job.prep.update(state="elsewhere", message="being prepped by another run")
    elif not os.path.exists(prepped_path(video)):
        threads.append(threading.Thread(target=_safe, args=(prep, video, job, log, "prep")))
    else:
        job.prep.update(state="done", progress=1.0)
    for t in threads: t.start()
    for t in threads: t.join()
    return job


def _safe(fn, video, job, log, key):
    try:
        fn(video, job, log)
    except Exception as e:
        traceback.print_exc()
        getattr(job, key).update(state="error", message=str(e))


# ----------------------------------------------------------------------------- server

_CFG = [0.0, None]


def load_config():
    """The settings, read again at most every couple of seconds (they are asked for constantly)."""
    if _CFG[1] is None or time.time() - _CFG[0] > 2:
        _CFG[:] = [time.time(), read_config()]
    return _CFG[1]


def read_config():
    # network: other devices at home can stream; auto: work through videos that need analysing or
    # prepping in the background
    # origins: the web pages, other than the helper's own, that may use it (the hosted viewer)
    cfg = {"folders": [], "port": PORT, "network": True, "auto": False, "hostPaths": {},
           "origins": ["https://*.github.io"]}
    if os.path.exists(CONFIG):
        cfg.update(json.load(open(CONFIG)))
    # the Docker container is set up through its environment (see compose.yaml)
    env = os.environ
    if env.get("BW_FOLDERS"):
        cfg["folders"] = [f for f in env["BW_FOLDERS"].split("|") if f]
    if env.get("BW_HOSTPATHS"):       # "/videos=E:/Painting demos|..." -- where they are on the PC
        cfg["hostPaths"] = dict(x.split("=", 1) for x in env["BW_HOSTPATHS"].split("|") if "=" in x)
    if env.get("BW_ORIGINS"):
        cfg["origins"] = [x for x in env["BW_ORIGINS"].split("|") if x]
    if env.get("BW_AUTO"):
        cfg["auto"] = env["BW_AUTO"].lower() not in ("0", "false", "no", "off")
    return cfg


def host_path(path):
    """The video's path as Windows sees it, when the helper runs in a container with the folder
    mapped in -- so a video keeps the same id (and its saved place) either way."""
    for inside, outside in load_config().get("hostPaths", {}).items():
        inside = inside.rstrip("/")
        if path == inside or path.startswith(inside + "/"):
            return outside.rstrip("/\\") + path[len(inside):]
    return path


def inside_path(path):
    """The other way round: a path as Windows sees it (dragged onto Process a folder.bat) to where
    it is in the container."""
    norm = path.replace("\\", "/").rstrip("/")
    for inside, outside in load_config().get("hostPaths", {}).items():
        o = outside.replace("\\", "/").rstrip("/")
        if norm.lower() == o.lower() or norm.lower().startswith(o.lower() + "/"):
            return inside.rstrip("/") + norm[len(o):]
    return path


class Positions:
    """Where you were in each video, keyed like the viewer's saved sessions (name|duration),
    so the PC and the iPad pick up from each other. The newest save wins."""
    def __init__(self):
        self.lock = threading.Lock()
        try:
            self.data = json.load(open(POSITIONS))
        except Exception:
            self.data = {}

    def get(self, key):
        with self.lock:
            return self.data.get(key)

    def put(self, key, pos, at, vid=None, dur=None):
        with self.lock:
            old = self.data.get(key)
            if old and old.get("at", 0) >= at:
                return old
            e = {"pos": round(pos, 2), "at": at}
            vid = vid or (old or {}).get("id")          # the library video it belongs to, for the list
            if vid:
                e["id"] = vid
            dur = dur or (old or {}).get("dur")
            if dur:
                e["dur"] = round(dur, 2)
            self.data[key] = e
            tmp = POSITIONS + ".tmp"
            with open(tmp, "w") as fh:
                json.dump(self.data, fh)
            os.replace(tmp, POSITIONS)
            return self.data[key]

    def adopt(self, videos):
        """A video's id comes from where it is, so moving its folder leaves its saved place
        pointing at nothing. Give such places to the video with the same name and length."""
        ids = {v["id"] for v in videos}
        with self.lock:
            lost = [(k, e) for k, e in self.data.items() if e.get("id") and e["id"] not in ids]
            if not lost:
                return
            taken, changed = {e.get("id") for e in self.data.values()}, False
            for key, e in lost:
                name = key.rsplit("|", 1)[0]
                same = [v for v in videos if v["id"] not in taken and stem(v["name"]).lower() == name]
                fits = [v for v in same if v["dur"] and e.get("dur") and abs(v["dur"] - e["dur"]) < 5] or \
                       [v for v in same if not v["dur"] or not e.get("dur")]
                if len(fits) == 1:
                    e["id"] = fits[0]["id"]; taken.add(e["id"]); changed = True
            if changed:
                write_json(POSITIONS, self.data)

    def by_id(self):
        """The newest saved place for each library video."""
        out = {}
        with self.lock:
            for e in self.data.values():
                i = e.get("id")
                if i and e["at"] > out.get(i, {}).get("at", 0):
                    out[i] = e
        return out


POS = Positions()


def vid_id(path):
    hp = host_path(path)
    if hp != path or os.name == "nt":       # a Windows path: the same id the helper makes on Windows
        key = ntpath.normcase(ntpath.normpath(hp))
    else:
        key = os.path.normcase(os.path.abspath(path))
    return hashlib.sha1(key.encode()).hexdigest()[:16]


class Library:
    def __init__(self):
        self.paths = {}
        self.folders = {}            # the paintings' folders, by id
        self.jobs = {}
        self.lock = threading.Lock()
        self.queue = []
        self.failed = set()          # left alone by the background queue until the next start
        threading.Thread(target=self._worker, daemon=True).start()
        threading.Thread(target=self._auto, daemon=True).start()

    def scan(self):
        """Every folder directly inside the video folders is a painting, with its videos and its
        images (either may be missing; a folder with neither isn't listed)."""
        cfg = load_config()
        items, paintings = [], []
        for top in cfg["folders"]:
            top = os.path.normpath(top)
            try:
                with os.scandir(top) as it:
                    subs = sorted((e.path for e in it if e.is_dir() and e.name.lower() != "brushwork"), key=str.lower)
            except OSError:
                continue
            for folder in [top] + subs:
                vids, names = [], []
                for root, files in walk(folder):
                    rel = os.path.relpath(root, folder).replace(os.sep, "/")
                    for f in files:
                        if f.lower().endswith(VIDEO_EXT):
                            vids.append(os.path.join(root, f))
                        elif f.lower().endswith(IMG_EXT):
                            names.append(f if rel == "." else rel + "/" + f)
                    if folder == top:
                        break
                if not vids and (not names or folder == top):
                    continue
                fi = vid_id(folder)
                self.folders[fi] = folder
                cover = cover_for(folder, names) is not None       # whether /thumb has a picture for it
                paintings.append({"id": fi, "folder": folder, "name": os.path.basename(folder),
                                  "images": len(names), "videos": len(vids), "cover": cover})
                for p in vids:
                    i = vid_id(p)
                    self.paths[i] = p
                    items.append(dict(self.status(i), folder=folder, cover=cover))
        POS.adopt(items)
        last = POS.by_id()
        for v in items:
            v["last"] = last.get(v["id"])     # where you were and when, from any device
        return {"folders": cfg["folders"], "paintings": paintings, "videos": items}

    def place(self, i):
        """(painting's folder, video) for the id of a video, or (folder, None) for a painting's."""
        if i not in self.paths and i not in self.folders:
            self.scan()
        if i in self.folders:
            return (self.folders[i], None) if os.path.isdir(self.folders[i]) else (None, None)
        p = self.path(i)
        return (painting_of(p), p) if p else (None, None)

    def status(self, i):
        p = self.paths[i]
        a, pr = analysis_path(p), prepped_path(p)
        m = analysis_meta(p)
        # done; outdated: finished by an older version of the analysis (it still works, and
        # processing redoes it); partial; none
        state = "none" if m is None else "partial" if not m["complete"] else \
                "done" if m["version"] >= VERSION else "outdated"
        dur = m["dur"] if m else None
        job = self.jobs.get(i)
        if job and job.analyze["state"] == "elsewhere":
            try:
                w = redo_path(p) if os.path.exists(redo_path(p)) else a     # the file being written
                a_ = json.load(open(w))
                job.analyze["progress"] = a_["analyzedUntil"] / a_["video"]["duration"]
                if analysis_complete(p):
                    job.analyze.update(state="done", progress=1.0)
                elif not busy_elsewhere(w):
                    job.analyze.update(state="error", message="the other run stopped")
                else:
                    job.analyze["state_shown"] = "running"
            except Exception:
                pass
        if job and job.prep["state"] == "elsewhere":
            if os.path.exists(pr):
                job.prep.update(state="done", progress=1.0)
            elif not busy_elsewhere(pr[:-4] + ".partial.mp4"):
                job.prep.update(state="error", message="the other run stopped")
        return {"id": i, "name": os.path.basename(p), "folder": os.path.dirname(p), "path": p,
                "size": os.path.getsize(p), "analysis": state, "aver": m["version"] if m else None,
                "prepped": os.path.exists(pr), "dur": dur,
                "job": None if not job else {"analyze": job.analyze, "prep": job.prep,
                                             "queued": i in self.queue}}

    def path(self, i):
        """The video with this id, or None (looking again once, and forgetting one that's gone)."""
        if i not in self.paths:
            self.scan()
        p = self.paths.get(i)
        if p and not os.path.exists(p):
            self.paths.pop(i, None)
            return None
        return p

    def start(self, i, auto=False):
        with self.lock:
            if i in self.queue or (i in self.jobs and any(s["state"] in ("running", "elsewhere") for s in (self.jobs[i].analyze, self.jobs[i].prep))):
                if not auto and i in self.queue[1:]:      # asked for: move it to the front
                    self.queue.remove(i); self.queue.insert(1, i)
                return
            self.jobs[i] = Job(self.paths[i])
            if auto:
                self.queue.append(i)
            else:                 # a video you opened goes ahead of the background work
                self.failed.discard(i)
                self.queue.insert(1 if self.queue else 0, i)

    def _auto(self):
        """With "auto" on, look for videos that need analysing (or redoing, after an analysis
        update) or prepping every ten minutes, and queue them one after another."""
        time.sleep(20)
        while True:
            try:
                if load_config().get("auto"):
                    self.scan()
                    for i, p in list(self.paths.items()):
                        if i in self.failed or i in self.queue:
                            continue
                        try:
                            settled = time.time() - os.path.getmtime(p) > 300    # not still being copied
                        except OSError:
                            continue
                        if settled and (not analysis_complete(p) or not os.path.exists(prepped_path(p))):
                            print(f"queued: {p}", flush=True)
                            self.start(i, auto=True)
            except Exception:
                traceback.print_exc()
            time.sleep(600)

    def _worker(self):
        while True:
            if self.queue:
                i = self.queue[0]
                try:
                    job = process(self.paths[i], self.jobs[i])
                    if any(s["state"] == "error" for s in (job.analyze, job.prep)):
                        self.failed.add(i)
                except Exception:
                    traceback.print_exc()
                    self.failed.add(i)
                finally:
                    with self.lock:
                        self.queue.pop(0)
            else:
                time.sleep(0.5)


LIB = Library()
MIME = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".json": "application/json",
        ".png": "image/png", ".webmanifest": "application/manifest+json", ".mp4": "video/mp4",
        ".svg": "image/svg+xml", ".md": "text/plain", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif"}


DEBUG_LOG = os.environ.get("BW_DEBUG")     # a file to log video requests to, for chasing playback stalls


def debug(msg):
    if DEBUG_LOG:
        with open(DEBUG_LOG, "a") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')}.{int(time.time() * 1000) % 1000:03d} [{threading.get_ident() % 10000:4d}] {msg}\n")


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # the browser dropping a connection it kept open for later (skipping around, changing
        # videos, closing the tab) is normal: don't print a traceback for it
        if isinstance(sys.exc_info()[1], (ConnectionAbortedError, ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def origin_ok(self):
        """Pages may ask the helper for things only if it served them itself, or they are the
        hosted viewer (config "origins") -- not any web page that happens to be open in the browser."""
        o = self.headers.get("Origin")
        if not o:
            return True                 # the page's own requests, and plain <img>/<video> loads
        if urlparse(o).netloc == self.headers.get("Host"):
            return True
        return any(re.fullmatch(re.escape(x).replace("\\*", "[A-Za-z0-9-]+"), o) for x in load_config()["origins"])

    def cors(self):
        o = self.headers.get("Origin")
        if not o or not self.origin_ok():
            return
        self.send_header("Access-Control-Allow-Origin", o)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Range, Content-Type")
        self.send_header("Access-Control-Expose-Headers", "Content-Range, Content-Length, Accept-Ranges")

    def do_OPTIONS(self):
        self.send_response(204 if self.origin_ok() else 403); self.cors(); self.send_header("Content-Length", "0"); self.end_headers()

    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body))); self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self.origin_ok():
            return self.send_json({"error": "not allowed from this page"}, 403)
        if u.path == "/api/process":
            i = q.get("id", [""])[0]
            if not LIB.path(i):
                return self.send_json({"error": "unknown video"}, 404)
            LIB.start(i)
            return self.send_json(LIB.status(i))
        if u.path == "/api/marks":
            p = LIB.path(q.get("id", [""])[0])
            if not p:
                return self.send_json({"error": "unknown video"}, 404)
            try:
                n = int(self.headers.get("Content-Length") or 0)
                marks = clean_marks(json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")["marks"])
            except Exception:
                return self.send_json({"error": "bad marks"}, 400)
            os.makedirs(side_dir(p), exist_ok=True)
            write_json(marks_path(p), {"app": "brushwork", "video": os.path.basename(p), "marks": marks})
            return self.send_json({"marks": marks})
        if u.path == "/api/position":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                b = json.loads(self.rfile.read(min(n, 4096)) or b"{}")
                key, pos, at = str(b["key"])[:300], float(b["pos"]), float(b["at"])
                vid = b.get("id") if b.get("id") in LIB.paths else None
                dur = float(b["dur"]) if b.get("dur") else None
            except Exception:
                return self.send_json({"error": "bad position"}, 400)
            return self.send_json(POS.put(key, pos, at, vid, dur))
        self.send_json({"error": "not found"}, 404)

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        try:
            if not self.origin_ok() and (u.path.startswith("/api/") or u.path in ("/video", "/image", "/thumb")):
                return self.send_json({"error": "not allowed from this page"}, 403)
            if u.path == "/api/hello":
                return self.send_json({"app": "brushwork-helper", "version": VERSION})
            if u.path == "/api/library":
                return self.send_json(LIB.scan())
            if u.path == "/api/position":
                return self.send_json(POS.get(q.get("key", [""])[0]) or {})
            if u.path in ("/api/images", "/image", "/thumb"):          # of a video's painting, or a painting
                folder, p = LIB.place(q.get("id", [""])[0])
                if not folder:
                    return self.send_json({"error": "unknown video"}, 404)
                if u.path == "/api/images":
                    return self.send_json(images_for(folder, p))
                if u.path == "/thumb":      # the picture for the painting, small
                    c = cover_for(folder)
                    t = thumb(c) if c else None
                    if not t:
                        return self.send_json({"error": "no picture"}, 404)
                    return self.send_file(t, "image/jpeg")
                n = q.get("n", [""])[0]
                if n not in image_names(folder):
                    return self.send_json({"error": "no such image"}, 404)
                f = os.path.join(folder, *n.split("/"))
                if q.get("s") and not n.lower().endswith(".gif"):     # at most IPAD_IMG_MAX px, for a tablet
                    f = thumb(f, IPAD_IMG_MAX, 90) or f
                return self.send_file(f, MIME.get(os.path.splitext(f)[1].lower(), "application/octet-stream"))
            if u.path in ("/api/status", "/api/analysis", "/api/marks", "/video"):
                i = q.get("id", [""])[0]
                p = LIB.path(i)
                if not p:
                    return self.send_json({"error": "unknown video"}, 404)
                if u.path == "/api/status":
                    return self.send_json(LIB.status(i))
                if u.path == "/api/marks":
                    return self.send_json({"marks": read_marks(p)})
                if u.path == "/api/analysis":
                    a = analysis_path(p)
                    if not os.path.exists(a):
                        return self.send_json({"error": "not analyzed"}, 404)
                    return self.send_file(a, "application/json", nocache=True)
                which = q.get("v", ["best"])[0]
                f = prepped_path(p) if which in ("prepped", "best") and os.path.exists(prepped_path(p)) else p
                return self.send_file(f, "video/mp4")
            # the viewer app itself
            rel = unquote(u.path).lstrip("/") or "index.html"
            f = os.path.normpath(os.path.join(APP_DIR, rel))
            parts = os.path.relpath(f, APP_DIR).split(os.sep)
            if parts[0] in ("..", "helper") or any(x.startswith(".") for x in parts) or not os.path.isfile(f):
                return self.send_json({"error": "not found"}, 404)
            return self.send_file(f, MIME.get(os.path.splitext(f)[1].lower(), "application/octet-stream"), nocache=True)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            pass

    def send_file(self, f, ctype, nocache=False):
        size = os.path.getsize(f)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m and m.group(1):
                start = int(m.group(1))
                if m.group(2):
                    end = min(int(m.group(2)), size - 1)
            elif m and m.group(2):
                start = max(0, size - int(m.group(2)))
            if not m or not (m.group(1) or m.group(2)) or start > end:
                self.send_response(416); self.cors()
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0"); self.end_headers()
                return
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.cors()
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if nocache:
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        video = ctype == "video/mp4"
        t0, sent = time.time(), 0
        if video:
            debug(f"GET {rng or 'all'} -> {start}-{end} ({(end - start + 1) >> 20} MB) from {self.client_address[1]}")
        try:
            with open(f, "rb") as fh:
                fh.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk); sent += len(chunk)
            if video:
                debug(f"done {start}: {sent >> 10} KB in {time.time() - t0:.2f} s")
        except Exception as e:
            if video:
                debug(f"closed {start}: {sent >> 10} KB in {time.time() - t0:.2f} s ({type(e).__name__})")
            raise


def lan_address():
    """This PC's address on the home network (no traffic is sent)."""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.0.1", 9)); ip = s.getsockname()[0]; s.close()
        return ip
    except OSError:
        return None


def serve(open_browser=False):
    cfg = load_config()
    if not cfg["folders"]:
        print(f"No video folders set. Add them to {CONFIG}, e.g. {{\"folders\": [\"D:/Videos/Painting demos\"]}}")
    port = cfg.get("port", PORT)
    url = f"http://127.0.0.1:{port}/"
    host = "0.0.0.0" if cfg.get("network", True) else "127.0.0.1"
    try:
        srv = Server((host, port), Handler)
    except OSError:
        # most likely the helper is already running in another window
        print(f"Port {port} is already in use - the helper is probably already running. Opening {url}")
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        time.sleep(4)
        return
    if IN_DOCKER:      # the port Docker publishes it on, which may differ from the one inside
        url = f"http://127.0.0.1:{os.environ.get('BW_PUBLIC_PORT', port)}/"
        print(f"Brushwork helper running in Docker - open {url}")
    else:
        print(f"Brushwork helper running - open {url}  (close this window to stop it)")
    print("Video folders:", ", ".join(cfg["folders"]) or "(none)")
    if cfg.get("auto"):
        print("Videos that need analysing or prepping are worked through in the background.")
    if IN_DOCKER:
        print(f"On an iPad on the same network, open http://<this PC's address>:{url.split(':')[-1]} in Safari")
    elif host != "127.0.0.1":
        ip = lan_address()
        print(f"On an iPad on the same network, open http://{ip or '<this PC>'}:{port}/ in Safari"
              "  (set \"network\": false in config.json to turn this off)")
    if open_browser:   # only once the server is listening, so the first page load works
        import webbrowser
        threading.Timer(0.3, webbrowser.open, args=(url,)).start()
    srv.serve_forever()


def main():
    args = sys.argv[1:]
    if not args or args[0] == "serve":
        return serve(open_browser="--open" in args)
    if args[0] in ("process", "analyze", "prep") and len(args) > 1:
        target = inside_path(args[1])
        if not os.path.exists(target):
            print(f"Can't find {args[1]}" + (" inside the video folder the container was given" if IN_DOCKER else ""))
            return
        vids = [target] if os.path.isfile(target) else [
            os.path.join(r, f) for r, fs in walk(target) for f in fs if f.lower().endswith(VIDEO_EXT)]
        def one(v):
            t0 = time.time()
            try:
                {"analyze": analyze, "prep": prep}.get(args[0], process)(v)
            except Exception:
                traceback.print_exc()
            print(f"== {v}\n   took {(time.time() - t0) / 60:.1f} min", flush=True)
        # a folder is worked through two videos at a time (BW_PARALLEL): one analysis keeps a
        # core or two busy, and the PC has more
        n = max(1, int(os.environ.get("BW_PARALLEL", 2)))
        print(f"{len(vids)} video(s)" + (f", {n} at a time" if n > 1 and len(vids) > 1 else ""), flush=True)
        with ThreadPoolExecutor(n) as ex:
            list(ex.map(one, vids))
        return
    print(__doc__)


if __name__ == "__main__":
    main()
