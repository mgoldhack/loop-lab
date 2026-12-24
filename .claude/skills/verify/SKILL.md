---
name: verify
description: Check that Loop Lab really works end to end. Use after any change to loop_lab.py, before committing or saying a change is done, after upgrading magenta-rt or Stable Audio, or when asked to test or verify Loop Lab.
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

It swaps in fake `mrt` and `sa3` commands, then generates, normalises, saves, crops and deletes
clips through the real HTTP API. It does this four times: laid out like
magenta-rt 2.0.3, like 3.0.0 after an upgrade (the old library must still be
used), like a new 3.0.0 install, and with only Stable Audio installed. Exit code 0 means every check passed. If a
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
7. Switch the model between Stable Audio and Magenta. Stable Audio shows BPM,
   Length in bars and "leave out"; Magenta shows Randomness and Complexity.
8. On Stable Audio, type "90 bpm" in the prompt. The BPM fader follows. Move the
   fader and the prompt follows. Untick BPM and Length changes to seconds.
9. Check the browser console for errors. A 404 for `/favicon.ico` is normal.

`Delete selected` opens a confirm dialog that can block browser automation.
The fast check covers deletion, so leave that button to the user.

## 3. Real model check (generation changes, or a model upgrade)

Needs an Apple Silicon Mac with the model installed. Check the one that changed:

```bash
python .claude/skills/verify/scripts/check.py --real                    # Magenta, mrt on PATH
python .claude/skills/verify/scripts/check.py --real --model sa3_small  # Stable Audio
```

Each makes two short clips. `mrt2_base` and `sa3_medium` also work. Don't run it while the user is generating in Loop Lab: both use
the same `mrt` output file. (Stable Audio doesn't have this problem.)

The fake only copies the versions it knows about. When magenta-rt or
Stable Audio changes, read its changelog and update `LAYOUTS`, `FAKE_MRT` or
`FAKE_SA3` in `check.py` to match.

## Reporting

- Say which of the three levels ran, and which didn't and why.
- If a check fails, fix the cause and rerun. Don't loosen a check to get a pass
  unless the behaviour was changed on purpose; then say so.
- Passing says the audio is valid, distinct and at the right level. It says
  nothing about whether it sounds good. Leave that to the user's ears.
- When fixing a bug this missed, add a check for it to `check.py`.
