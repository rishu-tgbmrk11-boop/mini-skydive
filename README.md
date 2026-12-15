# mini-skydive

A scrappy, free, voice-controlled computer agent: it looks at your screen, decides what to do, and moves the mouse and keyboard for you. Built step by step as a learning project.

**Status: v0 works.** A typed goal like `open Chrome and search for IIT Patna` gets done end to end with Gemini as the model.

## How it works

```
goal -> screenshot (mss) -> vision model picks ONE action as JSON -> pyautogui does it -> repeat
```

- The model returns click coordinates normalized to 0–1000, which get mapped to real screen pixels.
- Actions: `click`, `type`, `key`, `wait`, `done`
- Safety: every action waits for you to press Enter, a `MAX_STEPS` limit, and pyautogui's failsafe (slam the mouse into a screen corner to abort).

Example run:

```
[1] {'action': 'click', 'x': 602, 'y': 974, 'why': 'Click on Chrome icon on the taskbar'}  (8.3s)
...
[3] {'action': 'type', 'text': 'IIT Patna\n', 'why': 'Search for IIT Patna in Google'}  (5.5s)
...
[6] {'action': 'done', 'why': '...'}
```

## Setup (Windows PowerShell, not WSL)

WSL can't see or click the Windows desktop, so use regular Windows Python.

```powershell
git clone https://github.com/rishu-tgbmrk11-boop/mini-skydive.git
cd mini-skydive
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
setx GEMINI_API_KEY "your-key-from-aistudio.google.com"   # then open a new terminal
python agent.py
```

Keep the terminal small and in a corner so the model can see the screen.

### Local model (no API, runs on your GPU)

Install [Ollama](https://ollama.com), then:

```powershell
ollama pull qwen3-vl:4b-instruct          # ~3.3 GB, fits a 6 GB GPU
python agent.py --backend local
python agent.py --backend local --model ahmadwaqar/mai-ui:2b   # GUI-specialised 2B, experimental
```

If `ollama pull` stalls at 0% (some campus/hostel networks kill its 16 parallel connections), use the single-connection, resumable fallback:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\pull_model.ps1 -Name qwen3-vl -Tag 4b-instruct
```

First local test on an RTX 4050 (6 GB): the model uses 3.6 GB VRAM, 100% on GPU, **~3.7 s per step** after a one-time load, and its taskbar clicks (Start button, Chrome icon) landed on target.

Works with any OpenAI-compatible server (Ollama, LM Studio, llama.cpp): change `LOCAL_URL` in `agent.py`.
Each run is logged to `logs/runs.jsonl` (backend, goal, success, step times) for comparing models.

## Roadmap

- [x] **v0:** typed goal -> screenshot -> Gemini -> click/type. Prove the loop works.
- [ ] **v1:** switchable backend (`gemini` | `local`) + a small open-weight vision model via Ollama on an RTX 4050 (6 GB). Compare both on the same tasks. *(backend switch done; comparison in progress)*
- [ ] **v2:** voice input with faster-whisper on the GPU.
- [ ] **v3:** speed: smaller screenshots, multi-action replies, maybe fine-tune the local model on my own click data.

Goal: a few tasks done reliably > a demo that tries everything.

## Known issues

- Gemini free tier sometimes returns 503 (overloaded); the agent retries with backoff.
- It could overshoot the goal (opened a result after searching). The prompt now says to stop as soon as the goal is met; not yet re-tested.
- ~4–8 s per step on Gemini Flash-Lite.
