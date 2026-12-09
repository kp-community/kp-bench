# kp-bench

Compares two installs of **Kingpin: Life of Crime** (1999). It plays the same recorded demo on both and answers:

* **Which is faster**, by how much, and whether the difference is real or chance.
* **Do they draw the same picture?** It saves the same frames from both and shows them side by side with the differences.

Use it to compare two renderers (`ref_gl.dll`), two `kingpin.exe` builds, or a stock game against a patched one.

kp-bench is not affiliated with the makers or publishers of Kingpin. **You need your own copy of the game**: no game files,
demos or screenshots are included.

## What you need

* Windows, and [Python](https://www.python.org/downloads/) 3.10 or newer. Nothing else has to be installed, but with
  [numpy](https://numpy.org) (`python -m pip install numpy`) the picture comparison is much faster, with the same results.
* kp-bench from the Releases page, unzipped. (From a source checkout, first run `wrap\build.cmd`; it needs the Visual Studio
  C++ x86 tools.)
* Two Kingpin 1.21 folders to compare, called **A** and **B**. Use copies outside `Program Files`, because kp-bench must be
  able to write to them. You can give the same folder twice to see how much results vary by chance.
* A demo that is in both folders, in `main\demos`. Look there for a `.dm2` file. To record one, start a game, open the console
  (the key left of `1`), type `record mydemo`, play for a minute, then type `stop`.

## Quick start

Open a command prompt in the kp-bench folder (type `cmd` in Explorer's address bar there). Each command is one line.

**Speed only.** Put in your own folders and demo name:

```
python kpbench.py run --a C:\Games\KingpinA --b C:\Games\KingpinB --demo mydemo.dm2 --set vid_fullscreen 0 --set gl_mode 3 --out speed
```

**Or speed and pictures.** Add `--every 50` to also save every 50th frame:

```
python kpbench.py run --a C:\Games\KingpinA --b C:\Games\KingpinB --demo mydemo.dm2 --every 50 --set vid_fullscreen 0 --set gl_mode 3 --out pictures
```

Close Kingpin first. Game windows will open and close by themselves; leave the PC alone meanwhile. The speed test takes a few
minutes. The pictures add six more plays of the demo at 60 frames per second, plus the time to compare them (seconds with
numpy, minutes without it at large picture sizes).

The result is printed at the end. Open `report.html` in the `--out` folder for the details. Both installs are put back as they
were. Every test needs a new `--out` folder.

## Reading the result

**Speed**, for example `Speed: B is 65.2% faster. A 594.0 fps, B 981.4 fps; ... p < 0.0001: strong evidence of a difference.`

| It says | Meaning |
| --- | --- |
| evidence / strong evidence of a difference | trust which side is faster; "95% CI" is the likely range of the gap in fps |
| no measurable difference | any gap is smaller than the normal variation; add `--runs 8` to look closer |
| SPEED NOT MEASURED | vertical sync is holding the game at the monitor's rate: turn it off in the graphics driver |
| cannot run much faster than 1000 fps | the game's own limit: read the difference as "at least this much". A larger picture (`--set gl_mode 6`) sometimes brings a side below it |

A result holds for that demo, picture size and PC.

**Pictures** get one verdict per frame:

| Verdict | Meaning |
| --- | --- |
| SAME | no difference beyond the normal variation between two runs of one install |
| TINY | a real difference, but too small to see |
| **DIFFERENT** | a real difference: look at it in the report |
| UNCLEAR | fire, smoke or sparks vary so much from run to run that a real difference could hide |
| UNALIGNED | even runs of one install show very different pictures here, usually a screen full of fire: ignore this frame |
| MISSING | not saved on one side |

If no frame is DIFFERENT, the two draw the same picture as far as could be measured. If many are UNCLEAR, pick calm moments with
`--frames` and run again.

In the difference picture black means identical, and brighter means a larger difference. It compares the first run of each side,
so random effects show up in it even when the verdict is SAME. "Confidence" counts the runs: 1 low, 2 medium, 3 or more high.

## If a run was interrupted

If kp-bench was killed or the PC crashed, the next run refuses to start and prints the command to type, which is:

```
python kpbench.py restore --game C:\Games\KingpinA C:\Games\KingpinB
```

Name both folders, and close Kingpin first. Configs and saved games that changed since are first copied to a
`kpbench-kept-...` folder in the install: delete it if you don't need it. If you replaced a game file yourself in the meantime,
add `--accept`.

## Changing game settings

`--set NAME VALUE` sets a game setting on both sides and can be repeated. Or list settings in a file and use `--config my.cfg`:

```
// my.cfg: blocky textures, as in software mode
set gl_texturemode "GL_NEAREST"
set gl_mode 4
```

| Setting | Values |
| --- | --- |
| `vid_fullscreen` | 0 = window (recommended), 1 = full screen |
| `gl_mode` | picture size: 0 is 640x480, 3 is 1024x768, 6 is 1600x1200. Some installs ignore it and use their own setting, such as `vid_size`; a report with pictures shows the actual size |
| `gl_texturemode` | `GL_NEAREST`, `GL_LINEAR_MIPMAP_NEAREST`, `GL_LINEAR_MIPMAP_LINEAR` |
| `gl_swapinterval` | 0 = vertical sync off. kp-bench sets this unless you set it yourself |

Anything else comes from each install's own configuration, so check **Effective settings** in the report: it lists the settings
that differ between A and B, and flags the ones you asked for that a side does not know or did not take. It shows what the game
reports; the graphics driver can still override it. Your settings win over the install's own `config.cfg` and `autoexec.cfg`: only start-up settings (`vid_*`, `gl_mode`, `gl_driver`, `gl_multisample`, `gl_swapinterval`) go on the game's command line; the others are set from a small config just before the demo loads, which also keeps the command line under the engine's limit.

## Suites: is a new build faithful to the original?

A suite is a list of short scripted scenes (fire each weapon at a wall, stand in a map, set off an explosion) in a YAML file;
`suites/standard.yaml` is the one that comes with kp-bench. The scenes are recorded once as demos on an unmodified game, their
pictures are captured once from one or more reference installs (*baked*), and every new build is then played through the same
demos and compared with those pictures. A *profile* names the picture size, the settings each side uses and which reference it
is compared with: the standard suite has `retail` (1600x1200, the stock game) and `4k` (3840x2160, against a patched game
that can draw that size).

```
python kpbench.py suite record suites\standard.yaml --game C:\Games\KingpinRetail --store C:\kpb-store
python kpbench.py suite bake   suites\standard.yaml --game C:\Games\KingpinRetail --store C:\kpb-store --ref retail --profile retail
python kpbench.py suite run    suites\standard.yaml --game C:\Games\KingpinNew --store C:\kpb-store --out C:\kpb-results\today
```

`record` and `bake` are done once. `run --quick` is the check after every change: the suite's `quick` group (a few scenes per profile that cover the most code, about 30 seconds), with one game run per scene, because the reference's own repeat runs already give the noise floor. The whole `run` is for before a release. The store holds the demos and the reference pictures, each
pinned by its SHA-256, so a reference cannot silently be compared with a different demo. `run` writes `summary.html` with every
scene's verdict per frame (the same verdicts as above) and the difference pictures. It captures the scenes back to back and
compares the pictures in the background meanwhile, in worker processes (`--jobs N`, default: the number of processors less
two). The new build is captured with the settings in the suite's `classic_look` (extras off), so any difference from a
reference is something to look at; settings an install does not know are ignored. `suite check FILE` lists a suite's scenes;
`--only id,id` limits any of these commands to some scenes, and `run --profiles name` to some profiles.

**Approved differences.** When a build differs from a reference on purpose, `suite accept SUITE.yaml --game DIR --store DIR
--profile P --only ids --reason "why"` captures the build, keeps its own pictures of the frames that differ (or of `--frames
N,N`) and records the reason. Later runs compare those frames with the approved pictures instead of the reference: KNOWN while
nothing changed (the report shows the reason and links the approved difference), DIFFERENT when the picture changed again.
Frames that match the reference stay checked against it. Accepting a scenario again without `--frames` replaces its approval.

**Game state.** Pictures show what the client draws; they cannot show whether the game itself ran the same, because a demo
plays back without the game running. Give `bake` and `run` a recording game DLL with `--recorder DLL` and each scripted scene
is also played live (a real game on a listen server, the same scripts `record` uses) with the recorder in place of the
install's own game DLL:

```
python kpbench.py suite bake suites\standard.yaml --game C:\Games\KingpinRetail --store C:\kpb-store --ref retail --profile retail --recorder C:\kpv\gamex86.dll
python kpbench.py suite run  suites\standard.yaml --game C:\Games\KingpinNew --store C:\kpb-store --out C:\kpb-results\today --recorder C:\kpv\gamex86.dll
```

`bake` plays each scene twice and keeps its log as the reference only when both plays are identical: a scene that does not
repeat exactly on one build cannot be compared between two. It is done once per reference (resolution and look settings do
not touch the game) and kept under `refs/<ref>/gamestate/`; baking another profile of the same reference reuses it. `run`
plays each scene once on the new build after the pictures are captured, while they are compared, and adds a game state verdict
per scene: SAME, TINY (only raw float bits or collision traces differ, never the game state or its events: the original
game's x87 maths against a modern compiler's), DIFFERENT (with the first frame, entity and field that differ) or MISSING. A
reference recorded with another recorder is not compared: bake it again with the new one. Scenes that play a fixed demo have
no script and get no game state verdict.

kp-bench does not provide the recording DLL. It copies the install's `main\gamex86.dll` beside it as `gamex86_real.dll` (the
recorder loads that), puts the recorder in its place, tells it where to write through the `KPV_OUT` environment variable, and
puts the install back afterwards. Two logs can also be compared by hand: `python -m kpb.gamestate REF.log NEW.log`.

`suites\gamestate.yaml` is a suite of game state scenes only: a scene without `shots` takes no pictures and needs no
recorded demo. Where the standard suite keeps the game quiet (`notarget`, `give all`, short scenes), these make it work:
NPCs that fight back, the player taking damage, jumps, falls and sliding along walls, pickups, saving and loading, and
long routes. A scene's own `setup: [...]` replaces the suite's `weapon_setup` (`[]` for none), and `look D in S` looks D
degrees down (negative: up).

Two things cannot be compared this way, because the original game does not repeat them exactly. Save files hold memory
addresses that differ between two plays of the same build (saving is checked by loading instead: the game state after a
load is in the log). And after a level change the player enters the new level a server frame earlier or later from one
play to the next, so a scene that changes level cannot repeat.

The store contains pictures and demos of the game: keep it to yourself and out of any repository.

## Commands

| Command | What it does |
| --- | --- |
| `kpbench.py run --a DIR --b DIR --demo NAME.dm2 ...` | play, collect and report |
| `kpbench.py report OUTDIR` | rebuild the report (thresholds can be changed) |
| `kpbench.py diff DIR_A DIR_B [--out DIR]` | compare two folders of `kpshot_N.tga` pictures |
| `kpbench.py restore --game DIR [DIR] [--accept]` | put installs back after an interrupted run |
| `kpbench.py suite check\|record\|bake\|run SUITE.yaml ...` | suites, see above |

| Option of `run` | |
| --- | --- |
| `--every N` / `--frames 50,100` | which frames to save, counted from 1. Leave both out for speed only |
| `--runs N` | counted runs per side (default 3; at least 2) |
| `--set NAME VALUE`, `--config FILE` | game settings |
| `--out DIR` | result folder |
| `--timeout S` | seconds allowed per run (default 300). Raise it for demos longer than about 4 minutes |
| `--capture gl\|ref\|window` | how pictures are taken, see below; `--capture-a` / `--capture-b` for one side |

The exit code is 0 when it worked, 1 for an error, and 3 when an install was not restored cleanly. `report.json` holds
everything in the report; its `headline` is the printed summary.

## Sharing a report

`report.html` needs only the `report_images` folder beside it. It contains screenshots, the last part of the folder names, file
hashes and game settings. Passwords, player and host names and server addresses are left out.

## How it works

**Timing.** The demo is played with `timedemo 1`, as fast as possible, and the game's own `N frames, S seconds: F fps` line is
read from its log. First each side is started once to read its own
settings (and with `--every` once more to count the frames). Two warm-up runs per side follow, because first runs are slow. None of
these count. The counted runs go A, B, B, A,
... so that slow drift hits both alike. The interval and p-value come from Welch's t-test; p is how often a difference this
large would appear by chance if both sides were equally fast.

**Pictures** come from separate runs held at 60 fps, because some effects follow the real clock and would be out of step if one
side ran faster. Per frame, *noise* is the largest difference between two runs of one side (mean channel difference from 0 to
255, and the share of pixels changed), and *cross* is the average of the same between A and B. The frame is DIFFERENT when
cross exceeds twice the noise, or a small floor (0.05; 0.1% of pixels). It is TINY instead if the mean is under 0.25 and fewer
than 0.05% of pixels are off by more than 32 levels, and UNCLEAR instead of SAME if the mean noise is over 1. UNALIGNED means runs
of one side differ by more than 32 levels on over 30% of the pixels; if that happens on a quarter of the frames, the whole
comparison is called not valid. `kpbench.py report --help` lists the thresholds you can change.

**Capture modes.**

* `gl` (default): a small OpenGL library, `kpshot_opengl32.dll`, is added to the install and selected with the game's `gl_driver`
  setting. It passes everything on to the `opengl32.dll` the install would use (including wrappers) and copies the picture
  before it is shown. The renderer is untouched, so patches that check it keep working. Frames are counted when they use the
  depth test (`--count` offers alternatives).
* `ref`: `ref_gl.dll` is replaced during the run by a wrapper that loads the real one. For installs that ignore `gl_driver`;
  patches that check `ref_gl.dll` will refuse it.
* `window`: experimental screen grabs, not frame-exact.

**What it touches.** During a run it adds the capture library (or, in `ref` mode, swaps `ref_gl.dll`), and the game rewrites its
config, log and saves. Everything is put back afterwards and checked by SHA-256.

## Limitations

* One game at a time: it refuses to start while Kingpin is running.
* Demos only. Do not join servers with the capture library: it redirects the game's picture output in memory.
* An install whose own config selects an OpenGL driver other than `opengl32` is timed with that driver, but its pictures are
  taken with `opengl32.dll`.
* Without numpy the picture comparison is plain Python: above about 1024x768 it is slow.
* Antivirus programs may warn about or remove the capture libraries. `kpshot_opengl32.dll` stands in for the system's
  `opengl32.dll` and `kpshot.dll` for `ref_gl.dll`, which is how DLL hijacking works too, and the release files are not signed.
  They only pass calls on and copy pictures; their source is in `wrap/`, so you can read it and build them yourself with
  `wrap\build.cmd`. If a scanner deletes one, restore it from the zip and allow the kp-bench folder in the scanner, or build your
  own. Only download kp-bench from this project's Releases page.

## Tests and licence

`python -m unittest discover -s tests`. MIT licence, see `LICENSE`.
