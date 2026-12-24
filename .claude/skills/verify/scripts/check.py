#!/usr/bin/env python3
"""End-to-end check for Loop Lab, in a throwaway sandbox. See ../SKILL.md."""
import argparse
import array
import hashlib
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
APP = REPO / "loop_lab.py"

# How each magenta-rt version names its folder and its output file, and which
# folder the loop library should end up in. "upgraded" has a 2.x library already.
LAYOUTS = {
    "2.0.3": ("magenta-rt-v2", "output_audio_mlx_{}.wav", "magenta-rt-v2"),
    "3.0.0, upgraded": ("magenta-rt-v3", "output_audio_mlx_{}_mlxfn.wav", "magenta-rt-v2"),
    "3.0.0, new install": ("magenta-rt-v3", "output_audio_mlx_{}_mlxfn.wav", "magenta-rt-v3"),
}

# Stand-in for `mrt`: strict about flags, and quiet, so normalising has work to do.
FAKE_MRT = r'''
import argparse, array, math, os, sys, time, wave
p = argparse.ArgumentParser(allow_abbrev=False)
p.add_argument("a", choices=["mlx"]); p.add_argument("b", choices=["generate"])
p.add_argument("--prompt", required=True); p.add_argument("--model", required=True)
p.add_argument("--duration", type=float, required=True)
p.add_argument("--temperature", type=float, required=True)
p.add_argument("--top-k", type=int, required=True)
a = p.parse_args()
if a.prompt == "verify-fail":
    sys.exit("deliberate failure")
time.sleep(0.4)
sr, buf = 48000, array.array("h")
for i in range(int(sr * a.duration)):
    v = int(1500 * math.sin(2 * math.pi * 220 * a.temperature * i / sr))
    buf.extend((v, v))
out = os.path.join(os.environ["VERIFY_OUTPUTS"], os.environ["VERIFY_NAME"].format(a.model))
with wave.open(out, "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes(buf.tobytes())
print(f"Saved to {out} ({a.duration}s of audio)")
'''

# Runs the real `mrt` with the real HOME, then moves its file into the sandbox.
REAL_MRT = r'''
import os, re, shutil, subprocess, sys
env = dict(os.environ, HOME=os.environ["VERIFY_REAL_HOME"])
if "VERIFY_REAL_MAGENTA_HOME" in env:
    env["MAGENTA_HOME"] = env["VERIFY_REAL_MAGENTA_HOME"]
r = subprocess.run([os.environ["VERIFY_REAL_MRT"], *sys.argv[1:]], env=env,
                   stdout=subprocess.PIPE, text=True)
if r.returncode:
    print(r.stdout)
    sys.exit(r.returncode)
src = re.findall(r"^Saved to (.+\.wav) \(", r.stdout, re.M)[-1]
dst = os.path.join(os.environ["VERIFY_OUTPUTS"], os.path.basename(src))
shutil.move(src, dst)
print(r.stdout.replace(src, dst))
'''

# Stand-in for Stable Audio's `sa3`, equally strict. Also logs what it was asked.
FAKE_SA3 = r'''
import argparse, array, json, math, os, sys, time, wave
p = argparse.ArgumentParser(allow_abbrev=False)
p.add_argument("--dit", choices=["sm-music", "medium"], required=True)
p.add_argument("--decoder", choices=["same-s", "same-l"], required=True)
p.add_argument("--prompt", required=True); p.add_argument("--out", required=True)
p.add_argument("--seconds", type=float, required=True)
p.add_argument("--seed", type=int, required=True)
p.add_argument("--negative-prompt"); p.add_argument("--cfg", type=float, default=1.0)
a = p.parse_args()
with open(os.environ["VERIFY_SA3_LOG"], "a") as f:
    f.write(json.dumps(vars(a)) + "\n")
if a.prompt.startswith("verify-fail"):
    sys.exit("deliberate failure")
time.sleep(0.4)
sr, buf = 44100, array.array("h")
for i in range(round(sr * a.seconds)):
    v = int(1500 * math.sin(2 * math.pi * (100 + a.seed % 900) * i / sr))
    buf.extend((v, v))
with wave.open(a.out, "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(sr)
    w.writeframes(buf.tobytes())
'''

failures = 0


def check(name, ok, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  [{detail}]" if detail and not ok else ""))
    return ok


def call(base, method, path, body=None):
    req = urllib.request.Request(
        base + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def wait_idle(base, timeout):
    end = time.time() + timeout
    while time.time() < end:
        st = json.loads(call(base, "GET", "/api/status")[1])
        if not st["busy"]:
            return st
        time.sleep(0.2)
    return {"busy": True, "error": f"still busy after {timeout}s"}


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        info = (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes())
        return info, w.readframes(w.getnframes())


def levels(info, raw):
    """RMS and peak in dBFS, for 16-bit audio."""
    s = array.array("h", raw)
    rms = math.sqrt(sum(x * x for x in s) / len(s)) / 32768
    peak = max(abs(x) for x in s) / 32768
    return 20 * math.log10(rms + 1e-9), 20 * math.log10(peak + 1e-9)


def run_checks(base, box, lib, args):
    keep, trash = box / "keepers", box / "home/.Trash"
    sa3 = args.model.startswith("sa3")
    count, limit = (2, 1800) if args.real else (3, 60)
    gen = {"prompt": "techno drum loop", "model": args.model, "outputs": count}
    if sa3:   # the prompt's tempo must lose to the fader's
        gen.update(prompt="techno drum loop, 90 BPM", bpm=140, bars=2, negative="vocals")
        secs, slack = 2 * 4 * 60 / 140, 0.0001
    else:
        gen.update(duration=2, temperature=1.05, top_k=130)
        secs, slack = 2, 0.25

    code, page = call(base, "GET", "/")
    check("page loads", code == 200 and b"/api/generate" in page, code)
    code, _ = call(base, "POST", "/api/generate", {"prompt": "  "})
    check("empty prompt is refused", code == 400, code)

    code, _ = call(base, "POST", "/api/generate", dict(gen, model="nope"))
    check("unknown model is refused", code == 400, code)
    if not args.real:
        absent = "mrt2_small" if sa3 else "sa3_small"
        shown = {m["id"]: m["installed"] for m in json.loads(call(base, "GET", "/api/models")[1])["models"]}
        check("menu shows what is installed", shown[args.model] and not shown[absent], shown)
        code, _ = call(base, "POST", "/api/generate", dict(gen, model=absent))
        check("a model that isn't installed is refused", code == 400, code)

    code, _ = call(base, "POST", "/api/generate", gen)
    check("generation starts", code == 200, code)
    code, _ = call(base, "POST", "/api/generate", gen)
    check("second batch is refused while busy", code == 409, code)
    st = wait_idle(base, limit)
    check("generation finishes without error", not st["busy"] and not st["error"], st["error"])

    check("library is in the expected folder", (lib / "manifest.json").exists(), lib)
    clips = json.loads(call(base, "GET", "/api/clips")[1])["clips"]
    if not check(f"{count} clips listed", len(clips) == count, len(clips)):
        return
    names = [c["file"] for c in clips]
    key = "seed" if sa3 else "temp"
    check(f"each clip has its own {key}", len({c[key] for c in clips}) == count)
    audio = {n: read_wav(lib / n) for n in names}
    check("each clip's audio is different",
          len({hashlib.sha256(raw).digest() for _, raw in audio.values()}) == count)
    for n, (info, raw) in audio.items():
        got = info[3] / info[2]
        check("length is exactly 2 bars at 140 BPM" if sa3 else f"length is about {secs}s",
              abs(got - secs) < slack, f"{n}: {got:.4f}s")
        if info[1] != 2:
            check("clip is 16-bit", False, f"{n}: {info[1] * 8}-bit")
            continue
        rms, peak = levels(info, raw)
        # Target is -18 dB RMS, unless that would push the peak past -1 dB.
        check("level is normalised", peak < -0.9 and (abs(rms + 18) < 0.3 or abs(peak + 1) < 0.1),
              f"{n}: rms {rms:.1f} dB, peak {peak:.1f} dB")

    a, b = names[:2]
    code, body = call(base, "GET", "/clips/" + a)
    check("clip is served to the browser", code == 200 and body == (lib / a).read_bytes(), code)

    call(base, "POST", "/api/keep", {"files": [a]})
    check("save copies the whole clip",
          (keep / a).exists() and (keep / a).read_bytes() == (lib / a).read_bytes())
    listed = json.loads(call(base, "GET", "/api/clips")[1])["clips"]
    check("saved clip is marked as saved", {c["file"]: c["saved"] for c in listed}.get(a) is True)

    call(base, "POST", "/api/keep", {"files": [b], "regions": {b: {"start": 0.25, "end": 0.75}}})
    crops = list(keep.glob(Path(b).stem + "_*s.wav"))
    if check("save with a region writes one crop", len(crops) == 1, len(crops)):
        (ch, width, _, n), raw = audio[b]
        s, e = round(0.25 * n) * ch * width, round(0.75 * n) * ch * width
        check("crop is sample-accurate", read_wav(crops[0])[1] == raw[s:e])

    call(base, "DELETE", "/api/clips/" + a)
    check("delete moves the clip to the Trash", (trash / a).exists() and not (lib / a).exists())
    left = json.loads((lib / "manifest.json").read_text())["clips"]
    check("delete updates the manifest", [c["file"] for c in left if c["file"] == a] == [])
    check("delete leaves the saved copy alone", (keep / a).exists())

    outside = lib.parent / "outside.wav"
    outside.write_bytes(b"x")
    code, body = call(base, "POST", "/api/keep", {"files": ["../outside.wav"]})
    check("save can't reach outside the library", code == 200 and json.loads(body)["saved"] == 0)

    if not args.real:
        call(base, "POST", "/api/generate", dict(gen, prompt="verify-fail"))
        st = wait_idle(base, 30)
        check("a model failure is reported", not st["busy"] and "deliberate failure" in st["error"], st)
        call(base, "POST", "/api/generate", dict(gen, outputs=1))
        st = wait_idle(base, 30)
        check("generation recovers after a failure", not st["busy"] and not st["error"], st)


    if sa3 and not args.real:
        calls = [json.loads(x) for x in (box / "sa3.log").read_text().splitlines()]
        check("tempo is in the prompt once", calls[0]["prompt"] == "techno drum loop 140 BPM", calls[0])
        check("leave-out text is passed with guidance on",
              calls[0]["negative_prompt"] == "vocals" and calls[0]["cfg"] > 1, calls[0])
        call(base, "POST", "/api/generate", {"prompt": "-rain on tin, 90 BPM", "model": "sa3_medium",
                                             "outputs": 1, "bpm": None, "duration": 3})
        st = wait_idle(base, 30)
        last = json.loads((box / "sa3.log").read_text().splitlines()[-1])
        check("without a tempo, the prompt and seconds are used as given", not st["error"]
              and (last["prompt"], last["seconds"], last["cfg"]) == ("-rain on tin, 90 BPM", 3.0, 1.0), last)
        check("medium uses the medium model", (last["dit"], last["decoder"]) == ("medium", "same-l"), last)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--real", action="store_true", help="use the real model")
    p.add_argument("--serve", action="store_true", help="keep the sandbox app running for a browser")
    p.add_argument("--model", default="mrt2_small", help="for --real: mrt2_small, mrt2_base, sa3_small or sa3_medium")
    args = p.parse_args()

    missing = []
    for mod in ("flask", "numpy", "soundfile"):
        try:
            __import__(mod)
        except Exception:
            missing.append(mod)
    if missing:
        # Loop Lab silently skips normalising without numpy/soundfile.
        sys.exit(f"Missing in {sys.executable}: {', '.join(missing)}. Use Loop Lab's own venv.")

    # Being stopped in the background should clean up like Ctrl+C does.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if args.real:
        if args.model.startswith("sa3") and not real_sa3().exists():
            sys.exit(f"Stable Audio's `sa3` is not at {real_sa3()}. See the README, or set LOOP_LAB_SA3.")
        if args.model.startswith("mrt") and not shutil.which("mrt"):
            sys.exit("`mrt` is not on PATH. Activate the magenta-rt venv first.")
    if args.real or args.serve:
        if args.real:
            print(f"\n== real {args.model}")
        run_sandbox("3.0.0, new install", args)
    else:
        for layout in LAYOUTS:
            print(f"\n== fake mrt, laid out like {layout}")
            args.model = "mrt2_small"
            run_sandbox(layout, args)
        print("\n== fake Stable Audio")
        args.model = "sa3_small"
        run_sandbox("3.0.0, new install", args)
    if not args.serve:
        print("\n" + (f"{failures} check(s) failed" if failures else "All checks passed")
              + (" (real model)" if args.real else " (fake models)"))
    sys.exit(bool(failures))


def real_sa3():
    p = Path(os.environ.get("LOOP_LAB_SA3") or "~/stable-audio-3/optimized/mlx/sa3").expanduser().absolute()
    return p / "sa3" if p.is_dir() else p


def without(command, path):
    """PATH minus any folder holding `command`, so the user's own copy is never run."""
    return os.pathsep.join(d for d in path.split(os.pathsep) if not (Path(d) / command).exists())


def run_sandbox(layout, args):
    failed_before = failures
    folder, name, library = LAYOUTS[layout]
    box = Path(tempfile.mkdtemp(prefix="loop-lab-verify-"))
    magenta = box / "home/Documents/Magenta"
    outputs, lib = magenta / folder / "outputs", magenta / library / "outputs/loop-lab"
    for d in (box / "bin", box / "home/.Trash", box / "keepers", outputs):
        d.mkdir(parents=True)
    if library != folder:
        lib.mkdir(parents=True)
        (lib / "manifest.json").write_text('{"clips": []}')
    # The app must find these folders by itself, so its own overrides are cleared.
    env = {k: v for k, v in os.environ.items() if k not in ("LOOP_LAB_MAGENTA_HOME", "MAGENTA_HOME", "LOOP_LAB_SA3")}
    env.update(HOME=str(box / "home"), LOOP_LAB_KEEPERS=str(box / "keepers"),
               VERIFY_OUTPUTS=str(outputs), VERIFY_NAME=name,
               VERIFY_SA3_LOG=str(box / "sa3.log"),
               PATH=f"{box / 'bin'}{os.pathsep}{without('mrt', os.environ['PATH'])}")
    def shim(path, lines):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\n" + lines + "\n")
        path.chmod(0o755)

    use_sa3 = args.serve or args.model.startswith("sa3")
    use_mrt = args.serve or not use_sa3
    if use_mrt:
        if args.real:
            env.update(VERIFY_REAL_MRT=shutil.which("mrt"), VERIFY_REAL_HOME=str(Path.home()))
            if "MAGENTA_HOME" in os.environ:
                env["VERIFY_REAL_MAGENTA_HOME"] = os.environ["MAGENTA_HOME"]
        (box / "bin/mrt.py").write_text(REAL_MRT if args.real else FAKE_MRT)
        shim(box / "bin/mrt", f'exec "{sys.executable}" "{box}/bin/mrt.py" "$@"')
    if use_sa3:
        mlx = box / "home/stable-audio-3/optimized/mlx"
        (mlx / ".venv").mkdir(parents=True)
        if args.real:   # real HOME, so it finds its downloaded models
            shim(mlx / "sa3", f'HOME="{Path.home()}" exec "{real_sa3()}" "$@"')
        else:
            (mlx / "sa3.py").write_text(FAKE_SA3)
            shim(mlx / "sa3", f'exec "{sys.executable}" "{mlx}/sa3.py" "$@"')

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        env["LOOP_LAB_PORT"] = str(s.getsockname()[1])
    base = f"http://127.0.0.1:{env['LOOP_LAB_PORT']}"
    log = open(box / "server.log", "w")
    app = subprocess.Popen([sys.executable, str(APP)], env=env, stdout=log, stderr=log)
    try:
        for _ in range(100):
            try:
                call(base, "GET", "/api/status")
                break
            except OSError:
                if app.poll() is not None:
                    break
                time.sleep(0.1)
        else:
            app.kill()
        if app.poll() is not None:
            check("app starts", False, (box / "server.log").read_text()[-600:])
        elif args.serve:
            print(f"Sandbox app: {base}  (Ctrl+C to stop)", flush=True)
            app.wait()
        else:
            run_checks(base, box, lib, args)
    except KeyboardInterrupt:
        pass
    finally:
        app.terminate()
        app.wait()
        log.close()
        if failures > failed_before:
            print(f"\nServer log (last lines):\n{(box / 'server.log').read_text()[-1200:]}")
        shutil.rmtree(box, ignore_errors=True)


if __name__ == "__main__":
    main()
