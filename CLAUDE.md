# mini-skydive — project context

## What this is
A free, scrappy clone of OpenAI's Skydive (Dec 2026): a voice-controlled agent that sees the screen and operates the computer. Built by Rishu (IIT Patna, aiming for AI engineering) as a learning + GitHub portfolio project.

## Machine
- Windows laptop, RTX 4050 (~6 GB VRAM)
- Run the agent in regular Windows Python, NOT WSL (WSL can't see or click the Windows desktop)

## Architecture
Loop: screenshot (mss) -> vision model decides one action as JSON -> pyautogui executes -> repeat.
- Model returns coordinates normalized 0–1000, converted to screen pixels
- Actions: open (URL/app), click, double_click, right_click, scroll, type, key, wait, done
- "done" is checked by a verifier call; questions about the screen skip the loop (answer())
- skills.py fast paths (open/search/YouTube) run before the model; planner call before the loop
- ui.py: UI Automation elements drawn as numbered boxes (Set-of-Mark); model may answer {"element": N}
- Focus: new windows found via EnumWindows diff, raised with AttachThreadInput (never tap Alt: Notepad menu mode)
- scripts/bench.py = real-desktop benchmark with automatic success checks; run it after agent changes
- Safety: Esc stops (global), pyautogui FAILSAFE, --confirm all|risky|none, MAX_STEPS limit
- Files: agent.py (loop + backends), voice.py (mic/Whisper/TTS), skydive.py (voice entry point), skills.py, ui.py,
  scripts/compare.py (model comparison from logs/runs.jsonl), tests/test_parsing.py (offline)

## Stack
- Main target: local open-weight model. Gemini free API is only a reference baseline for debugging.
- Make the model backend switchable (e.g. BACKEND = "gemini" | "local"), same prompt + JSON action format for both
- Local candidates: small Qwen-VL (~3B) or a small UI-TARS, quantized; 7B too tight for 6 GB VRAM. Check for newer GUI-agent models before picking.
- Serve local model with Ollama (OpenAI-compatible API on localhost)
- Expect ~5–15 s per step locally; keep screenshots small
- Debug rule: if a task works on Gemini but fails locally, it's the model, not the loop code
- Voice: faster-whisper on the GPU (CUDA DLLs from pip nvidia-cublas/cudnn wheels, added to DLL path in voice.py), task=translate so Hinglish -> English; TTS = Windows System.Speech via PowerShell

## Roadmap
- v0: typed goal -> screenshot -> Gemini -> click/type (agent.py exists) — prove the loop works
- v1: add switchable backend + local open-weight model via Ollama; compare against Gemini on the same tasks
- v2: voice input with faster-whisper — done (skydive.py)
- v3: reliability (grounding, skills, planner, verifier, bench) — done, 6/6 on bench with qwen3-vl:4b
- v4: speed — skip model calls for plan steps that map to an element, multi-action replies, fine-tune on own click data
- Goal: a few tasks done reliably > a demo that tries everything

## First test
"open Chrome and search for IIT Patna"

## How to work with Rishu
Talk like a senior/elder brother, casual, Hinglish fine. Critique his approach, give the better option if there is one, be honest about what's hard.
