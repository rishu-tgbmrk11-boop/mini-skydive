# mini-skydive

A scrappy, free, voice-controlled computer agent: you talk, it looks at your screen, decides what to do, and moves the mouse and keyboard for you. Runs fully local on a 6 GB laptop GPU (or with Gemini as a cloud baseline). Built step by step as a learning project.

**Status:** voice-controlled, fully local on a 6 GB RTX 4050. **6/6 on the benchmark** with Qwen3-VL 4B (see [Benchmark](#benchmark)).

## How it works

```
mic -> faster-whisper (GPU, Hindi/Hinglish -> English) -> goal
goal -> fast path? ("open X", "search X", "play X on YouTube": done instantly, no model)
     -> planner: model writes the remaining steps once
     -> loop: screenshot + numbered UI boxes -> model picks ONE action -> pyautogui does it
     -> "done" -> verifier checks the screenshot -> Windows TTS speaks the result
```

What makes a 4B model actually work (each one came from a real failure):

| Piece | Problem it fixes |
|---|---|
| **Set-of-Mark grounding** (`ui.py`) | Small models can't hit exact pixels. Windows UI Automation lists every button/link/text box; they get numbered boxes on the screenshot and the model answers `{"action": "click", "element": 12}`. Pixel coords still work as a fallback. |
| **Fast-path skills** (`skills.py`) | The model wandered through the Start menu to open Notepad. Now "open X / search X / play X on YouTube" run deterministically; YouTube even resolves the first video directly. The model only does what's left. |
| **Planner** | Clicking 1, 2, 7, × (wrong order) in Calculator. One planning call up front, then each step is told "NEXT STEP: click 'Multiply by'". |
| **Verifier** | The model said "12 × 7 = 84" while the screen showed 127. A second call checks the screenshot before accepting "done". |
| **Repeat / stuck guard** | The model clicked the same taskbar icon forever, or typed the same text twice. Repeats are blocked; the model is told to try something else; after two it stops. |
| **Focus handling** | Windows launches apps behind the terminal, and the classic Alt-key trick put Notepad into menu mode and ate the paste. New windows are detected and brought forward with `AttachThreadInput`, no keys sent. |
| **Clipboard typing** | `pyautogui.write` dropped letters ("skydive" -> "kydiv") and can't type Hindi. Text is pasted. |
| **Question routing** | "What time is it?" made the model type the question into the terminal. Questions now go straight to a screenshot Q&A call. |

- Actions: `open` (URL or app), `click`, `double_click`, `right_click`, `scroll`, `type`, `key`, `wait`, `done`
- Coordinates are normalized 0–1000 and mapped to real screen pixels.

### Safety

- **Esc** stops the current task at any time, whatever window has focus.
- Mouse into a screen corner = pyautogui failsafe abort.
- `--confirm all` (default for `agent.py`): Enter before every action.
- `--confirm risky` (default for `skydive.py`): asks only for risky actions (send, delete, buy, submit, install, Alt+F4...). The model flags them and a keyword check backs it up. Answer "yes" / "haan" by voice.
- `open` only launches URLs or bare app names, never file paths.
- **Sensitive windows:** typing or pressing keys in a window titled like `.env`, password, secret, wallet, bank, UPI... always asks first, whatever `--confirm` says.
- **Privacy:** with `--backend local` screenshots never leave the laptop. With `--backend gemini` every screenshot goes to Google — close anything private first.

## Setup (Windows PowerShell, not WSL)

WSL can't see or click the Windows desktop, so use regular Windows Python.

```powershell
git clone https://github.com/rishu-tgbmrk11-boop/mini-skydive.git
cd mini-skydive
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt        # includes ~1 GB of CUDA DLLs for Whisper on GPU
ollama pull qwen3-vl:4b-instruct       # ~3.3 GB, fits a 6 GB GPU
```

Optional Gemini baseline: `setx GEMINI_API_KEY "your-key-from-aistudio.google.com"`, then open a new terminal.

## Use it

```powershell
python skydive.py                  # press Enter, speak: "open YouTube and search lofi music"
python skydive.py --wake           # hands-free: "Skydive, open notepad and type hello"
python skydive.py --text           # type commands, it still talks back
python skydive.py --backend gemini # cloud model
python agent.py --backend local "open Chrome and search for IIT Patna"   # one typed goal
```

Hindi works too: "Skydive, YouTube pe Arijit Singh ke gaane chalao" — Whisper translates it to English for the vision model. Say "exit" or "band karo" to quit.

Tips:
- Keep the terminal small and in a corner so the model can see the screen.
- `setx OLLAMA_KEEP_ALIVE 30m` keeps the model in VRAM between commands (no 15 s reload).
- Mic triggers on fan noise? `setx SKY_MIC_FACTOR 4`. Misses your voice? Lower it to 2.
- Short on VRAM: `--cpu-whisper` or `--whisper base`.

### Local model notes

First local test on an RTX 4050 (6 GB): Qwen3-VL 4B uses 3.6 GB VRAM, 100% on GPU, **~3.7 s per step** after a one-time load, and taskbar clicks landed on target. Whisper small (int8) adds ~0.5 GB.

```powershell
python skydive.py --model ahmadwaqar/mai-ui:2b   # GUI-specialised 2B, experimental
```

If `ollama pull` stalls at 0% (some campus/hostel networks kill its 16 parallel connections), use the single-connection, resumable fallback:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\pull_model.ps1 -Name qwen3-vl -Tag 4b-instruct
```

Works with any OpenAI-compatible server (Ollama, LM Studio, llama.cpp): change `LOCAL_URL` in `agent.py`.

## Benchmark

`scripts/bench.py` runs fixed tasks on the real desktop, checks success itself (window titles / UI Automation, never the model's own "done"), and closes what it opened.

Qwen3-VL 4B (Ollama, RTX 4050 6 GB), Dec 2026:

| task | all features | baseline (no skills, planner, marks) |
|---|---|---|
| open notepad and type hello from skydive | PASS 26 s | PASS 22 s |
| open calculator and calculate 12 times 7 | PASS 51 s | FAIL (wrong order, stuck) |
| open Chrome and search for IIT Patna | PASS 3 s | not run |
| play lofi music on youtube | PASS 12–75 s (network) | (earlier: FAIL, clicked Shorts) |
| open file explorer and go to the Downloads folder | PASS 30 s | PASS 33 s |
| what time is it? | PASS 4 s | not run |

The baseline already includes the verifier, repeat guard and focus fixes; before those, Notepad and Calculator both failed. One run each so far: run `--repeat 3` for real numbers.

```powershell
python scripts\bench.py                                   # all tasks
python scripts\bench.py --only calc --repeat 3
python scripts\bench.py --no-skills --no-plan --no-marks  # ablation
python scripts\bench.py --backend gemini                  # compare
```

### Comparing models

Every run is logged to `logs/runs.jsonl`. Use `--rate` (skydive.py) or answer the y/n prompt (agent.py) to record if it really worked, then:

```powershell
python scripts\compare.py                 # success rate, "said done" vs real success, s/step
python scripts\compare.py --goal "IIT Patna"
python tests\test_parsing.py              # offline tests, no screen or model needed
```

## Roadmap

- [x] **v0:** typed goal -> screenshot -> Gemini -> click/type. Prove the loop works.
- [x] **v1:** switchable backend (`gemini` | `local`) + Qwen3-VL 4B via Ollama on an RTX 4050. *(comparison table in progress)*
- [x] **v2:** voice in (faster-whisper on GPU, wake word, Hinglish), voice out (Windows TTS), voice confirmation for risky actions.
- [x] **v3 (reliability):** UI Automation grounding, fast-path skills, planner, verifier, stuck guard, benchmark.
- [ ] **v4:** speed (execute plan steps that map 1:1 to an element without asking the model again), listen for "stop" while working, more skills (WhatsApp message, volume, screenshots), fine-tune on logged runs.

Goal: a few tasks done reliably > a demo that tries everything.

## Known issues

- The 4B local model is still weak at long tasks in unfamiliar apps: the verifier and stuck guard make it fail safely, not succeed. Gemini is the fallback for hard tasks.
- ~5 s per model call, so a 5-click task takes ~50 s. Fast-path commands take 3–12 s.
- Laptop mics with echo cancellation can't hear the laptop's own speaker, so the voice path can't be self-tested by playing audio; test it by talking.
- Win11 Notepad keeps closed unsaved tabs in its session; benchmark runs may leave "hello from skydive" in a restored tab.
- Gemini free tier sometimes returns 503 (overloaded); the agent retries with backoff.
- Wake-word detection runs Whisper on every utterance; fine on GPU, laggy on CPU.
- While the agent is working it isn't listening; use Esc to stop it.
