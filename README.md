# mini-skydive

Voice-controlled computer agent, built step by step. v0 = typed command.

## Setup (Windows PowerShell, not WSL)

```powershell
mkdir mini-skydive; cd mini-skydive
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
$env:GEMINI_API_KEY="paste-your-key-from-aistudio.google.com"
python agent.py
```

First test goal: `open Chrome and search for IIT Patna`

Abort anytime: move the mouse hard into a screen corner.

## Roadmap
- v0: typed goal -> screenshot -> Gemini -> click/type (this)
- v1: add voice input with Whisper (faster-whisper, runs on the RTX 4050)
- v2: speed — smaller screenshots, multi-action replies
- v3: swap Gemini for a local open-weight model (UI-TARS / Qwen-VL, small + quantized)
