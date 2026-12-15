"""
mini-skydive v1: typed goal -> screenshot -> vision model decides -> pyautogui acts.
Backends: "gemini" (cloud baseline) or "local" (open-weight model served by Ollama).
Run in regular Windows Python (not WSL).

    python agent.py                          # Gemini
    python agent.py --backend local          # default local model
    python agent.py --backend local --model ahmadwaqar/mai-ui:2b

Safety:
- Slam the mouse into any screen corner to abort (pyautogui FAILSAFE).
- Every action asks you to press Enter first (--no-confirm once you trust it).
"""

import argparse
import base64
import ctypes
import io
import json
import os
import re
import time
import urllib.error
import urllib.request

import mss
import pyautogui
from PIL import Image

# ---------------------------------------------------------------- config

GEMINI_MODEL = "gemini-3.5-flash-lite"   # 2.5-flash is retired for new users
LOCAL_URL = "http://localhost:11434/v1/chat/completions"   # Ollama's OpenAI-compatible API
DEFAULT_LOCAL_MODEL = "qwen3-vl:4b-instruct"

# Per-model quirks. "scale": the coordinate range the model was trained on
# (Qwen3-VL uses 0-1000, MAI-UI uses 0-999). "json_mode": ask the server to force JSON.
LOCAL_MODELS = {
    "qwen3-vl:4b-instruct": {"scale": 1000, "json_mode": True},
    "qwen3-vl:2b-instruct": {"scale": 1000, "json_mode": True},
    "ahmadwaqar/mai-ui:2b": {"scale": 999, "json_mode": False},
}

MAX_STEPS = 10
SHOT_WIDTH = {"gemini": 1280, "local": 1024}   # smaller image = fewer tokens = faster locally
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "runs.jsonl")

pyautogui.FAILSAFE = True
pyautogui.PAUSE = 0.3

SYSTEM = """You control a Windows computer to complete the user's goal.
You get a screenshot each step. Reply with ONLY one JSON object, no markdown:
{"action": "click", "x": <0-1000>, "y": <0-1000>, "why": "..."}
{"action": "type", "text": "...", "why": "..."}
{"action": "key", "keys": ["ctrl", "l"], "why": "..."}
{"action": "wait", "seconds": 2, "why": "..."}
{"action": "done", "why": "..."}
x and y are normalized: 0 = left/top edge, 1000 = right/bottom edge.
Rules:
- One action per reply.
- Prefer the keyboard when it works: to open an app, press ["win"], type its name, then press ["enter"].
- Reply "done" as soon as the goal is met. Never do extra steps beyond the goal."""

# ---------------------------------------------------------------- window focus

# The confirm prompt pulls focus back to this terminal, so remember the window
# the agent was working in and bring it back before each screenshot/action.
# Otherwise "type"/"key" actions land in the terminal instead of Chrome.
user32 = ctypes.windll.user32
console_hwnd = None
target_hwnd = None


def focus_target():
    if target_hwnd and user32.IsWindow(target_hwnd):
        user32.SetForegroundWindow(target_hwnd)
        time.sleep(0.3)


def remember_target():
    global target_hwnd
    hwnd = user32.GetForegroundWindow()
    if hwnd and hwnd != console_hwnd:
        target_hwnd = hwnd

# ---------------------------------------------------------------- screen


def screenshot(width):
    with mss.MSS() as sct:
        mon = sct.monitors[1]
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
    img = img.resize((width, int(img.height * width / img.width)))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue(), mon

# ---------------------------------------------------------------- backends


class GeminiBackend:
    name = "gemini"
    scale = 1000

    def __init__(self, model):
        from google import genai
        from google.genai import types
        self.genai, self.types = genai, types
        self.model = model or GEMINI_MODEL
        self.client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    def ask(self, prompt, jpg):
        # Free tier often throws 503 (overloaded) / 429 (rate limit): retry with backoff.
        for attempt in range(5):
            try:
                resp = self.client.models.generate_content(
                    model=self.model,
                    contents=[self.types.Part.from_bytes(data=jpg, mime_type="image/jpeg"), prompt],
                    config=self.types.GenerateContentConfig(
                        system_instruction=SYSTEM,
                        response_mime_type="application/json",
                    ),
                )
                return resp.text
            except self.genai.errors.APIError as e:
                if e.code not in (429, 500, 503) or attempt == 4:
                    raise
                delay = 2 ** (attempt + 1)
                print(f"  Gemini busy ({e.code}), retrying in {delay}s...")
                time.sleep(delay)


class LocalBackend:
    """Any OpenAI-compatible server: Ollama by default, also LM Studio / llama.cpp."""
    name = "local"

    def __init__(self, model):
        self.model = model or DEFAULT_LOCAL_MODEL
        cfg = LOCAL_MODELS.get(self.model, {"scale": 1000, "json_mode": True})
        self.scale = cfg["scale"]
        self.json_mode = cfg["json_mode"]

    def ask(self, prompt, jpg):
        img_url = "data:image/jpeg;base64," + base64.b64encode(jpg).decode()
        body = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": SYSTEM},
                {"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": img_url}},
                    {"type": "text", "text": prompt},
                ]},
            ],
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        req = urllib.request.Request(
            LOCAL_URL, data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json"},
        )
        try:
            # First call loads the model into VRAM, which can take a while.
            with urllib.request.urlopen(req, timeout=300) as r:
                data = json.load(r)
        except urllib.error.URLError as e:
            raise SystemExit(
                f"Can't reach the local model server at {LOCAL_URL} ({e}).\n"
                f"Is Ollama running? Did you `ollama pull {self.model}`?"
            )
        return data["choices"][0]["message"]["content"]

# ---------------------------------------------------------------- parsing

ACTION_ALIASES = {
    "left_click": "click", "tap": "click", "mouse_click": "click",
    "type_text": "type", "input": "type", "write": "type",
    "press": "key", "hotkey": "key", "key_press": "key",
    "sleep": "wait",
    "finish": "done", "terminate": "done", "answer": "done", "stop": "done",
}


def extract_json(text):
    """Pull the first JSON object out of a reply, ignoring <think> tags, fences, chatter."""
    text = re.sub(r"<think(?:ing)?>.*?</think(?:ing)?>", "", text, flags=re.S)
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch == "{":
            try:
                obj, _ = dec.raw_decode(text, i)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue
    raise ValueError(f"no JSON object in model reply: {text[:300]!r}")


def normalize(step, scale):
    """Turn whatever the model said into our action format, coords in 0-1000."""
    # MAI-UI style: {"name": "click", "arguments": {...}}
    if "arguments" in step and isinstance(step["arguments"], dict):
        step = {"action": step.get("name"), **step["arguments"]}
    a = str(step.get("action", "")).lower()
    a = ACTION_ALIASES.get(a, a)
    out = {"action": a, "why": step.get("why", step.get("thought", ""))}

    if a == "click":
        if "x" in step and "y" in step:
            x, y = step["x"], step["y"]
        elif "coordinate" in step or "point_2d" in step or "point" in step:
            x, y = step.get("coordinate") or step.get("point_2d") or step.get("point")
        elif "bbox_2d" in step:
            x1, y1, x2, y2 = step["bbox_2d"]
            x, y = (x1 + x2) / 2, (y1 + y2) / 2
        else:
            raise ValueError(f"click without coordinates: {step}")
        out["x"] = min(max(float(x) / scale * 1000, 0), 1000)
        out["y"] = min(max(float(y) / scale * 1000, 0), 1000)
    elif a == "type":
        out["text"] = str(step.get("text", step.get("content", "")))
    elif a == "key":
        keys = step.get("keys", step.get("key", []))
        if isinstance(keys, str):
            keys = keys.split("+")
        out["keys"] = [k.strip().lower() for k in keys]
    elif a == "wait":
        out["seconds"] = float(step.get("seconds", 1))
    elif a != "done":
        raise ValueError(f"unknown action: {step}")
    return out


def decide(backend, goal, history, jpg):
    prompt = f"Goal: {goal}\nActions so far: {history or 'none'}\nWhat next?"
    last_err = None
    for _ in range(2):   # small models sometimes babble; give them one retry
        raw = backend.ask(prompt, jpg)
        try:
            return normalize(extract_json(raw), backend.scale)
        except (ValueError, TypeError) as e:
            last_err = e
            print(f"  bad reply, retrying: {e}")
    raise last_err

# ---------------------------------------------------------------- actions + loop


def act(step, mon):
    a = step["action"]
    if a == "click":
        x = mon["left"] + step["x"] / 1000 * mon["width"]
        y = mon["top"] + step["y"] / 1000 * mon["height"]
        pyautogui.click(x, y)
    elif a == "type":
        pyautogui.write(step["text"], interval=0.02)
    elif a == "key":
        pyautogui.hotkey(*step["keys"])
    elif a == "wait":
        time.sleep(step["seconds"])


def log_run(record):
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")


def run(goal, backend, confirm=True):
    global console_hwnd
    console_hwnd = user32.GetForegroundWindow()
    history, times, result = [], [], "step_limit"
    print(f"Backend: {backend.name} / {backend.model}")
    try:
        for i in range(MAX_STEPS):
            focus_target()
            jpg, mon = screenshot(SHOT_WIDTH[backend.name])
            t0 = time.time()
            step = decide(backend, goal, history, jpg)
            times.append(round(time.time() - t0, 1))
            print(f"[{i+1}] {step}  ({times[-1]}s)")
            if step["action"] == "done":
                result = "done"
                break
            if confirm and input("Enter = do it, n = stop: ").strip().lower() == "n":
                result = "stopped"
                break
            focus_target()
            act(step, mon)
            history.append(step)
            time.sleep(1)
            remember_target()
        else:
            print("Hit step limit.")
    except Exception as e:
        result = f"error: {type(e).__name__}: {e}"
        print(result)

    # Ask the human whether it actually worked: "done" from the model isn't proof.
    ok = input("Did it actually complete the goal? (y/n): ").strip().lower() == "y"
    log_run({
        "time": time.strftime("%Y-%m-%d %H:%M:%S"), "backend": backend.name,
        "model": backend.model, "goal": goal, "result": result, "success": ok,
        "steps": len(history), "step_times": times,
    })
    print(f"Logged to {LOG_FILE}")


def main():
    p = argparse.ArgumentParser(description="mini-skydive computer agent")
    p.add_argument("--backend", choices=["gemini", "local"],
                   default=os.environ.get("BACKEND", "gemini"))
    p.add_argument("--model", help="override the model name")
    p.add_argument("--no-confirm", action="store_true", help="don't ask before each action")
    p.add_argument("goal", nargs="?", help="the task; asked interactively if left out")
    args = p.parse_args()

    backend = GeminiBackend(args.model) if args.backend == "gemini" else LocalBackend(args.model)
    run(args.goal or input("What should I do? "), backend, confirm=not args.no_confirm)


if __name__ == "__main__":
    main()
