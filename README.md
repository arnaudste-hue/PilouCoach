# PilouCoach

AI Coach for **World of Warcraft (Retail)** combining:

- **WoW Addon (`addon/PilouCoach/`)**: Lightweight Lua addon (`/pc`) for bag scanning, strategy tags, and displaying SimulationCraft deltas and debrief lines.
- **Python Daemon (`daemon/`)**: Watches `WoWCombatLog*.txt` and `SavedVariables`, runs deterministic parsing and SimulationCraft CLI (`simc.exe`) locally, and optionally requests concise coaching feedback via an OpenAI-compatible or Gemini endpoint.
- **Desktop UI (`ui-rust/`)**: Native Rust desktop dashboard built with `eframe`/`egui` (FR/EN, live daemon logs, spell comparison table, pull history, config editor).

## Setup

1. Copy `daemon/config.example.json` to `daemon/config.json` and update the local paths (WoW directory, `SavedVariables` path, `simc.exe`, and your `.simc` profile).
2. Link or copy `addon/PilouCoach/` into `World of Warcraft/_retail_/Interface/AddOns/PilouCoach/`.
3. Optional LLM coaching environment variables (never commit API keys):
   - `GEMINI_API_KEY`
   - `PILOU_LLM_API_KEY` or `OPENAI_API_KEY`
   - `PILOU_LLM_ENDPOINT` (e.g. `http://127.0.0.1:8080` for local `llama.cpp` / Ollama / LM Studio)
   - `PILOU_LLM_MODEL`

## Usage

### Run the daemon
```powershell
# Strict 0-token local mode
python daemon/watch_coach.py

# With LLM coaching enabled
python daemon/watch_coach.py --coach

# Reprocess the latest combat log
python daemon/watch_coach.py --reprocess-latest --coach
```

### Build the desktop UI
```powershell
cargo build --release --manifest-path ui-rust/Cargo.toml
```

See [HANDOFF.md](HANDOFF.md) and [PROJECT_BRIEF.md](PROJECT_BRIEF.md) for architecture details and commands.

## Privacy & ToS

- Communicates exclusively via local text files (`WoWCombatLog*.txt`, `SavedVariables`, `Data.lua`) — no memory reading, injection, or input automation.
- Local config (`daemon/config.json`), caches, combat history (`history/`), `.simc` profiles, and generated `Data.lua` are excluded via `.gitignore`.
