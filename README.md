# Brushwork

A small web app for watching painting-demo videos (long Zoom recordings of a painter at
work) with the palette mixing and quiet stretches skipped — or fast-forwarded — and any
skipped part one tap away on the timeline.

It works out, for every half second of a video, whether the painter is **painting**
(brush at the canvas *and the painting visibly changes*), **at the palette**, or neither,
and when he's **talking**. Then you choose what to watch:

| Mode | Plays |
| --- | --- |
| Everything | the whole video |
| Painting | only the painting stretches |
| Painting + talking | painting, plus everything he says |
| Fast-forward the rest | painting and talking at normal speed, everything else at 2–16× without sound |

Tap anywhere on the timeline — including a dimmed (skipped) part — to watch it; the app
goes back to skipping when that part ends. The eye button (or **W**) replays the part
skipped just before what you're watching. **Time split** shows how the session's time
divides between painting, palette and talking. Settings set how strict "painting" and
"talking" are and the fast-forward speed.

**The controls:** the video fills the window. The controls float over its bottom edge (and
the video's name and the back button over the top left) and fade out after a few seconds;
they stay hidden when you pause. Move the mouse to the bottom or top edge, or tap or click
there, to bring them back (a key does too). The pill in the control bar picks what to watch
and shows how long each mode runs; next to the time is how much is left from where you are.
**Video effects** and **Time split** sit at the top right, opposite the video's name. The
**⋯** button holds Settings, the keyboard shortcuts and the key to the timeline's tones. **Keep the controls showing** there (or **C**) puts them above
and below the video instead.

**Timeline:** a thin line across the bottom: painting is the light tone, the palette and
the rest darker, and parts skipped in this mode dimmed. It opens up when you point at it or
touch it, and the **zoomed strip** appears above it, showing about six minutes around the
playhead. Drag the strip like a tape (left goes forward, right goes back) to scrub; tap it
to jump to that spot. It closes again a moment after you let go; **Keep the zoomed timeline
showing** in the **⋯** menu leaves it up.

**Marking:** when the app has a part wrong, the flag button (or **P** / **N**) marks what you're
watching as painting or not painting: the last 10 seconds and the next 5, as far as that part
of the timeline runs; pressing again further on extends it. **U** undoes the last mark. Marks
take effect at once, show as a green or red line along the top of the timeline, and are counted
in Time split. **Review the uncertain parts** (**R**) plays up to 20 five-second parts the
analysis was least sure of, one at a time, and asks painting or not (**S** skips one, **Esc**
stops), then puts you back where you were. With the helper, marks are saved beside the analysis
as `<video>.brushwork.marks.json`: they survive the analysis being redone, are shared by every
device, and are the answer key for checking changes to the analysis. Without it they stay on
the device.

**Jumping:** double-tap (or double-click) the right side of the video to jump forward 10 s,
the left side to jump back; each further quick tap adds another 10 s. The arrow keys do the
same. In the skipping modes a jump counts only time you'd watch, so jumping back from the start
of a stretch lands near the end of the one before.

**Speed:** the − and + buttons either side of the speed step it down and up; tapping the
speed itself opens the full list. Playback speed runs from 0.25× to 3×, for
everything that plays (the voice keeps its pitch; fast-forwarded gaps keep their own
speed). **Touch and hold the video** to play at your hold speed (0.25× to 8×, 2× by
default) until you let go. That works while paused too, and on the PC holding **H** does
the same. **<** and **>** step the speed down and up.

**Images:** the picture button (or **I**) opens a floating window with the reference photo,
the finished painting and progress shots. Drag its title bar to move it, any corner to
resize it; scroll or pinch to zoom, drag to look around, double-tap to zoom in or back
out. It remembers where it was and how it was zoomed for each video, and stays put by its
nearest corner when the video goes full screen or back. The arrows switch
images; the expand button (or **O**) shows one full screen and pauses the video until you
close it. The camera button (or **G**) saves the current video frame as an image, and the
**+** adds images from the device. On the PC every image right in the painting's folder is
listed, that session's own ("Session 1 …") first (ones you move into a subfolder are left out); processing a video also copies them, scaled to at
most 4096 px, into its `brushwork` folder for the iPad.

**Video effects:** saturation, contrast, brightness, warmth and tint, to bring the
recording's colours closer to the real painting; one setting for every video, kept on each
device. **Match** sets all five for you: open the finished painting (or a progress photo) in
the picture window, tap Match, and drag a box around the painting in the video. The app
compares the colours of the two and sets the sliders. Zoom the picture window in to match
just part of the image, and fine-tune by eye afterwards.

Made for an iPad saved to the home screen, like Comp-Art; works in any modern browser.
Videos never leave the device.

## Two parts

**The viewer** (`index.html` and friends) is a static web page — host it on GitHub Pages
and add it to the iPad's home screen. It plays a video you pick from Files together with
its analysis file.

**The helper** (`helper/brushwork.py`) runs on the PC. It analyses videos and makes a
"prepped" copy of each (1080p, a keyframe every second, so skipping is instant instead of
stalling for a second or two). For each video it writes, in a `brushwork` folder next to it:

- `<name>.brushwork.json` — the analysis (a few hundred KB)
- `<name> (prepped).mp4` — the prepped copy (1080p at about 1.1 Mbps, so anywhere from a third of
  the original's size, for a heavily encoded original, to nearly the same size, for one that was already compressed hard)

Analysing a 3-hour session takes about 15 minutes; prepping about 20 (they run together).

## On the PC

1. Make one folder for all your paintings, with a folder in it for each painting (its videos and
   images), and put its path in `helper/config.json` (copy `config.example.json`).
2. Double-click **Brushwork Helper.bat**. It opens the viewer at http://127.0.0.1:8777/ and
   lists your videos, one card per folder (painting) with its sessions underneath. A folder
   with only images so far gets a card too, which opens them full screen, subfolders included. The card's
   picture is the folder's finished painting if an image there is named so ("final",
   "finished", "FNL"), else its reference photo, else its first image; names are shown tidied
   (without the folder's name repeated, "(1080p)" and the like). Opening one that hasn't been analysed and prepped asks first, then
   starts both (or **Just watch** plays it as it is); the video plays straight away, and the skipping modes switch on as the analysis
   catches up (it works front to back, the first hour is ready in about 5 minutes). When
   the prepped copy is ready the viewer switches to it without interrupting.
3. To process videos ahead of time (overnight), drag a video or a whole folder onto
   **Process a folder.bat**. A folder is worked through two videos at a time.

When the analysis itself is improved, videos analysed before show **analysis out of date** in
the list. They still play with the skipping they have; opening one offers to redo it (it keeps
playing meanwhile, and switches to the new analysis when that's done), or drag the folder onto
**Process a folder.bat** to redo them all.

The hosted viewer (GitHub Pages) also finds the helper when it's running on the same PC,
so you can use either address. The helper only answers its own page and the hosted viewer, not
other web pages open in the browser: by default any `https://<name>.github.io` page counts as
the hosted viewer; `"origins": ["https://yourname.github.io"]` in `helper/config.json` (or
`ORIGINS` in the Docker `.env`) narrows that to yours. Chrome/Edge may ask once to allow it to reach "devices on
your local network" — that's the helper.

Needs Python 3 with numpy (`py -3.8` is what the launchers call) and ffmpeg on the PATH.
Uses the NVIDIA encoder when there is one, otherwise x264.

### Or as a Docker container

The helper can instead run in Docker Desktop, with no window: it starts with Docker, restarts
itself if it stops, and works through new videos (and analyses made by an older version) in the
background, one at a time.

1. Copy `.env.example` to `.env` and set `VIDEOS` to the folder that holds your paintings' folders.
2. In this folder: `docker compose up -d --build`

The viewer is at http://127.0.0.1:8777/ as before (**Brushwork Helper.bat** just opens it), and
**Process a folder.bat** hands folders to the container. The project folder is mapped into the
container, so after an update `docker compose restart` is enough; saved places stay in
`helper/positions.json`, shared with the plain helper. (If you move or rename the folders, change
`VIDEOS` and run `docker compose up -d`; saved places find their videos again by name and length.) An NVIDIA card is used for
the prepped copies when Docker can reach it (Docker Desktop with WSL 2 and a current driver);
without one they are made on the CPU. Set `AUTO=0` in `.env` to process videos only when you open them.

## On the iPad

**Streaming from the PC:** while the helper runs, open `http://<the PC's address>:8777/` in
Safari on the iPad (the helper's window shows the address). You get the same video list as on
the PC, and videos stream from it with nothing to copy (images are sent at up to 4096 px on a
tablet or phone, in full on a PC). Away from home this works over
Tailscale too, using the PC's Tailscale name or `100.x` address. Windows may ask once to let
Python through the firewall; allow it on private networks. This copy of the app needs the PC
and keeps its own settings, separate from the home-screen app below. To turn streaming off,
add `"network": false` to `helper/config.json`.

**Picking up where you left off:** the helper remembers where you were in each video (in
`helper/positions.json`), so stop on the PC and the iPad starts from there, and the other way
round. Whichever device moved last wins; a video left paused on one device moves to the newer
place when you come back to it. The **Continue watching** card at the top of the list is the
video you watched most recently on any device, and each session's row shows how far through it you are. This works for every copy of the app that reaches the helper
(not the home-screen app below, which Safari doesn't let talk to it).

**Copying the files over:**

1. Copy the video's `brushwork` folder (the prepped video, its `.brushwork.json` and the images) to the
   iPad, e.g. into Files › On My iPad.
2. Open Brushwork from the home screen, tap **Open video…**, and pick the video, its `.brushwork.json` and the images you want, all together.
3. The analysis is kept in the app. Next time only the video needs picking (Safari won't
   let a web app keep a link to a video in Files) — tap the session under **Recent**.

## How the analysis works

The recordings are Zoom layouts: the canvas camera fills the main view, the palette camera
sits in a corner picture-in-picture, a webcam strip at the side. The helper:

- finds the main view, and tracks the palette inset in any corner (it moves between
  sessions and sometimes within one) by its straight border lines, in lightness or colour
  (late in a painting a light palette can sit in front of an equally light background);
  time without it (a screen share, a close-up) is "other views", but the canvas is still
  watched then, leaving out where the inset last was, so touch-ups and signing shown
  without the palette still count as painting;
- tells when the recording shows people instead of the painting (Zoom's gallery or speaker
  view, at the start, the end and during questions) by the pure black Zoom puts around
  the tiles, and never counts that as painting;
- measures motion over the canvas (minus the inset) and over the palette, at 2 frames a
  second, 384×216;
- groups canvas motion into stretches and splits each stretch into 5-second pieces, then
  measures how much paint each piece added, at 768×432. A change counts only if it stays:
  it's compared with a clean canvas (the hand removed by taking the median of several
  frames) from just before the stretch, from just after it, from 30 seconds later, and
  from at least 30 seconds before, in lightness and in colour (so a stroke that changes
  the hue but not how light it is still counts). So pointing and gesturing, a brush resting on the
  panel, and a hand held still don't count as painting, and the parts of a long stretch
  that were only talking with the hands over the canvas are skipped. Small camera shakes
  and lighting shifts are allowed for, and a zoom or pan isn't taken for paint. A stretch
  that ends because the view changed is judged on what was painted up to then. (Analyses
  from before v1.29 count people on camera as painting, and ones from before v1.26 miss
  painting where the palette inset is hidden; the viewer still reads them and marks them
  "analysis out of date", and **Process a folder** redoes them);
- measures loudness every half second for talking (Zoom silences the room between
  phrases, so speech stands out clearly).

The viewer turns those numbers into the timeline with your settings, so changing how
strict "painting" is takes effect at once without re-analysing.

## Files

| File | What it does |
| --- | --- |
| `index.html` | Page markup: the library, the player, settings and time-split sheets |
| `app.css` | Styles (neutral greys, so nothing tints the video's colours) |
| `app.js` | The app: library, opening files or helper videos, playback with skipping / fast-forward / peeking, timelines, settings |
| `analysis.js` | Turns an analysis file into per-second categories, talking, and each mode's list of kept time ranges |
| `images.js` | Reference / finished images: the zoomable floating window and full-screen view |
| `store.js` | IndexedDB: saved analyses and images, where you were in each video, settings |
| `sw.js`, `version.js` | Offline copy of the app; bump `version.js` on every release |
| `manifest.webmanifest`, `apple-touch-icon.png` | Home-screen install |
| `helper/brushwork.py` | The PC helper: analysis, prep, and a small local server (port 8777) for the viewer |
| `Brushwork Helper.bat` | Starts the helper and opens the viewer |
| `Process a folder.bat` | Drag-and-drop batch processing |
