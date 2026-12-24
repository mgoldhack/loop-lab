---
name: verify
description: Check that Loop Lab really works end to end. Use after any change to loop_lab.py, before committing or saying a change is done, after upgrading magenta-rt, or when asked to test or verify Loop Lab.
---

# Verify Loop Lab

Run the app and use it. Reading the diff is not verification.

Everything runs in a temporary sandbox with its own library, keepers folder and
Trash. Never test against the user's real library or `~/Music/Loop Lab`, and
don't start `loop_lab.py` directly for testing.

## 1. Fast check (every change, about 10 seconds)

From the repo root, in the Python environment Loop Lab normally runs in:

```bash
python .claude/skills/verify/scripts/check.py
```

It swaps in a fake `mrt`, then generates, normalises, saves, crops and deletes
clips through the real HTTP API. It does this three times: laid out like
magenta-rt 2.0.3, like 3.0.0 after an upgrade (the old library must still be
used), and like a new 3.0.0 install. Exit code 0 means every check passed. If a
package is missing, find the right venv; don't skip the check.

## 2. Browser check (when the page, playback or regions changed)

```bash
python .claude/skills/verify/scripts/check.py --serve
```

This prints a URL and keeps running, so start it in the background and stop it
afterwards. In a browser, on that URL:

1. Generate 2 clips. Both rows appear with a drawn waveform.
2. Press play. The playhead moves and the clip loops.
3. Drag a region in the middle. Playback stays inside it.
4. Drag a region to the very right edge. It must loop, not stop
   (this broke before and was fixed in `e3cb9fd`).
5. Click the waveform once. The region clears.
6. Tick a clip and save it. The status says "Saved 1" and a tick appears.
7. Check the browser console for errors. A 404 for `/favicon.ico` is normal.

`Delete selected` opens a confirm dialog that can block browser automation.
The fast check covers deletion, so leave that button to the user.

## 3. Real model check (generation changes or a magenta-rt upgrade)

Needs an Apple Silicon Mac with `mrt` on PATH and the models downloaded:

```bash
python .claude/skills/verify/scripts/check.py --real
```

It makes two 2-second clips with `mrt2_small`. Add `--model mrt2_base` for the
other model. Don't run it while the user is generating in Loop Lab: both use
the same `mrt` output file.

The fake only copies the versions it knows about. When magenta-rt changes, read
its changelog and update `LAYOUTS` and `FAKE_MRT` in `check.py` to match.

## Reporting

- Say which of the three levels ran, and which didn't and why.
- If a check fails, fix the cause and rerun. Don't loosen a check to get a pass
  unless the behaviour was changed on purpose; then say so.
- Passing says the audio is valid, distinct and at the right level. It says
  nothing about whether it sounds good. Leave that to the user's ears.
- When fixing a bug this missed, add a check for it to `check.py`.
