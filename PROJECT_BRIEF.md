# Project Brief — PilouCoach

## 1. Objectif & philosophie
Construire un système personnel d'optimisation et de coaching pour **World of Warcraft (Retail)** — personnage principal **Pilou** — combinant un micro-addon Lua local (`PilouCoach`) et un démon Python asynchrone couplé à **SimulationCraft CLI** et **Gemini CLI** (modèle rapide type Flash / Helium).

* **Règle d'or ToS / Anti-cheat** : zéro lecture mémoire, zéro injection DirectX, zéro automatisation clavier/souris. Communication exclusivement via fichiers texte (`WoWCombatLog.txt`, `SavedVariables/PilouCoach.lua`, `Data.lua`).
* **Règle d'or Quota** : tout le travail déterministe (parsing, agrégation, `simc.exe`) tourne en local à **0 token**. La CLI `gemini -p` n'est appelée qu'une fois par événement (post-pull ou fin de clé) avec un résumé JSON compact (~500 à 900 tokens max), sans API facturée au token ni boucle d'agent lourde.
* **Déploiement solo** : aucun autre joueur du raid n'a besoin d'installer d'addon.

## 2. Configuration joueur
* **Pseudo en jeu** : `Pilou`
* **Addon** : `PilouCoach` (commande slash `/pc`)
* **Fichiers WoW** :
  * Combat log : `World of Warcraft/_retail_/Logs/WoWCombatLog.txt` (option *Advanced Combat Logging* activée)
  * SavedVariables : `World of Warcraft/_retail_/WTF/Account/<COMPTE>/SavedVariables/PilouCoach.lua`
  * Addon : `World of Warcraft/_retail_/Interface/AddOns/PilouCoach/`

## 3. Architecture cible

```text
pilou-coach/
├── PROJECT_BRIEF.md
├── addon/PilouCoach/           # À copier ou lier (symlink/junction) dans Interface/AddOns/PilouCoach/
│   ├── PilouCoach.toc
│   ├── Core.lua                # Scan sacs, tag strat (/pc strat), auto-log poteau, tooltip loot
│   └── Data.lua                # Généré par Python (deltas SimC + 3 lignes de débrief)
├── daemon/
│   ├── watch_coach.py          # Watchdog multi-modes (Poteau, MM+, Raid, Loot)
│   ├── log_parser.py           # Extracteurs déterministes WoWCombatLog.txt -> JSON compact
│   ├── simc_runner.py          # Wrapper simc.exe CLI (json2) -> génération Data.lua
│   └── cli_coach.py            # Appel headless `gemini -m ... -p` (fallback llama.cpp optionnel)
├── strats/                     # Mémoire par boss (<encounterID>.json : spells critiques, CDs clés)
├── history/                    # Historique des pulls de la soirée (history.json)
└── skills/wow-apl-audit/       # SKILL.md réservé aux sessions d'optimisation APL à la demande