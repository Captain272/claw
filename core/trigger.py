"""
Claw global hotkey client — hands-free on any screen.

Hold-to-talk: press and hold the hotkey (default Right Option), speak, release.
On release it grabs a screenshot of the active screen, POSTs audio + image to
Claw Core's /listen, and the core transcribes, answers, speaks, and (for research)
saves a note to Obsidian.

This is the lightweight alternative to the Electron front-end — fully system-wide,
no browser/IDE binding. Needs macOS Accessibility + Microphone permission for the
process running it (grant once when prompted).

Usage:
  .venv/bin/python -m core.trigger                 # hold Right Option to talk
  .venv/bin/python -m core.trigger --test 3        # record 3s now (no hotkey), post
  .venv/bin/python -m core.trigger --key cmd_r     # use a different hold key
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

import requests

from . import config

def _server_url():
    c = config.load()
    return f"http://{c.get('host', '127.0.0.1')}:{c.get('port', 8848)}"


def _mic_index():
    return str(config.load().get("mic_index", "0"))


def _record_start(wav_path):
    """Start ffmpeg recording from the configured mic. Returns the Popen handle."""
    return subprocess.Popen(
        ["ffmpeg", "-y", "-f", "avfoundation", "-i", f":{_mic_index()}",
         "-ar", "16000", "-ac", "1", wav_path],
        stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def _record_stop(proc):
    """Gracefully stop ffmpeg (q) so it flushes the wav."""
    try:
        proc.communicate(input=b"q", timeout=5)
    except Exception:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except Exception:
            proc.kill()


def _screenshot(png_path):
    """Silent screenshot of the whole screen."""
    try:
        subprocess.run(["screencapture", "-x", png_path], timeout=10, check=True)
        return png_path
    except Exception:
        return None


def _send(wav_path, png_path=None):
    files = {"audio": ("clip.wav", open(wav_path, "rb"), "audio/wav")}
    # attach the screenshot only if it actually got captured (needs Screen Recording perm)
    if png_path and os.path.exists(png_path) and os.path.getsize(png_path) > 0:
        files["image"] = ("screen.png", open(png_path, "rb"), "image/png")
    try:
        r = requests.post(_server_url() + "/listen", files=files,
                          data={"speak": "true"}, timeout=120)
        r.raise_for_status()
        data = r.json()
        print(f"\n🎙  {data.get('transcript','')}")
        print(f"[{data.get('route','?')}] {data.get('speak','')}")
        if data.get("note_path"):
            print(f"📝 saved: {data['note_path']}")
        return data
    except Exception as e:
        print(f"[claw] request failed: {e}", file=sys.stderr)
        return None


def record_once(seconds, with_screenshot=True):
    """Record for N seconds and send — used for testing without a hotkey."""
    wav = tempfile.mktemp(suffix=".wav")
    png = tempfile.mktemp(suffix=".png") if with_screenshot else None
    print(f"[claw] recording {seconds}s ...")
    proc = _record_start(wav)
    time.sleep(seconds)
    _record_stop(proc)
    if png:
        _screenshot(png)
    print("[claw] sending ...")
    return _send(wav, png)


def hold_to_talk(key_name="alt_r"):
    """Block, recording while the hold key is pressed."""
    from pynput import keyboard

    hold_key = getattr(keyboard.Key, key_name, keyboard.Key.alt_r)
    state = {"proc": None, "wav": None}

    def on_press(key):
        if key == hold_key and state["proc"] is None:
            state["wav"] = tempfile.mktemp(suffix=".wav")
            state["proc"] = _record_start(state["wav"])
            print("\n[claw] 🔴 listening ...", flush=True)

    def on_release(key):
        if key == hold_key and state["proc"] is not None:
            _record_stop(state["proc"])
            state["proc"] = None
            png = tempfile.mktemp(suffix=".png")
            _screenshot(png)
            print("[claw] ⏳ thinking ...", flush=True)
            _send(state["wav"], png)

    print(f"[claw] ready — hold {key_name} to talk, Ctrl+C to quit.")
    with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        listener.join()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", type=float, metavar="SECONDS",
                    help="record N seconds now and send (no hotkey)")
    ap.add_argument("--key", default=None, help="pynput Key name to hold (default: config hold_key)")
    ap.add_argument("--no-screenshot", action="store_true")
    args = ap.parse_args()
    if args.test:
        record_once(args.test, with_screenshot=not args.no_screenshot)
    else:
        hold_to_talk(args.key or config.load().get("hold_key", "alt_r"))


if __name__ == "__main__":
    main()
