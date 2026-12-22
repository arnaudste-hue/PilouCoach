# PilouCoach — Documentation de reprise

Dernière mise à jour : **2026-12-22**

## 1. Architecture actuelle

```text
C:\temp\PilouCoach\
├── PROJECT_BRIEF.md               # Vision initiale (0 token déterministe, solo)
├── HANDOFF.md                     # Ce document (état réel + commandes de reprise)
├── pilou.simc                     # Profil SimC
├── _test_out.json                 # Rapport json2 SimC de référence (Patchwerk, 1 cible)
├── addon\PilouCoach\              # Addon WoW Retail (/pc)
│   ├── PilouCoach.toc
│   ├── Core.lua                   # Mini-UI, FR/EN (/pc lang), /pc log, /pc scan, debrief, locale/instanceType
│   ├── BagOverlay.lua             # Overlay sacs
│   └── Data.lua                   # Généré atomiquement par Python (deltas SimC + lastPull + debrief)
├── daemon\
│   ├── config.json                # Config centralisée (partagée Python + Rust UI)
│   ├── log_parser.py              # Parseur WoWCombatLog*.txt (ACL v22)
│   ├── simc_runner.py             # Wrapper simc.exe (max 15 profilesets, cache SHA-256)
│   ├── pull_coach.py              # Analyse locale 0 token + payload JSON compact LLM
│   ├── llm_coach.py               # Client OpenAI-compatible (Gemini / OpenAI / llama.cpp) + cache + export prompt MD
│   ├── watch_coach.py             # Watchdog + --analyze-pulls + --reprocess-latest/--reprocess-log
│   ├── simc_cache.json            # Cache SimC (créé dès exécution SimC)
│   └── llm_coach_cache.json       # Cache SHA-256 des réponses LLM
├── history\
│   ├── last_pull.json             # Dernier pull complet
│   ├── pulls.jsonl                # Historique append-only (dédoublonné lors du retraitement)
│   ├── gemini_analysis.json       # Bundle compact + réponse LLM pour l'UI et Gemini
│   └── ai_prompts\                # Prompts autonomes prêts à copier-coller (Poteau_*.md, MM+_*.md, Raid_*.md)
├── ui-rust\                       # Fenêtre de contrôle minimale du daemon (eframe/egui, 0 Web/Electron)
│   ├── Cargo.toml
│   ├── src\main.rs                # Fenêtre 460×380 ("PilouCoach — Contrôle")
│   ├── src\models.rs              # État minimal (last_pull, data_lua.mode, warnings)
│   ├── src\loader.rs              # Polling 2s + HealthChecks + config.json (incluant web_url)
│   ├── src\app.rs                 # Daemon embarqué, journal repliable, Réanalyser, DashWeb, ai_prompts
│   └── target\release\piloucoach-ui.exe
```

Dépôt compagnon :
```text
C:\temp\PilouCoachWeb\             # Service web & API Node.js/Express + React/Vite/TS (commit c5cb98f)
├── server.ts                      # Express (port 3000) : /api/health, /api/coach (v5), proxys Wowhead/icônes
├── docs\SERVICE_API.md            # Spécification des endpoints et schémas JSON
└── src\                           # UI bilingue FR/EN, parseur ACL v22 navigateur, SpellIcon, exports Data.lua/config.json
```

## 2. Ce qui fonctionne déjà

- **Daemon Python (`watch_coach.py`)** :
  - Sortie forcée en UTF-8 (`sys.stdout`/`stderr.reconfigure`) — plus de crash sur `Piloufä`.
  - Suivi streaming du dernier `WoWCombatLog-*.txt` + changement `SavedVariables`.
  - Conserve `--simc-max-profilesets 15` et `daemon\simc_cache.json`.
  - Rapport de cache SimC affiché après exécution (`sim_cached`, `sim_computed`, `profilesets_skipped`).
  - Retraitement complet dédoublonné : `--reprocess-latest` et `--reprocess-log <fichier>`.
- **Parseur (`log_parser.py`)** :
  - Compteurs joueur : `casts_start`, `casts_success`, `casts_failed`, `queue_fail`, `casts_failed_actionable`, `failed_categories`, `casts_canceled`, `interrupts`.
  - Bruit spell-queueing séparé (EN/FR, incluant `"récupération incomplète"`).
  - Vrais temps morts joueur (`gaps > 1.6s`) calculés **uniquement entre fin de cast et début du suivant** (hardcasts/canalisations, pré-pull et queue de fin exclus).
  - Distribution `by_phase` (`debut`/`milieu`/`fin`) + top 5 horodaté (`at_s`, `gap_s`, `from`, `to`).
- **Analyse & Coaching (`pull_coach.py`, `llm_coach.py`)** :
  - Filtrage des 5 dernières secondes et des déplacements/utilitaires non offensifs (ex. `Fusées de saut`).
  - Exclusion totale de `SPELL_CAST_FAILED` (`queue_fail`, `no_resource`, `cooldown`, `target_range`, `other`) du payload envoyé au LLM.
  - Contexte envoyé au LLM : `pull_type` (`Poteau`/`MM+`/`Raid`), `target`, `scenario_hint` (`aoe`/`st`), `reference` SimC (`fight_style`, `desired_targets`, `simc_version`, `casts_per_min`, `top_actions`).
  - `PROMPT_VERSION = 4` : interdit d'inventer des erreurs de spell-queue et interdit de conseiller d'arrêter un sort AoE face à une sim monocible.
  - Routage auto LLM : `PILOU_LLM_ENDPOINT` (local `llama.cpp`) > `PILOU_LLM_API_KEY` / `OPENAI_API_KEY` > `GEMINI_API_KEY` (`gemini-3.5-flash-lite` par défaut).
  - Timeout court `15s`, 1 seul retry sur `429`/`503`.
  - Sauvegarde auto d'un fichier Markdown autonome par pull dans `history\ai_prompts\` (`Poteau_*.md`, `MM+_*.md`, `Raid_*.md`).
- **Fenêtre desktop Rust (`piloucoach-ui.exe` — *PilouCoach — Contrôle*)** :
  - Refactorée en **fenêtre minimale de contrôle du daemon** (`460×380`, thème sombre haut contraste, `i18n.rs` supprimé).
  - **Embarque le daemon** (`python -u watch_coach.py --coach`, `CREATE_NO_WINDOW`, `PYTHONUTF8=1`, arrêt propre à la fermeture) avec bouton `Daemon ON/OFF`.
  - Affiche les vérifications d'état (`HealthChecks`), le dernier pull (`last_pull`), le mode `Data.lua` et un panneau **Journal** repliable (`[UI]`, `[Daemon]`, `[Err]`).
  - Actions rapides : **`Réanalyser`** (`--analyze-pulls --coach`), ouverture **DashWeb** via `web_url` (`config.json` / `config.example.json`), et ouverture du dossier `history\ai_prompts\`.
- **Service Web compagnon (`C:\temp\PilouCoachWeb`, commit `c5cb98f`)** :
  - Stack Express + React/Vite/TypeScript (`server.ts`, port `3000`), `GEMINI_API_KEY` strictement côté serveur.
  - **`PROMPT_VERSION = 5`** sur `POST /api/coach` (`@google/genai`, cache SHA-256 `v5|lang|model|payload`, modèles `gemini-3.5-flash-lite` / `gemini-helium`) avec analyse JSON enrichie : `resume_executif`, `diagnostic_rotation`, `temps_morts_execution`, `analyse_sorts` (verdict + écart CPM + conseil sort par sort) et `plan_prochain_pull` (3 priorités avec gain attendu).
  - Proxys sécurisés **Wowhead Retail** & icônes Blizzard (`GET /api/spell/:spellId?lang=fr|en`, `GET /api/spell-icon/:icon`) avec cache mémoire serveur, utilisés par `src/components/SpellIcon.tsx`.
  - Parseur ACL v22 navigateur, détection des écarts AoE vs monocible, exports Markdown / `Data.lua` / `config.json`.
- **Addon WoW (`addon\PilouCoach\Core.lua`)** :
  - Multilangue FR/EN auto (`GetLocale()`) + `/pc lang fr|en|auto`.
  - 4e ligne affichant `PilouCoachData.debrief` (synchro `Data.lua`).
  - Stocke `locale`, `instanceType`, `difficultyID` dans `PilouCoachCharDB`.
  - Commandes : `/pc ui` | `/pc log` | `/pc strat <nom>` | `/pc scan` | `/pc lang fr|en|auto`.

## 3. Commandes utiles

### Lancer l'app desktop (avec daemon embarqué)
```powershell
C:\temp\PilouCoach\ui-rust\target\release\piloucoach-ui.exe
```

### Daemon / analyse CLI (sans UI)
```powershell
# Analyse live + coaching Gemini
python C:\temp\PilouCoach\daemon\watch_coach.py --coach

# Mode strict 0 token
python C:\temp\PilouCoach\daemon\watch_coach.py

# Analyser le dernier pull / tous les pulls
python C:\temp\PilouCoach\daemon\watch_coach.py --analyze-pulls --coach
python C:\temp\PilouCoach\daemon\watch_coach.py --analyze-pulls --all-pulls --json

# Retraiter un log complet (dédoublonné)
python C:\temp\PilouCoach\daemon\watch_coach.py --reprocess-latest --coach
python C:\temp\PilouCoach\daemon\watch_coach.py --reprocess-log "C:\Apps\World of Warcraft\_retail_\Logs\WoWCombatLog-122126_213827.txt" --coach

# Rejouer un bundle gemini_analysis.json
python C:\temp\PilouCoach\daemon\llm_coach.py --input-file C:\temp\PilouCoach\history\gemini_analysis.json
```

### Recompiler le dashboard Rust (MSVC BuildTools requis dans PATH)
```powershell
cmd /c '"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat" && "%USERPROFILE%\.cargo\bin\cargo.exe" build --release --manifest-path "C:\temp\PilouCoach\ui-rust\Cargo.toml"'
```

### Variables d'environnement LLM (optionnelles)
- `GEMINI_API_KEY` (défaut actuel : `gemini-3.5-flash-lite`)
- `PILOU_LLM_MODEL` (ex: `gemini-flash-lite-latest`, `gemini-3.8-flash`)
- `PILOU_LLM_ENDPOINT` (ex: `http://127.0.0.1:8080` pour `llama.cpp` / Ollama / LM Studio)
- `PILOU_LLM_API_KEY` ou `OPENAI_API_KEY`

## 4. Points d'attention & pistes pour la suite

1. **Référence SimC AoE vs Monocible** : `_test_out.json` est actuellement en `fight_style=Patchwerk | desired_targets=1`. Générer un second rapport SimC AoE (ex. `_test_out_aoe.json` avec `desired_targets=5`) et sélectionner automatiquement la bonne référence selon `scenario_hint`.
2. **Configurer `simc_exe` et `profile`** dans `daemon\config.json` pour activer `mode = "simc"` au lieu de `passthrough` et peupler `daemon\simc_cache.json`.
3. **Synchronisation addon** : vérifier que `Interface\AddOns\PilouCoach\` pointe (junction/copie) vers `C:\temp\PilouCoach\addon\PilouCoach\`, puis faire `/reload` après mise à jour de `Core.lua`.
4. **Détection `MM+` / `Raid`** : utiliser `instanceType` / `ENCOUNTER_START` / `CHALLENGE_MODE_START` pour tagger automatiquement les pulls `mm+` et `raid` (actuellement les pulls poteau sont bien taggés `Poteau`).
5. **Alignement `PilouCoach` ↔ `PilouCoachWeb`** :
   - Renseigner `web_url` dans `daemon\config.json` pour ouvrir directement `PilouCoachWeb` depuis `piloucoach-ui.exe`.
   - Décider si `daemon\llm_coach.py` reste en `PROMPT_VERSION = 4` ou est aligné sur le schéma structuré `PROMPT_VERSION = 5` de `PilouCoachWeb`.
   - Recompiler `piloucoach-ui.exe` (`cargo build --release`) après toute modification de `ui-rust\`.
