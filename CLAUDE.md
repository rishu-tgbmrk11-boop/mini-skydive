# mini-skydive — project context

## What this is
A free, scrappy clone of OpenAI's Skydive (Dec 2026): a voice-controlled agent that sees the screen and operates the computer. Built by Rishu (IIT Patna, aiming for AI engineering) as a learning + GitHub portfolio project.

## Machine
- Windows laptop, RTX 4050 (~6 GB VRAM)
- Run the agent in regular Windows Python, NOT WSL (WSL can't see or click the Windows desktop)

## Architecture
Loop: screenshot (mss) -> vision model decides one action as JSON -> pyautogui executes -> repeat.
- Model returns coordinates normalized 0–1000, converted to screen pixels
- Actions: click, type, key, wait, done
- Safety: pyautogui FAILSAFE (mouse to corner aborts), Enter-to-confirm each action, MAX_STEPS limit

## Stack
- Main target: local open-weight model. Gemini free API is only a reference baseline for debugging.
- Make the model backend switchable (e.g. BACKEND = "gemini" | "local"), same prompt + JSON action format for both
- Local candidates: small Qwen-VL (~3B) or a small UI-TARS, quantized; 7B too tight for 6 GB VRAM. Check for newer GUI-agent models before picking.
- Serve local model with Ollama (OpenAI-compatible API on localhost)
- Expect ~5–15 s per step locally; keep screenshots small
- Debug rule: if a task works on Gemini but fails locally, it's the model, not the loop code
- Voice: faster-whisper on the GPU

## Roadmap
- v0: typed goal -> screenshot -> Gemini -> click/type (agent.py exists) — prove the loop works
- v1: add switchable backend + local open-weight model via Ollama; compare against Gemini on the same tasks
- v2: voice input with faster-whisper
- v3: speed — smaller screenshots, multi-action replies, maybe fine-tune the local model on own click data
- Goal: a few tasks done reliably > a demo that tries everything

## First test
"open Chrome and search for IIT Patna"

## How to work with Rishu
Talk like a senior/elder brother, casual, Hinglish fine. Critique his approach, give the better option if there is one, be honest about what's hard.
