from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PULLS_HISTORY = PROJECT_ROOT / "history" / "pulls.jsonl"
DEFAULT_DATA_LUA = PROJECT_ROOT / "addon" / "PilouCoach" / "Data.lua"
DEFAULT_CACHE_PATH = Path(__file__).resolve().parent / "simc_cache.json"
DEFAULT_REF_CACHE_PATH = Path(__file__).resolve().parent / "simc_ref_cache.json"
DEFAULT_SIMC_JSON = PROJECT_ROOT / "_test_out.json"
DEFAULT_SIMC_JSON_AOE = PROJECT_ROOT / "_test_out_aoe.json"
DEFAULT_AI_PROMPTS_DIR = PROJECT_ROOT / "history" / "ai_prompts"

AOE_TARGET_KEYWORDS = ("zone", "aoe", "multi", "pack", "group")
CLEAVE_TARGET_KEYWORDS = ("cleave",)

KNOWN_PET_SUMMON_IDS: frozenset[int] = frozenset({
    688,
    104317,
    279910,
    193331,
    193332,
    455465,
    428565,
    428571,
    434400,
    1276283,
    1276182,
    1282502,
    1282501,
})

KNOWN_PASSIVE_PROC_IDS: frozenset[int] = frozenset({
    1309535,
    1310209,
})

_PET_ACTION_NAME_TOKENS = (
    "wild_imp",
    "wild imp",
    "_summon",
    "summon_gloomhound",
    "summon_mother_of_chaos",
    "summon_overlord",
    "summon_pit_lord",
    "dominion_of_argus_",
    "dominion of argus:",
    "felguard:",
    "wrathguard:",
)

_PASSIVE_PROC_NAME_TOKENS = (
    "isolated_implosion",
    "isolated implosion",
    "void_eruption",
    "void eruption",
    "auto_attack",
    "melee",
)


def classify_action_kind(
    internal_name: str,
    spell_name: str,
    spell_id: int | None,
    total_execute_time: float | None = None,
) -> str:
    """Classify a SimC action as cast_actif, pet_action, or proc_passif."""
    if total_execute_time is not None and total_execute_time > 0.0:
        return "cast_actif"
    low_int = (internal_name or "").strip().lower()
    low_sp = (spell_name or "").strip().lower()
    if spell_id in KNOWN_PET_SUMMON_IDS:
        return "pet_action"
    if spell_id in KNOWN_PASSIVE_PROC_IDS:
        return "proc_passif"
    if any(tok in low_int or tok in low_sp for tok in _PET_ACTION_NAME_TOKENS):
        return "pet_action"
    if low_int in ("imp", "felguard", "voidwalker", "felhunter", "succubus"):
        return "pet_action"
    if any(tok in low_int or tok in low_sp for tok in _PASSIVE_PROC_NAME_TOKENS):
        return "proc_passif"
    if total_execute_time is not None and total_execute_time <= 0.0:
        return "proc_passif"
    return "cast_actif"


def format_pull_type_title(mode: str) -> str:
    """Return canonical display/file title: Poteau, MM+ or Raid."""
    m = (mode or "").strip().lower()
    if m in {"mm+", "m+", "mythic+", "mythic_plus", "dungeon", "donjon", "key"}:
        return "MM+"
    if m in {"raid", "boss", "encounter"}:
        return "Raid"
    return "Poteau"


def infer_desired_targets(
    scenario_hint: str = "st",
    target: str = "",
    target_breakdown: list[dict[str, object]] | None = None,
) -> int:
    """Detect real target count from target_breakdown or target name/scenario."""
    if isinstance(target_breakdown, list) and target_breakdown:
        meaningful = [
            t
            for t in target_breakdown
            if isinstance(t, dict)
            and float(t.get("damage", 0) or 0) > 0
            and (t.get("pct") is None or float(t.get("pct", 0) or 0) >= 2.0)
        ]
        if len(meaningful) >= 2:
            return min(len(meaningful), 20)
        if len(meaningful) == 1:
            low_t = (target or "").strip().lower()
            if any(kw in low_t for kw in AOE_TARGET_KEYWORDS):
                return 5
            if any(kw in low_t for kw in CLEAVE_TARGET_KEYWORDS):
                return 2
            return 1
    low = (scenario_hint or "").strip().lower()
    low_t = (target or "").strip().lower()
    if low == "aoe" or any(kw in low_t for kw in AOE_TARGET_KEYWORDS):
        return 5
    if low == "cleave" or any(kw in low_t for kw in CLEAVE_TARGET_KEYWORDS):
        return 2
    return 1


def infer_scenario_hint(
    target: str,
    target_breakdown: list[dict[str, object]] | None = None,
) -> str:
    lower = (target or "").strip().lower()
    if isinstance(target_breakdown, list) and target_breakdown:
        meaningful = [
            t
            for t in target_breakdown
            if isinstance(t, dict)
            and float(t.get("damage", 0) or 0) > 0
            and (t.get("pct") is None or float(t.get("pct", 0) or 0) >= 2.0)
        ]
        if len(meaningful) >= 4:
            return "aoe"
        if 2 <= len(meaningful) <= 3:
            if any(kw in lower for kw in AOE_TARGET_KEYWORDS):
                return "aoe"
            return "cleave"
    if not lower:
        return "unknown"
    if any(kw in lower for kw in CLEAVE_TARGET_KEYWORDS):
        return "cleave"
    if any(kw in lower for kw in AOE_TARGET_KEYWORDS):
        return "aoe"
    return "st"

MIN_REPRESENTATIVE_DURATION_S = 20.0
END_OF_PULL_EXCLUDE_S = 5.0
NON_OFFENSIVE_GAP_KEYWORDS = (
    "fusée",
    "fusées",
    "rocket",
    "jump",
    "saut",
    "mount",
    "monture",
    "hearth",
    "pierre de foyer",
    "bandag",
    "drink",
    "boisson",
    "food",
    "nourriture",
)
ITEM_LINE_RE = re.compile(
    r"\[\s*(\d+)\s*\]\s*=\s*\{\s*ilvl\s*=\s*(\d+)\s*,\s*simulated\s*=\s*(true|false)\s*,\s*deltaPct\s*=\s*(nil|-?\d+(?:\.\d+)?)\s*\}"
)
META_MODE_RE = re.compile(r'meta\s*=\s*\{[^}]*mode\s*=\s*"([^"]*)"', re.S)
META_BASE_DPS_RE = re.compile(r"meta\s*=\s*\{[^}]*baseDps\s*=\s*(\d+(?:\.\d+)?)", re.S)


def _fmt_num(value: float) -> str:
    return f"{value:,.0f}".replace(",", " ")


def load_pulls_jsonl(pulls_path: Path) -> list[dict[str, object]]:
    """Load valid pull records from pulls.jsonl."""
    if not pulls_path.exists():
        return []
    pulls: list[dict[str, object]] = []
    for raw_line in pulls_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            pulls.append(obj)
    return pulls


def parse_data_lua(data_lua_path: Path | None) -> dict[str, object]:
    """Extract meta and items entries from addon/PilouCoach/Data.lua."""
    if not data_lua_path or not data_lua_path.exists():
        return {"mode": "missing", "baseDps": None, "items": {}}
    text = data_lua_path.read_text(encoding="utf-8-sig", errors="ignore")

    mode_match = META_MODE_RE.search(text)
    mode = mode_match.group(1) if mode_match else "unknown"

    base_dps_match = META_BASE_DPS_RE.search(text)
    base_dps = float(base_dps_match.group(1)) if base_dps_match else None

    items: dict[int, dict[str, object]] = {}
    for item_id_s, ilvl_s, sim_s, delta_s in ITEM_LINE_RE.findall(text):
        simulated = sim_s == "true"
        delta_pct = float(delta_s) if (simulated and delta_s != "nil") else None
        items[int(item_id_s)] = {
            "ilvl": int(ilvl_s),
            "simulated": simulated,
            "deltaPct": delta_pct,
        }

    return {"mode": mode, "baseDps": base_dps, "items": items}


def find_reference_pull(
    pulls: list[dict[str, object]],
    current_index: int,
    min_ref_duration_s: float = MIN_REPRESENTATIVE_DURATION_S,
) -> tuple[dict[str, object] | None, str]:
    """Find best comparison pull excluding the current one."""
    if not pulls or current_index < 0 or current_index >= len(pulls):
        return None, "none"

    current = pulls[current_index]
    mode = str(current.get("mode", ""))
    target = str(current.get("target", ""))

    others = [p for idx, p in enumerate(pulls) if idx != current_index]
    if not others:
        return None, "none"

    same_target = [
        p for p in others if str(p.get("mode", "")) == mode and str(p.get("target", "")) == target
    ]
    same_target_rep = [
        p for p in same_target if float(p.get("duration_s", 0.0) or 0.0) >= min_ref_duration_s
    ]

    if same_target_rep:
        best = max(same_target_rep, key=lambda p: float(p.get("dps", 0.0) or 0.0))
        return best, "meilleur pull représentatif (même cible)"
    if same_target:
        best = max(same_target, key=lambda p: float(p.get("dps", 0.0) or 0.0))
        return best, "meilleur pull (même cible)"
    best = max(others, key=lambda p: float(p.get("dps", 0.0) or 0.0))
    return best, "meilleur pull (toutes cibles)"


def extract_relevant_items(
    data_lua: dict[str, object],
    max_upgrades: int = 3,
) -> dict[str, object]:
    raw_items = data_lua.get("items", {})
    items: dict[int, dict[str, object]] = raw_items if isinstance(raw_items, dict) else {}

    simulated_with_delta: list[tuple[int, int, float]] = []
    unsimulated: list[int] = []
    for item_id, entry in items.items():
        if not isinstance(entry, dict):
            continue
        ilvl = int(entry.get("ilvl", 0) or 0)
        simulated = bool(entry.get("simulated", False))
        delta = entry.get("deltaPct")
        if simulated and isinstance(delta, (int, float)):
            simulated_with_delta.append((int(item_id), ilvl, float(delta)))
        elif not simulated:
            unsimulated.append(int(item_id))

    simulated_with_delta.sort(key=lambda row: (-row[2], -row[1], row[0]))
    unsimulated.sort()

    upgrades = [
        {"id": iid, "ilvl": ilvl, "deltaPct": delta}
        for iid, ilvl, delta in simulated_with_delta
        if delta > 0.0
    ][:max_upgrades]

    best_simulated = None
    if simulated_with_delta:
        iid, ilvl, delta = simulated_with_delta[0]
        best_simulated = {"id": iid, "ilvl": ilvl, "deltaPct": delta}

    return {
        "total_items": len(items),
        "simulated_count": len(simulated_with_delta),
        "upgrades": upgrades,
        "best_simulated": best_simulated,
        "unsimulated_ids": unsimulated[:3],
        "unsimulated_count": len(unsimulated),
    }


def _pct_delta(value: float, reference: float) -> float | None:
    if reference <= 0.0:
        return None
    return round(((value - reference) / reference) * 100.0, 2)


def build_execution_tips(
    pull: dict[str, object],
    ref_pull: dict[str, object] | None,
    sim_dps: float | None,
    min_ref_duration_s: float = MIN_REPRESENTATIVE_DURATION_S,
) -> list[str]:
    """Generate top 2-3 class-agnostic execution coaching tips."""
    tips: list[str] = []

    duration = float(pull.get("duration_s", 0.0) or 0.0)
    dps = float(pull.get("dps", 0.0) or 0.0)
    hits = int(pull.get("hits", 0) or 0)
    gaps = int(pull.get("gcd_gaps_gt_1_6s", 0) or 0)
    max_gap = float(pull.get("max_gap_s", 0.0) or 0.0)

    is_short = duration < min_ref_duration_s
    gaps_per_min = (gaps / duration) * 60.0 if duration > 0.0 else 0.0
    hits_per_s = hits / duration if duration > 0.0 else 0.0

    # 1. Representativeness / pull duration
    if is_short:
        tips.append(
            f"Pull trop court ({duration:.1f}s) pour conclure : viser 60-90s afin de lisser l'opener et les CDs."
        )

    # 2. GCD downtime / ABC cadence
    if gaps > 0 and (gaps_per_min >= 6.0 or max_gap >= 2.5):
        ref_gap_note = ""
        if ref_pull is not None:
            ref_dur = float(ref_pull.get("duration_s", 0.0) or 0.0)
            ref_gaps = int(ref_pull.get("gcd_gaps_gt_1_6s", 0) or 0)
            if ref_dur > 0.0:
                ref_gpm = (ref_gaps / ref_dur) * 60.0
                if gaps_per_min > ref_gpm + 1.0:
                    ref_gap_note = f" (réf. {ref_gpm:.1f}/min)"
        tips.append(
            f"Réduire les temps morts GCD : {gaps} trou(s) >1.6s ({gaps_per_min:.1f}/min{ref_gap_note}, max {max_gap:.2f}s)."
        )
    elif not is_short and gaps_per_min < 3.0:
        tips.append(
            f"Bonne régularité GCD ({gaps} trou(s) >1.6s, {gaps_per_min:.1f}/min) : maintenir cet enchaînement."
        )

    # 3. Comparison vs SimC or reference pull
    if sim_dps is not None and sim_dps > 0.0 and not is_short:
        sim_pct = _pct_delta(dps, sim_dps)
        if sim_pct is not None and sim_pct <= -10.0:
            tips.append(
                f"Écart important vs sim ({sim_pct:+.1f}%) : vérifier l'alignement des CDs majeurs et la continuité des dégâts."
            )
        elif sim_pct is not None and sim_pct >= 10.0:
            tips.append(
                f"Au-dessus de la sim ({sim_pct:+.1f}%) : vérifier que le scénario cible (mono vs multi) correspond à la sim."
            )
        elif sim_pct is not None:
            tips.append(
                f"Proche de la sim ({sim_pct:+.1f}%) : chercher les petits gains de timing et de cible."
            )
    elif ref_pull is not None:
        ref_dps = float(ref_pull.get("dps", 0.0) or 0.0)
        ref_dur = float(ref_pull.get("duration_s", 0.0) or 0.0)
        ref_hits = int(ref_pull.get("hits", 0) or 0)
        ref_pct = _pct_delta(dps, ref_dps)
        if ref_pct is not None and ref_pct <= -10.0 and not is_short:
            tips.append(
                f"Retrait de {ref_pct:.1f}% vs réf. : comparer la cadence d'exécution et le rythme des CDs."
            )
        elif ref_pct is not None and ref_pct > 2.0 and not is_short:
            tips.append(
                f"Progression de +{ref_pct:.1f}% vs réf. : conserver cette séquence d'exécution sur le prochain pull."
            )
        if ref_dur > 0.0 and not is_short:
            ref_hps = ref_hits / ref_dur
            if ref_hps > 0.0 and hits_per_s < ref_hps * 0.85:
                tips.append(
                    f"Cadence d'impacts en baisse ({hits_per_s:.1f}/s vs {ref_hps:.1f}/s en réf.) : limiter les interruptions."
                )

    # 4. Fallback second tip when still sparse
    if len(tips) < 2 and ref_pull is None:
        tips.append("Enregistrer un second pull comparable (même cible, 60-90s) pour suivre la progression.")
    elif len(tips) < 2 and is_short:
        tips.append("Vérifier les temps morts (>1.6s) et le maintien des dégâts actifs sur un pull complet.")

    return tips[:3]


def load_simc_reference(simc_json_path: Path | None) -> dict[str, object] | None:
    """Extract compact class-agnostic reference metrics (DPS, casts/min, top actions) from SimC json2."""
    if not simc_json_path or not simc_json_path.exists():
        return None
    try:
        raw = json.loads(simc_json_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    players = raw.get("sim", {}).get("players", []) if isinstance(raw, dict) else []
    if not players or not isinstance(players, list) or not isinstance(players[0], dict):
        return None

    player = players[0]
    cd = player.get("collected_data", {})
    if not isinstance(cd, dict):
        return None

    dps = float(cd.get("dps", {}).get("mean", 0.0) or 0.0)
    fight_length = float(cd.get("fight_length", {}).get("mean", 0.0) or 0.0)
    exec_actions = float(cd.get("executed_foreground_actions", {}).get("mean", 0.0) or 0.0)
    minutes = fight_length / 60.0 if fight_length > 0.0 else 0.0
    total_cpm = round(exec_actions / minutes, 2) if minutes > 0.0 else 0.0

    # Deduplicate by action/spell name keeping cast_actif over passive duplicates (class-agnostic).
    best_by_name: dict[str, dict[str, object]] = {}
    stats = player.get("stats", [])
    if isinstance(stats, list) and minutes > 0.0:
        for entry in stats:
            if not isinstance(entry, dict):
                continue
            exec_mean = float((entry.get("num_executes") or {}).get("mean", 0.0) or 0.0)
            if exec_mean <= 0.0:
                continue
            internal_name = str(entry.get("name", "") or "")
            if internal_name == "augmentation":
                continue
            spell_name = str(entry.get("spell_name") or internal_name or "Unknown")
            spell_id = entry.get("id")
            spell_id_int = int(spell_id) if isinstance(spell_id, (int, float)) else None
            exec_time_mean = float((entry.get("total_execute_time") or {}).get("mean", 0.0) or 0.0)
            action_kind = classify_action_kind(internal_name, spell_name, spell_id_int, exec_time_mean)
            prev = best_by_name.get(spell_name)
            should_replace = False
            if prev is None:
                should_replace = True
            elif prev.get("action_kind") != "cast_actif" and action_kind == "cast_actif":
                should_replace = True
            elif prev.get("action_kind") == action_kind and exec_mean > float(prev["casts"]):
                should_replace = True
            if should_replace:
                best_by_name[spell_name] = {
                    "id": spell_id_int,
                    "name": spell_name,
                    "casts": round(exec_mean, 2),
                    "casts_per_min": round(exec_mean / minutes, 2),
                    "action_kind": action_kind,
                }

    top_actions = sorted(
        best_by_name.values(),
        key=lambda row: (
            0 if row.get("action_kind") == "cast_actif" else 1,
            -float(row["casts_per_min"]),
            str(row["name"]),
        ),
    )[:16]

    return {
        "source": "simc",
        "dps": round(dps, 1),
        "fight_length_s": round(fight_length, 2),
        "casts_per_min": total_cpm,
        "fight_style": str(raw.get("sim", {}).get("options", {}).get("fight_style", "") or ""),
        "desired_targets": raw.get("sim", {}).get("options", {}).get("desired_targets", None),
        "simc_version": str(raw.get("version", "") or ""),
        "profile_source": str(player.get("profile_source", "") or ""),
        "top_actions": top_actions,
    }


def _extract_pull_cast_counters(pull: dict[str, object]) -> dict[str, object]:
    duration = float(pull.get("duration_s", 0.0) or 0.0)
    minutes = duration / 60.0 if duration > 0.0 else 0.0
    casts_success = int(pull.get("casts_success", pull.get("casts", 0)) or 0)
    raw_cats = pull.get("failed_categories")
    failed_categories = {
        "no_resource": int(raw_cats.get("no_resource", 0) or 0) if isinstance(raw_cats, dict) else 0,
        "target_range": int(raw_cats.get("target_range", 0) or 0) if isinstance(raw_cats, dict) else 0,
        "cooldown": int(raw_cats.get("cooldown", 0) or 0) if isinstance(raw_cats, dict) else 0,
        "other": int(raw_cats.get("other", 0) or 0) if isinstance(raw_cats, dict) else 0,
    }
    return {
        "casts_start": int(pull.get("casts_start", 0) or 0),
        "casts_success": casts_success,
        "casts_failed": int(pull.get("casts_failed", 0) or 0),
        "queue_fail": int(pull.get("queue_fail", 0) or 0),
        "casts_failed_actionable": int(pull.get("casts_failed_actionable", 0) or 0),
        "failed_categories": failed_categories,
        "casts_canceled": int(pull.get("casts_canceled", 0) or 0),
        "interrupts": int(pull.get("interrupts", 0) or 0),
        "casts_per_min": round(casts_success / minutes, 2) if minutes > 0.0 else 0.0,
    }


def _extract_pull_spell_summary(pull: dict[str, object]) -> list[dict[str, object]]:
    raw_summary = pull.get("spell_summary")
    if isinstance(raw_summary, list) and raw_summary:
        out: list[dict[str, object]] = []
        for entry in raw_summary[:12]:
            if not isinstance(entry, dict):
                continue
            out.append(
                {
                    "id": entry.get("id"),
                    "name": str(entry.get("name", "Unknown")),
                    "casts": int(entry.get("casts", 0) or 0),
                    "casts_per_min": float(entry.get("casts_per_min", 0.0) or 0.0),
                }
            )
        return out

    # Backward-compatible fallback from legacy top_casts.
    duration = float(pull.get("duration_s", 0.0) or 0.0)
    minutes = duration / 60.0 if duration > 0.0 else 0.0
    top_casts = pull.get("top_casts")
    if isinstance(top_casts, list):
        fallback: list[dict[str, object]] = []
        for entry in top_casts[:12]:
            if not isinstance(entry, dict):
                continue
            count = int(entry.get("count", 0) or 0)
            fallback.append(
                {
                    "id": None,
                    "name": str(entry.get("spell", "Unknown")),
                    "casts": count,
                    "casts_per_min": round(count / minutes, 2) if minutes > 0.0 else 0.0,
                }
            )
        return fallback
    return []


def _is_non_offensive_spell(name: str) -> bool:
    lower = (name or "").strip().lower()
    if not lower or lower == "?":
        return False
    return any(kw in lower for kw in NON_OFFENSIVE_GAP_KEYWORDS)


def _filter_in_combat_gaps(
    gap_dist: dict[str, object],
    duration_s: float,
    tail_exclude_s: float = END_OF_PULL_EXCLUDE_S,
) -> dict[str, object]:
    """Exclude end-of-pull tail (last 5s) and non-offensive movement gaps from top-5 gaps."""
    raw_largest = gap_dist.get("largest")
    if not isinstance(raw_largest, list) or not raw_largest:
        return gap_dist

    raw_count = int(gap_dist.get("count", 0) or 0)
    cutoff_s = duration_s - tail_exclude_s if duration_s > tail_exclude_s else None

    filtered_largest: list[dict[str, object]] = []
    removed_from_largest = 0
    for entry in raw_largest:
        if not isinstance(entry, dict):
            continue
        at_s = float(entry.get("at_s", 0.0) or 0.0)
        gap_s = float(entry.get("gap_s", 0.0) or 0.0)
        from_spell = str(entry.get("from", "") or "")
        to_spell = str(entry.get("to", "") or "")

        is_tail = cutoff_s is not None and (at_s >= cutoff_s or (at_s + gap_s) > cutoff_s)
        is_non_off = _is_non_offensive_spell(from_spell) or _is_non_offensive_spell(to_spell)
        if is_tail or is_non_off:
            removed_from_largest += 1
            continue
        filtered_largest.append(entry)

    out = dict(gap_dist)
    out["largest"] = filtered_largest[:5]
    if cutoff_s is not None:
        out["excluded_tail_s"] = tail_exclude_s
    if removed_from_largest > 0:
        out["count"] = max(0, raw_count - removed_from_largest)
    return out


def _extract_gap_distribution(pull: dict[str, object]) -> dict[str, object]:
    raw_dist = pull.get("gap_distribution")
    duration_s = float(pull.get("duration_s", 0.0) or 0.0)
    if isinstance(raw_dist, dict):
        return _filter_in_combat_gaps(raw_dist, duration_s)
    return {
        "threshold_s": 1.6,
        "count": int(pull.get("gcd_gaps_gt_1_6s", 0) or 0),
        "by_phase": {},
        "by_quarter": {},
        "by_severity": {},
        "largest": [],
    }


def resolve_simc_profile_for_spec(
    cfg: dict[str, object] | None,
    spec_id: int | str | None,
    project_root: Path = PROJECT_ROOT,
) -> Path | None:
    """Resolve an optional .simc profile path from cfg['simc_profiles_by_spec'] for spec_id."""
    if not isinstance(cfg, dict):
        return None
    mapping = cfg.get("simc_profiles_by_spec")
    if not isinstance(mapping, dict) or not mapping:
        return None
    if spec_id is None:
        return None

    raw_path = mapping.get(str(spec_id))
    if raw_path is None:
        raw_path = mapping.get(spec_id)
    if not isinstance(raw_path, str):
        return None
    cleaned = raw_path.strip()
    if not cleaned:
        return None
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        candidate = project_root / candidate
    return candidate if candidate.exists() else None


def compute_duration_bucket(duration_s: float) -> str:
    """Classify pull/sim duration into a canonical bucket."""
    dur = max(0.0, float(duration_s or 0.0))
    if dur < 60.0:
        return "0-60s"
    if dur < 90.0:
        return "60-90s"
    if dur < 120.0:
        return "90-120s"
    if dur < 180.0:
        return "120-180s"
    if dur < 360.0:
        return "180-360s"
    return "360s+"


def _is_sample_token(value: str) -> bool:
    low = (value or "").strip().lower()
    return low.startswith("demo-") or "sample" in low


def _evaluate_ref_alignment(
    *,
    pull_scenario: str,
    pull_targets: int | None,
    pull_duration_s: float | None,
    pull_duration_bucket: str,
    pull_buffs_mode: str,
    pull_gear_hash: str,
    ref_scenario: str,
    ref_targets: int | None,
    ref_fight_length_s: float,
    ref_duration_bucket: str,
    ref_buffs_mode: str,
    ref_gear_hash: str,
    is_build_matched: bool,
) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if not is_build_matched:
        reasons.append("build_mismatch")
    if pull_scenario and ref_scenario and pull_scenario != ref_scenario:
        reasons.append("scenario_mismatch")
    if pull_targets is not None and ref_targets is not None and int(pull_targets) != int(ref_targets):
        reasons.append("targets_mismatch")
    if pull_duration_s is not None and pull_duration_s > 0 and ref_fight_length_s > 0:
        if abs(pull_duration_s - ref_fight_length_s) > 30.0 and pull_duration_bucket != ref_duration_bucket:
            reasons.append("duration_mismatch")
    elif pull_duration_bucket and ref_duration_bucket and pull_duration_bucket != ref_duration_bucket:
        reasons.append("duration_mismatch")
    norm_pull_b = "raidbuff" if pull_buffs_mode in ("buffed", "raidbuff") else "nobuff"
    norm_ref_b = "raidbuff" if ref_buffs_mode in ("buffed", "raidbuff") else "nobuff"
    if pull_buffs_mode and ref_buffs_mode and norm_pull_b != norm_ref_b:
        reasons.append("buffs_mismatch")
    if pull_gear_hash and ref_gear_hash and pull_gear_hash.lower() != ref_gear_hash.lower():
        reasons.append("gear_mismatch")
    return ("exact" if not reasons else "fallback"), reasons


def resolve_simc_reference_for_pull(
    scenario_hint: str,
    build_hash: str = "",
    ref_cache_path: Path = DEFAULT_REF_CACHE_PATH,
    simc_json_st: Path | None = None,
    simc_json_aoe: Path | None = None,
    buff_sig: str = "nobuff",
    *,
    desired_targets: int | None = None,
    duration_s: float | None = None,
    gear_hash: str = "",
    buffs_mode: str = "",
) -> tuple[dict[str, object] | None, dict[str, object]]:
    """Select best SimC reference: exact composite match first, then build fallback, then generic."""
    raw_scen = (scenario_hint or "").strip().lower()
    scen = "aoe" if raw_scen == "aoe" else ("cleave" if raw_scen == "cleave" else "st")
    clean_hash = (build_hash or "").strip().lower()
    clean_buff = (buff_sig or "nobuff").strip().lower()
    eff_buffs_mode = (buffs_mode or ("nobuff" if clean_buff in ("", "nobuff") else "raidbuff")).strip().lower()
    if eff_buffs_mode == "buffed":
        eff_buffs_mode = "raidbuff"
    pull_duration_bucket = compute_duration_bucket(duration_s) if (duration_s is not None and duration_s > 0) else ""
    clean_gear = (gear_hash or "").strip().lower()

    legacy_key = f"{clean_hash}:{scen}" if clean_buff in ("", "nobuff") else f"{clean_hash}:{scen}:{clean_buff}"
    composite_key = (
        f"{clean_hash}:{clean_gear or 'nogear'}:{scen}:t{desired_targets if desired_targets is not None else (5 if scen == 'aoe' else 2 if scen == 'cleave' else 1)}:{eff_buffs_mode}:{pull_duration_bucket or '180-360s'}"
        if (clean_hash and (clean_gear or desired_targets is not None or pull_duration_bucket))
        else legacy_key
    )
    meta: dict[str, object] = {
        "build_ref_key": composite_key if clean_hash else f"generic:{scen}",
        "build_hash": clean_hash or "generic",
        "gear_hash": clean_gear,
        "fight_style": "",
        "desired_targets": None,
        "scenario": scen,
        "buff_sig": clean_buff or "nobuff",
        "buffs_mode": eff_buffs_mode,
        "duration_bucket": pull_duration_bucket,
        "buffs_options": [],
        "source": "missing",
        "simc_ref_meta": "missing",
        "ref_matched": "pending",
        "mismatch_reasons": [],
        "is_build_matched": False,
        "is_fallback_sample": False,
        "json_path": "",
    }

    def _hydrate_entry(entry: dict[str, object], fallback_key: str) -> tuple[dict[str, object], dict[str, object]] | None:
        json_path_raw = entry.get("json_path")
        if not isinstance(json_path_raw, str) or not json_path_raw:
            return None
        p = Path(json_path_raw)
        if not p.exists():
            return None
        ref = load_simc_reference(p)
        if ref is None:
            return None
        entry_hash = str(entry.get("build_hash") or clean_hash).strip().lower()
        is_sample = (
            bool(entry.get("is_fallback_sample", False))
            or _is_sample_token(entry_hash)
            or _is_sample_token(str(ref.get("profile_source", "")))
        )
        is_matched = (entry_hash == clean_hash) and (entry_hash != "generic") and (not is_sample)
        ref_meta_str = "build_simc" if is_matched else "generic_simc"
        fight_len = float(ref.get("fight_length_s", 0.0) or 0.0)
        entry_scen = str(entry.get("scenario", scen) or scen).strip().lower()
        entry_targets_raw = ref.get("desired_targets", entry.get("desired_targets"))
        entry_targets = int(entry_targets_raw) if isinstance(entry_targets_raw, (int, float)) else None
        entry_buff_sig = str(entry.get("buff_sig", clean_buff) or "nobuff").strip().lower()
        raw_entry_bmode = str(entry.get("buffs_mode") or ("nobuff" if entry_buff_sig in ("", "nobuff") else "raidbuff")).strip().lower()
        entry_buffs_mode = "raidbuff" if raw_entry_bmode in ("buffed", "raidbuff") else "nobuff"
        entry_dur_bucket = str(entry.get("duration_bucket") or compute_duration_bucket(fight_len))
        entry_gear = str(entry.get("gear_hash", "") or "")
        entry_talent_str = str(entry.get("talent_string", "") or "")

        ref_matched, mismatch_reasons = _evaluate_ref_alignment(
            pull_scenario=scen,
            pull_targets=desired_targets,
            pull_duration_s=duration_s,
            pull_duration_bucket=pull_duration_bucket,
            pull_buffs_mode=eff_buffs_mode,
            pull_gear_hash=clean_gear,
            ref_scenario=entry_scen,
            ref_targets=entry_targets,
            ref_fight_length_s=fight_len,
            ref_duration_bucket=entry_dur_bucket,
            ref_buffs_mode=entry_buffs_mode,
            ref_gear_hash=entry_gear,
            is_build_matched=is_matched,
        )

        out_meta = dict(meta)
        out_meta["source"] = ref_meta_str
        out_meta["simc_ref_meta"] = ref_meta_str
        out_meta["ref_matched"] = ref_matched
        out_meta["mismatch_reasons"] = mismatch_reasons
        out_meta["is_build_matched"] = is_matched
        out_meta["is_fallback_sample"] = is_sample
        out_meta["build_ref_key"] = str(entry.get("build_ref_key") or fallback_key)
        out_meta["build_hash"] = entry_hash
        out_meta["gear_hash"] = entry_gear
        out_meta["spec_id"] = entry.get("spec_id")
        out_meta["talent_string"] = entry_talent_str
        out_meta["scenario"] = entry_scen
        out_meta["fight_style"] = str(ref.get("fight_style", "") or entry.get("fight_style", ""))
        out_meta["desired_targets"] = entry_targets
        out_meta["fight_length_s"] = fight_len
        out_meta["buff_sig"] = entry_buff_sig
        out_meta["buffs_mode"] = entry_buffs_mode
        out_meta["duration_bucket"] = entry_dur_bucket
        out_meta["buffs_detected"] = entry.get("buffs_detected")
        out_meta["buffs_options"] = entry.get("buffs_options", [])
        out_meta["json_path"] = str(p)

        ref["ref_source"] = ref_meta_str
        ref["simc_ref_meta"] = ref_meta_str
        ref["ref_matched"] = ref_matched
        ref["mismatch_reasons"] = mismatch_reasons
        ref["build_ref_key"] = out_meta["build_ref_key"]
        ref["build_hash"] = entry_hash
        ref["gear_hash"] = entry_gear
        ref["talent_string"] = entry_talent_str
        ref["scenario"] = entry_scen
        ref["buffs_mode"] = entry_buffs_mode
        ref["duration_bucket"] = entry_dur_bucket
        ref["is_build_matched"] = is_matched
        ref["is_fallback_sample"] = is_sample
        return ref, out_meta

    # 1. Try build-specific cache (exact composite key -> structural exact -> legacy/build fallback)
    if clean_hash and ref_cache_path and ref_cache_path.exists():
        try:
            raw_cache = json.loads(ref_cache_path.read_text(encoding="utf-8-sig"))
            entries = raw_cache.get("entries", {}) if isinstance(raw_cache, dict) else {}
            if isinstance(entries, dict):
                # 1a. Exact composite key hit
                if composite_key in entries and isinstance(entries[composite_key], dict):
                    hydrated = _hydrate_entry(entries[composite_key], composite_key)
                    if hydrated is not None:
                        return hydrated

                # 1b. Scan all entries for same build_hash and rank by alignment
                ranked: list[tuple[int, int, str, dict[str, object], dict[str, object]]] = []
                for k, entry in entries.items():
                    if not isinstance(entry, dict):
                        continue
                    ehash = str(entry.get("build_hash", "") or "").strip().lower()
                    if ehash != clean_hash:
                        continue
                    hydrated = _hydrate_entry(entry, k)
                    if hydrated is None:
                        continue
                    ref_obj, meta_obj = hydrated
                    reasons = meta_obj.get("mismatch_reasons") if isinstance(meta_obj.get("mismatch_reasons"), list) else []
                    exact_rank = 0 if meta_obj.get("ref_matched") == "exact" else 1
                    # Prefer fewer mismatches, and legacy exact scenario key over cross-scenario
                    scen_penalty = 0 if meta_obj.get("scenario") == scen else 10
                    score = len(reasons) + scen_penalty
                    ranked.append((exact_rank, score, str(entry.get("updated_at", "")), ref_obj, meta_obj))
                if ranked:
                    ranked.sort(key=lambda item: (item[0], item[1], item[2]))
                    # If tied on (exact_rank, score), pick newest updated_at
                    best_rank, best_score = ranked[0][0], ranked[0][1]
                    top_pool = [r for r in ranked if r[0] == best_rank and r[1] == best_score]
                    chosen = max(top_pool, key=lambda item: item[2])
                    return chosen[3], chosen[4]
        except (OSError, json.JSONDecodeError):
            pass

    # 2. Fallback to generic AoE/ST report
    aoe_path = simc_json_aoe if simc_json_aoe is not None else DEFAULT_SIMC_JSON_AOE
    st_path = simc_json_st if simc_json_st is not None else DEFAULT_SIMC_JSON
    candidate = aoe_path if (scen in ("aoe", "cleave") and aoe_path and aoe_path.exists()) else st_path
    if candidate and candidate.exists():
        ref = load_simc_reference(candidate)
        if ref is not None:
            is_sample = _is_sample_token(str(ref.get("profile_source", "")))
            fight_len = float(ref.get("fight_length_s", 0.0) or 0.0)
            dur_bucket = compute_duration_bucket(fight_len)
            ref_targets_raw = ref.get("desired_targets")
            ref_targets = int(ref_targets_raw) if isinstance(ref_targets_raw, (int, float)) else None
            ref_scen = "aoe" if (ref_targets is not None and ref_targets >= 3) else "st"
            _, mismatch_reasons = _evaluate_ref_alignment(
                pull_scenario=scen,
                pull_targets=desired_targets,
                pull_duration_s=duration_s,
                pull_duration_bucket=pull_duration_bucket,
                pull_buffs_mode=eff_buffs_mode,
                pull_gear_hash=clean_gear,
                ref_scenario=ref_scen,
                ref_targets=ref_targets,
                ref_fight_length_s=fight_len,
                ref_duration_bucket=dur_bucket,
                ref_buffs_mode="nobuff",
                ref_gear_hash="",
                is_build_matched=False,
            )
            meta["source"] = "generic_simc"
            meta["simc_ref_meta"] = "generic_simc"
            meta["ref_matched"] = "fallback"
            meta["mismatch_reasons"] = mismatch_reasons
            meta["is_build_matched"] = False
            meta["is_fallback_sample"] = is_sample
            meta["build_ref_key"] = f"generic:{scen}"
            meta["fight_style"] = str(ref.get("fight_style", "") or "")
            meta["desired_targets"] = ref_targets
            meta["fight_length_s"] = fight_len
            meta["duration_bucket"] = dur_bucket
            meta["json_path"] = str(candidate)
            ref["ref_source"] = "generic_simc"
            ref["simc_ref_meta"] = "generic_simc"
            ref["ref_matched"] = "fallback"
            ref["mismatch_reasons"] = mismatch_reasons
            ref["build_ref_key"] = meta["build_ref_key"]
            ref["build_hash"] = "generic"
            ref["gear_hash"] = ""
            ref["buffs_mode"] = eff_buffs_mode
            ref["duration_bucket"] = dur_bucket
            ref["is_build_matched"] = False
            ref["is_fallback_sample"] = is_sample
            return ref, meta

    return None, meta


def compute_deltas_cpm(
    spell_summary: list[dict[str, object]],
    simc_ref: dict[str, object] | None,
    talent_spell_ids: list[int] | None = None,
    pull_talent_string: str = "",
) -> list[dict[str, object]]:
    """Pre-compute CPM deltas between pull spells and SimC reference.

    Passive procs and pet summons are classified as proc_passif / pet_action and never
    tagged as false not_talented errors. When the SimC reference uses the exact same
    talent_string as the pull, active SimC casts are never falsely tagged not_talented.
    """
    if not isinstance(simc_ref, dict):
        return []
    top_actions = simc_ref.get("top_actions")
    if not isinstance(top_actions, list) or not top_actions:
        return []

    talented_set: set[int] = set()
    if isinstance(talent_spell_ids, list):
        for sid in talent_spell_ids:
            if isinstance(sid, (int, float)) and int(sid) > 0:
                talented_set.add(int(sid))

    clean_pull_ts = (pull_talent_string or "").strip()
    clean_ref_ts = str(simc_ref.get("talent_string", "") or "").strip()
    same_talent_string = bool(clean_pull_ts and clean_ref_ts and clean_pull_ts == clean_ref_ts)

    pull_by_id: dict[int, dict[str, object]] = {}
    pull_by_name: dict[str, dict[str, object]] = {}
    for s in spell_summary:
        if not isinstance(s, dict):
            continue
        sid = s.get("id")
        if isinstance(sid, (int, float)) and int(sid) > 0:
            pull_by_id[int(sid)] = s
        sname = str(s.get("name", "") or "").strip().lower()
        if sname:
            pull_by_name[sname] = s

    deltas: list[dict[str, object]] = []
    seen_ids: set[int] = set()
    seen_names: set[str] = set()

    for act in top_actions:
        if not isinstance(act, dict):
            continue
        aid_raw = act.get("id")
        aid = int(aid_raw) if isinstance(aid_raw, (int, float)) and int(aid_raw) > 0 else None
        aname = str(act.get("name", "") or "").strip()
        aname_low = aname.lower()
        ref_cpm = float(act.get("casts_per_min", 0.0) or 0.0)
        action_kind = str(act.get("action_kind") or classify_action_kind("", aname, aid, None))

        matched = pull_by_id.get(aid) if aid is not None else None
        if matched is None and aname_low:
            matched = pull_by_name.get(aname_low)

        pull_cpm = float(matched.get("casts_per_min", 0.0) or 0.0) if matched else 0.0
        delta = round(pull_cpm - ref_cpm, 2)

        if action_kind in ("proc_passif", "pet_action") and matched is None:
            status = action_kind
        elif (
            matched is None
            and aid is not None
            and talented_set
            and aid not in talented_set
            and not same_talent_string
        ):
            status = "not_talented"
        elif matched is None and ref_cpm > 0.0:
            status = "missing"
        elif delta <= -1.0:
            status = "under"
        elif delta >= 1.0:
            status = "over"
        else:
            status = "ok"

        deltas.append(
            {
                "id": aid,
                "name": aname,
                "pull_cpm": round(pull_cpm, 2),
                "ref_cpm": round(ref_cpm, 2),
                "delta_cpm": delta,
                "status": status,
                "action_kind": action_kind,
            }
        )
        if aid is not None:
            seen_ids.add(aid)
        if aname_low:
            seen_names.add(aname_low)

    return deltas


def build_timeline_comparison(
    pull: dict[str, object],
    simc_ref: dict[str, object] | None,
    simc_ref_meta: dict[str, object] | None,
    gap_distribution: dict[str, object],
    deltas_cpm: list[dict[str, object]],
    scenario_hint: str,
) -> dict[str, object]:
    """Build 0-token time-aligned comparison (5s/10s buckets + key cast/CD deltas)."""
    duration_s = max(0.0, float(pull.get("duration_s", 0.0) or 0.0))
    bucket_s = 5 if duration_s <= 40.0 else 10
    num_buckets = max(1, int((duration_s + bucket_s - 0.01) // bucket_s)) if duration_s > 0.0 else 1

    raw_events = pull.get("cast_events")
    cast_events = raw_events if isinstance(raw_events, list) else []
    largest_gaps = gap_distribution.get("largest") if isinstance(gap_distribution.get("largest"), list) else []

    ref_cpm = float(simc_ref.get("casts_per_min", 0.0) or 0.0) if isinstance(simc_ref, dict) else 0.0
    expected_per_bucket = round(ref_cpm * (bucket_s / 60.0), 2) if ref_cpm > 0.0 else None

    buckets: list[dict[str, object]] = []
    for idx in range(num_buckets):
        start_s = idx * bucket_s
        end_s = min(duration_s, float((idx + 1) * bucket_s)) if duration_s > 0.0 else float(bucket_s)
        ev_in_bucket = [
            e for e in cast_events
            if isinstance(e, dict) and start_s <= float(e.get("t", 0.0) or 0.0) < (start_s + bucket_s)
        ]
        gaps_in_bucket = [
            g for g in largest_gaps
            if isinstance(g, dict) and start_s <= float(g.get("at_s", 0.0) or 0.0) < (start_s + bucket_s)
        ]
        actual_casts = len(ev_in_bucket) if cast_events else None
        key_names: list[str] = []
        for e in ev_in_bucket:
            sname = str(e.get("name", "") or "")
            if sname and sname not in key_names:
                key_names.append(sname)
            if len(key_names) >= 3:
                break
        buckets.append(
            {
                "window": f"{start_s}-{int(round(end_s))}s",
                "start_s": start_s,
                "end_s": round(end_s, 1),
                "practical": {
                    "casts": actual_casts,
                    "gaps": len(gaps_in_bucket),
                    "sample_spells": key_names,
                },
                "theoretical": {
                    "expected_casts": expected_per_bucket,
                },
            }
        )

    deltas: list[dict[str, object]] = []

    # Scenario, target count, and duration mismatch checks
    if isinstance(simc_ref_meta, dict):
        dt = simc_ref_meta.get("desired_targets")
        pull_targets = infer_desired_targets(
            scenario_hint,
            str(pull.get("target", "")),
            pull.get("target_breakdown") if isinstance(pull.get("target_breakdown"), list) else None,
        )
        if scenario_hint == "aoe" and isinstance(dt, (int, float)) and int(dt) == 1:
            deltas.append(
                {
                    "type": "scenario_mismatch",
                    "at_s": 0.0,
                    "delta_s": 0.0,
                    "detail": f"Pull AoE ({pull_targets} cibles) compare a une reference SimC monocible (desired_targets=1).",
                }
            )
        elif scenario_hint == "st" and isinstance(dt, (int, float)) and int(dt) >= 3:
            deltas.append(
                {
                    "type": "scenario_mismatch",
                    "at_s": 0.0,
                    "delta_s": 0.0,
                    "detail": f"Pull monocible compare a une reference SimC AoE (desired_targets={int(dt)}).",
                }
            )
        elif isinstance(dt, (int, float)) and int(dt) != pull_targets:
            deltas.append(
                {
                    "type": "targets_mismatch",
                    "at_s": 0.0,
                    "delta_s": 0.0,
                    "detail": f"Nombre de cibles different : pull={pull_targets} vs SimC={int(dt)}.",
                }
            )
        ref_len = float(simc_ref.get("fight_length_s", 0.0) or 0.0) if isinstance(simc_ref, dict) else 0.0
        if duration_s > 0.0 and ref_len > 0.0 and abs(duration_s - ref_len) > 30.0:
            deltas.append(
                {
                    "type": "duration_mismatch",
                    "at_s": 0.0,
                    "delta_s": round(duration_s - ref_len, 1),
                    "detail": f"Duree differente : pull={duration_s:.1f}s vs SimC={ref_len:.1f}s.",
                }
            )

    # Extra real gaps (>1.6s)
    for g in largest_gaps[:5]:
        if not isinstance(g, dict):
            continue
        deltas.append(
            {
                "type": "extra_gap",
                "at_s": round(float(g.get("at_s", 0.0) or 0.0), 2),
                "delta_s": round(float(g.get("gap_s", 0.0) or 0.0), 2),
                "detail": f"{g.get('from', '?')} -> {g.get('to', '?')}",
            }
        )

    # Build diffs (not_talented) & missing/delayed CDs
    for d in deltas_cpm:
        status = str(d.get("status", ""))
        rcpm = float(d.get("ref_cpm", 0.0) or 0.0)
        pcpm = float(d.get("pull_cpm", 0.0) or 0.0)
        name = str(d.get("name", "?"))
        if status == "not_talented":
            deltas.append(
                {
                    "type": "build_diff",
                    "at_s": 0.0,
                    "delta_s": 0.0,
                    "detail": f"{name} non talente dans le build actif (sim={rcpm:.1f}/m).",
                }
            )
        elif status == "missing" and rcpm > 0.0:
            deltas.append(
                {
                    "type": "missing_cd",
                    "at_s": 0.0,
                    "delta_s": round(60.0 / rcpm, 1) if rcpm > 0.0 else 0.0,
                    "detail": f"{name} absent du pull (sim={rcpm:.1f}/m).",
                }
            )
        elif status == "under" and rcpm > 0.0 and rcpm <= 3.5 and pcpm > 0.0:
            expected_iv = 60.0 / rcpm
            actual_iv = 60.0 / pcpm
            deltas.append(
                {
                    "type": "delayed_cd",
                    "at_s": 0.0,
                    "delta_s": round(actual_iv - expected_iv, 1),
                    "detail": f"{name} cadence reduite ({pcpm:.1f}/m vs sim {rcpm:.1f}/m).",
                }
            )

    return {
        "bucket_s": bucket_s,
        "has_cast_events": bool(cast_events),
        "buckets": buckets,
        "deltas": deltas[:12],
    }


def analyze_pull_record(
    pulls: list[dict[str, object]],
    index: int,
    data_lua: dict[str, object],
    sim_dps_override: float | None = None,
    simc_ref: dict[str, object] | None = None,
    simc_enabled: bool = True,
    simc_ref_meta: dict[str, object] | None = None,
) -> dict[str, object]:
    pull = pulls[index]
    ref_pull, ref_label = find_reference_pull(pulls, index)
    sim_dps: object = None
    if simc_enabled:
        sim_dps = sim_dps_override if (sim_dps_override and sim_dps_override > 0) else None
        if sim_dps is None and isinstance(simc_ref, dict) and float(simc_ref.get("dps", 0.0) or 0.0) > 0:
            sim_dps = float(simc_ref["dps"])
        if sim_dps is None:
            sim_dps = data_lua.get("baseDps")
    sim_dps_val = float(sim_dps) if isinstance(sim_dps, (int, float)) and sim_dps > 0 else None

    dps = float(pull.get("dps", 0.0) or 0.0)
    duration = float(pull.get("duration_s", 0.0) or 0.0)
    mode = str(pull.get("mode", "poteau"))
    target = str(pull.get("target", ""))
    ended_at = str(pull.get("ended_at", ""))
    char_name = str(pull.get("char_name") or str(pull.get("player", "")).split("-", 1)[0]).strip()
    raw_spec_id = pull.get("spec_id")
    spec_id: int | None = int(raw_spec_id) if isinstance(raw_spec_id, (int, float)) and not isinstance(raw_spec_id, bool) else None
    target_breakdown = pull.get("target_breakdown") if isinstance(pull.get("target_breakdown"), list) else []
    scenario_hint = str(pull.get("scenario_hint") or infer_scenario_hint(target, target_breakdown))
    pull_desired_targets = infer_desired_targets(scenario_hint, target, target_breakdown)
    talent_string = str(pull.get("talent_string", "") or "")
    build_hash = str(pull.get("build_hash", "") or "")
    raw_talent_ids = pull.get("talent_spell_ids")
    talent_spell_ids = [int(x) for x in raw_talent_ids if isinstance(x, (int, float))] if isinstance(raw_talent_ids, list) else []
    talent_info: dict[str, object] = {
        "spec_id": spec_id,
        "build_hash": build_hash,
        "talent_string": talent_string,
        "talent_spell_ids": talent_spell_ids,
        "talent_spell_count": len(talent_spell_ids),
    }

    ref_delta: dict[str, object] | None = None
    if ref_pull is not None:
        ref_dps = float(ref_pull.get("dps", 0.0) or 0.0)
        ref_dur = float(ref_pull.get("duration_s", 0.0) or 0.0)
        ref_delta = {
            "label": ref_label,
            "duration_s": ref_dur,
            "dps_diff": round(dps - ref_dps, 1),
            "dps_pct": _pct_delta(dps, ref_dps),
            "ended_at": str(ref_pull.get("ended_at", "")),
        }

    sim_delta: dict[str, object] | None = None
    if sim_dps_val is not None:
        sim_delta = {
            "sim_dps": round(sim_dps_val, 1),
            "dps_diff": round(dps - sim_dps_val, 1),
            "dps_pct": _pct_delta(dps, sim_dps_val),
        }

    tips = build_execution_tips(pull, ref_pull, sim_dps_val)
    items_info = extract_relevant_items(data_lua)
    cast_counters = _extract_pull_cast_counters(pull)
    spell_summary = _extract_pull_spell_summary(pull)
    gap_distribution = _extract_gap_distribution(pull)
    effective_gap_count = int(gap_distribution.get("count", pull.get("gcd_gaps_gt_1_6s", 0)) or 0)
    largest_gaps = gap_distribution.get("largest") if isinstance(gap_distribution.get("largest"), list) else []
    effective_max_gap = (
        max((float(g.get("gap_s", 0.0) or 0.0) for g in largest_gaps if isinstance(g, dict)), default=0.0)
        if largest_gaps
        else (0.0 if effective_gap_count == 0 else float(pull.get("max_gap_s", 0.0) or 0.0))
    )

    reference_extract: dict[str, object] | None = None
    if simc_enabled and isinstance(simc_ref, dict) and float(simc_ref.get("dps", 0.0) or 0.0) > 0:
        reference_extract = simc_ref
    elif ref_pull is not None:
        ref_counters = _extract_pull_cast_counters(ref_pull)
        reference_extract = {
            "source": "best_pull",
            "label": ref_label,
            "ended_at": str(ref_pull.get("ended_at", "")),
            "duration_s": float(ref_pull.get("duration_s", 0.0) or 0.0),
            "dps": float(ref_pull.get("dps", 0.0) or 0.0),
            "casts_per_min": ref_counters["casts_per_min"],
            "top_actions": _extract_pull_spell_summary(ref_pull)[:8],
        }

    deltas_cpm = compute_deltas_cpm(
        spell_summary,
        simc_ref if simc_enabled else None,
        talent_spell_ids,
        pull_talent_string=talent_string,
    )
    effective_ref_meta = simc_ref_meta if isinstance(simc_ref_meta, dict) else {
        "build_ref_key": str((simc_ref or {}).get("build_ref_key", "")) if isinstance(simc_ref, dict) else "",
        "build_hash": str((simc_ref or {}).get("build_hash", "generic")) if isinstance(simc_ref, dict) else "generic",
        "gear_hash": str((simc_ref or {}).get("gear_hash", "")) if isinstance(simc_ref, dict) else "",
        "fight_style": str((simc_ref or {}).get("fight_style", "")) if isinstance(simc_ref, dict) else "",
        "desired_targets": (simc_ref or {}).get("desired_targets") if isinstance(simc_ref, dict) else None,
        "scenario": scenario_hint,
        "buffs_mode": str((simc_ref or {}).get("buffs_mode", "nobuff")) if isinstance(simc_ref, dict) else "nobuff",
        "duration_bucket": str((simc_ref or {}).get("duration_bucket", compute_duration_bucket(duration))) if isinstance(simc_ref, dict) else compute_duration_bucket(duration),
        "source": str((simc_ref or {}).get("ref_source", "generic_simc")) if isinstance(simc_ref, dict) else "missing",
        "simc_ref_meta": str((simc_ref or {}).get("simc_ref_meta", (simc_ref or {}).get("ref_source", "generic_simc"))) if isinstance(simc_ref, dict) else "missing",
        "is_build_matched": bool((simc_ref or {}).get("is_build_matched", False)) if isinstance(simc_ref, dict) else False,
        "is_fallback_sample": bool((simc_ref or {}).get("is_fallback_sample", False)) if isinstance(simc_ref, dict) else False,
    }

    raw_source = str(effective_ref_meta.get("simc_ref_meta") or effective_ref_meta.get("source") or "missing")
    if not simc_enabled or simc_ref is None:
        simc_ref_meta_str = "missing"
    elif raw_source == "build_simc":
        simc_ref_meta_str = "build_simc"
    elif raw_source == "generic_simc":
        simc_ref_meta_str = "generic_simc"
    else:
        simc_ref_meta_str = "missing"

    ref_build_hash = str(effective_ref_meta.get("build_hash", "") or "").strip().lower()
    pull_build_hash_low = build_hash.strip().lower()
    is_fallback_sample = bool(
        effective_ref_meta.get("is_fallback_sample", False)
        or _is_sample_token(ref_build_hash)
        or _is_sample_token(str((simc_ref or {}).get("profile_source", "")))
    )
    if simc_enabled and simc_ref is not None and not is_fallback_sample:
        if "is_build_matched" in effective_ref_meta:
            is_build_matched = bool(effective_ref_meta["is_build_matched"])
        elif pull_build_hash_low and ref_build_hash and ref_build_hash != "generic":
            is_build_matched = pull_build_hash_low == ref_build_hash
        else:
            is_build_matched = simc_ref_meta_str == "build_simc"
    else:
        is_build_matched = False

    # Strict contract: never emit a fake % delta when build is not matched or ref is a sample.
    if not is_build_matched or is_fallback_sample:
        sim_delta = None

    gear_hash = str(effective_ref_meta.get("gear_hash", "") or "")
    fight_style = str(effective_ref_meta.get("fight_style", "") or (simc_ref or {}).get("fight_style", "") or "")
    buffs_mode = str(effective_ref_meta.get("buffs_mode", "nobuff") or "nobuff")
    duration_bucket = str(effective_ref_meta.get("duration_bucket") or compute_duration_bucket(duration))
    build_ref_key = str(effective_ref_meta.get("build_ref_key", "") or "")
    ref_matched = str(
        effective_ref_meta.get("ref_matched")
        or ("pending" if (not simc_enabled or simc_ref is None) else ("exact" if is_build_matched and not is_fallback_sample else "fallback"))
    )
    mismatch_reasons = (
        list(effective_ref_meta.get("mismatch_reasons", []))
        if isinstance(effective_ref_meta.get("mismatch_reasons"), list)
        else []
    )

    timeline_comparison = build_timeline_comparison(
        pull=pull,
        simc_ref=simc_ref if simc_enabled else None,
        simc_ref_meta=effective_ref_meta,
        gap_distribution=gap_distribution,
        deltas_cpm=deltas_cpm,
        scenario_hint=scenario_hint,
    )

    analysis: dict[str, object] = {
        "index": index + 1,
        "total_pulls": len(pulls),
        "mode": mode,
        "char_name": char_name,
        "spec_id": spec_id,
        "build_hash": build_hash,
        "gear_hash": gear_hash,
        "fight_style": fight_style,
        "buffs_mode": buffs_mode,
        "duration_bucket": duration_bucket,
        "build_ref_key": build_ref_key,
        "ref_matched": ref_matched,
        "mismatch_reasons": mismatch_reasons,
        "desired_targets": pull_desired_targets,
        "is_build_matched": is_build_matched,
        "is_fallback_sample": is_fallback_sample,
        "target": target,
        "scenario_hint": scenario_hint,
        "target_breakdown": target_breakdown,
        "buffs_detected": pull.get("buffs_detected"),
        "talent_info": talent_info,
        "simc_ref_meta": simc_ref_meta_str,
        "simc_ref_details": effective_ref_meta,
        "ended_at": ended_at,
        "duration_s": duration,
        "dps": dps,
        "hits": int(pull.get("hits", 0) or 0),
        "gcd_gaps_gt_1_6s": effective_gap_count,
        "max_gap_s": round(effective_max_gap, 2),
        "casts": cast_counters,
        "spell_summary": spell_summary,
        "deltas_cpm": deltas_cpm,
        "gap_distribution": gap_distribution,
        "timeline_comparison": timeline_comparison,
        "reference": reference_extract,
        "ref_delta": ref_delta,
        "sim_delta": sim_delta,
        "simc_enabled": simc_enabled,
        "tips": tips,
        "items": items_info,
    }
    if isinstance(pull.get("failed_reasons"), list):
        analysis["failed_reasons"] = pull["failed_reasons"]
    return analysis


def build_llm_payload(analysis: dict[str, object]) -> dict[str, object]:
    """Build a strictly compact, actionable JSON payload for Gemini.

    Excludes raw combat logs and SPELL_CAST_FAILED spam/false positives
    (queue_fail, no_resource, cooldown, target_range, other).
    """
    raw_casts = analysis.get("casts", {})
    compact_casts: dict[str, object] = {}
    if isinstance(raw_casts, dict):
        compact_casts = {
            "casts_per_min": float(raw_casts.get("casts_per_min", 0.0) or 0.0),
            "casts_canceled": int(raw_casts.get("casts_canceled", 0) or 0),
            "interrupts": int(raw_casts.get("interrupts", 0) or 0),
        }

    raw_gap_dist = analysis.get("gap_distribution", {})
    compact_gap_dist: dict[str, object] = {}
    if isinstance(raw_gap_dist, dict):
        compact_gap_dist = {
            "threshold_s": float(raw_gap_dist.get("threshold_s", 1.6) or 1.6),
            "count": int(raw_gap_dist.get("count", 0) or 0),
            "by_phase": raw_gap_dist.get("by_phase", {}),
            "largest": (raw_gap_dist.get("largest") or [])[:5]
            if isinstance(raw_gap_dist.get("largest"), list)
            else [],
        }

    mode_str = str(analysis.get("mode", "poteau"))
    target_str = str(analysis.get("target", ""))
    raw_talent = analysis.get("talent_info")
    compact_talent: dict[str, object] = {}
    if isinstance(raw_talent, dict):
        compact_talent = {
            "spec_id": raw_talent.get("spec_id"),
            "build_hash": raw_talent.get("build_hash", ""),
            "talent_spell_count": int(raw_talent.get("talent_spell_count", 0) or 0),
        }
    return {
        "pull_type": format_pull_type_title(mode_str),
        "char_name": analysis.get("char_name", ""),
        "spec_id": analysis.get("spec_id"),
        "build_hash": analysis.get("build_hash", ""),
        "gear_hash": analysis.get("gear_hash", ""),
        "fight_style": analysis.get("fight_style", ""),
        "buffs_mode": analysis.get("buffs_mode", "nobuff"),
        "duration_bucket": analysis.get("duration_bucket", ""),
        "build_ref_key": analysis.get("build_ref_key", ""),
        "ref_matched": analysis.get("ref_matched", "pending"),
        "mismatch_reasons": analysis.get("mismatch_reasons", []),
        "desired_targets": analysis.get("desired_targets", 1),
        "is_build_matched": bool(analysis.get("is_build_matched", False)),
        "is_fallback_sample": bool(analysis.get("is_fallback_sample", False)),
        "target": target_str,
        "scenario_hint": analysis.get("scenario_hint") or infer_scenario_hint(target_str),
        "target_breakdown": analysis.get("target_breakdown", []),
        "buffs_detected": analysis.get("buffs_detected"),
        "talent_info": compact_talent,
        "simc_ref_meta": analysis.get("simc_ref_meta", "missing"),
        "simc_ref_details": analysis.get("simc_ref_details"),
        "duration_s": analysis.get("duration_s", 0.0),
        "dps": analysis.get("dps", 0.0),
        "ref_delta": analysis.get("ref_delta"),
        "sim_delta": analysis.get("sim_delta"),
        "simc_enabled": bool(analysis.get("simc_enabled", True)),
        "gcd_gaps_gt_1_6s": analysis.get("gcd_gaps_gt_1_6s", 0),
        "max_gap_s": analysis.get("max_gap_s", 0.0),
        "gap_distribution": compact_gap_dist,
        "casts": compact_casts,
        "spell_summary": (analysis.get("spell_summary") or [])[:8]
        if isinstance(analysis.get("spell_summary"), list)
        else [],
        "deltas_cpm": (analysis.get("deltas_cpm") or [])[:10]
        if isinstance(analysis.get("deltas_cpm"), list)
        else [],
        "timeline_comparison": analysis.get("timeline_comparison"),
        "reference": analysis.get("reference"),
    }


def format_coach_summary(analysis: dict[str, object]) -> str:
    idx = analysis["index"]
    total = analysis["total_pulls"]
    mode = analysis["mode"]
    dur = float(analysis["duration_s"])
    dps = float(analysis["dps"])
    target = str(analysis["target"] or "cible inconnue")
    char_name = str(analysis.get("char_name") or "").strip()
    spec_id = analysis.get("spec_id")
    who_parts: list[str] = []
    if char_name:
        who_parts.append(char_name)
    if spec_id is not None:
        who_parts.append(f"spec {spec_id}")
    who_suffix = f" | {' · '.join(who_parts)}" if who_parts else ""

    lines = [
        f"[Coach] Pull #{idx}/{total} ({mode}){who_suffix} | {dur:.2f}s | DPS={_fmt_num(dps)} | {target}"
    ]

    deltas_parts: list[str] = []
    ref_delta = analysis.get("ref_delta")
    if isinstance(ref_delta, dict) and ref_delta.get("dps_pct") is not None:
        diff = float(ref_delta["dps_diff"])
        pct = float(ref_delta["dps_pct"])
        label = str(ref_delta["label"])
        rdur = float(ref_delta["duration_s"])
        deltas_parts.append(f"{pct:+.2f}% ({diff:+,.0f} DPS) vs {label} ({rdur:.2f}s)".replace(",", " "))
    else:
        deltas_parts.append("réf.: aucun pull comparable")

    sim_delta = analysis.get("sim_delta")
    is_build_matched = bool(analysis.get("is_build_matched", False))
    is_fallback_sample = bool(analysis.get("is_fallback_sample", False))
    if not bool(analysis.get("simc_enabled", True)):
        deltas_parts.append("sim: désactivé (analyse rotation/trous)")
    elif is_fallback_sample:
        deltas_parts.append("sim: N/A (fallback sample)")
    elif not is_build_matched:
        deltas_parts.append("sim: N/A (build non aligné)")
    elif isinstance(sim_delta, dict) and sim_delta.get("dps_pct") is not None:
        spct = float(sim_delta["dps_pct"])
        sdps = float(sim_delta["sim_dps"])
        deltas_parts.append(f"sim: {spct:+.2f}% (base {_fmt_num(sdps)})")
    else:
        deltas_parts.append("sim: N/A (base DPS absente)")

    lines.append(f"  Écarts   : {' | '.join(deltas_parts)}")

    casts = analysis.get("casts")
    if isinstance(casts, dict) and any(
        int(casts.get(k, 0) or 0) > 0
        for k in (
            "casts_start",
            "casts_success",
            "casts_failed",
            "queue_fail",
            "casts_failed_actionable",
            "casts_canceled",
            "interrupts",
        )
    ):
        cats = casts.get("failed_categories") if isinstance(casts.get("failed_categories"), dict) else {}
        cats_parts = [f"{k}={int(cats.get(k, 0) or 0)}" for k in ("no_resource", "target_range", "cooldown", "other") if int(cats.get(k, 0) or 0) > 0]
        cats_suffix = f" ({', '.join(cats_parts)})" if cats_parts else ""
        lines.append(
            f"  Casts    : start={casts.get('casts_start', 0)} | ok={casts.get('casts_success', 0)} "
            f"({casts.get('casts_per_min', 0.0):.1f}/min) | queue={casts.get('queue_fail', 0)} | "
            f"fail_act={casts.get('casts_failed_actionable', 0)}{cats_suffix} | "
            f"cancel={casts.get('casts_canceled', 0)} | int={casts.get('interrupts', 0)}"
        )

    gap_dist = analysis.get("gap_distribution")
    if isinstance(gap_dist, dict) and int(gap_dist.get("count", 0) or 0) > 0:
        by_phase = gap_dist.get("by_phase")
        if isinstance(by_phase, dict) and by_phase:
            lines.append(
                f"  Trous    : début={by_phase.get('debut', 0)} | milieu={by_phase.get('milieu', 0)} | "
                f"fin={by_phase.get('fin', 0)}"
            )
        largest = gap_dist.get("largest")
        if isinstance(largest, list) and largest:
            items_str = "; ".join(
                f"t={float(g.get('at_s', 0.0)):.1f}s dur={float(g.get('gap_s', 0.0)):.2f}s ({g.get('from', '?')}->{g.get('to', '?')})"
                for g in largest[:5]
                if isinstance(g, dict)
            )
            if items_str:
                lines.append(f"  Top gaps : {items_str}")

    ref = analysis.get("reference")
    if isinstance(ref, dict) and ref.get("source") == "simc":
        top_names = ", ".join(
            f"{a['name']} ({a['casts_per_min']:.1f}/m)"
            for a in (ref.get("top_actions") or [])[:3]
            if isinstance(a, dict)
        )
        ref_line = f"SimC {ref.get('casts_per_min', 0.0):.1f} casts/min"
        if top_names:
            ref_line += f" | top: {top_names}"
        lines.append(f"  Réf.     : {ref_line}")

    tips = analysis.get("tips", [])
    if isinstance(tips, list) and tips:
        lines.append("  Pistes   :")
        for i, tip in enumerate(tips, start=1):
            lines.append(f"    {i}. {tip}")

    items_info = analysis.get("items", {})
    if isinstance(items_info, dict):
        item_parts: list[str] = []
        upgrades = items_info.get("upgrades", [])
        if isinstance(upgrades, list) and upgrades:
            upg_str = ", ".join(
                f"[{u['id']}] ilvl {u['ilvl']} ({float(u['deltaPct']):+.2f}%)"
                for u in upgrades
            )
            item_parts.append(f"upgrades: {upg_str}")
        else:
            best_sim = items_info.get("best_simulated")
            if isinstance(best_sim, dict):
                item_parts.append(
                    f"aucun upgrade positif (meilleur: [{best_sim['id']}] {float(best_sim['deltaPct']):+.2f}%)"
                )
        unsim_count = int(items_info.get("unsimulated_count", 0) or 0)
        if unsim_count > 0:
            unsim_ids = items_info.get("unsimulated_ids", [])
            ids_str = ", ".join(f"[{iid}]" for iid in unsim_ids) if isinstance(unsim_ids, list) else ""
            item_parts.append(f"non simulé: {unsim_count} ({ids_str})")
        if item_parts:
            lines.append(f"  Data.lua : {' | '.join(item_parts)}")

    return "\n".join(lines)


def format_compact_debrief(analysis: dict[str, object]) -> str:
    dur = float(analysis["duration_s"])
    dps = float(analysis["dps"])
    parts = [f"Pull {dur:.1f}s | DPS {_fmt_num(dps)}"]

    ref_delta = analysis.get("ref_delta")
    if isinstance(ref_delta, dict) and ref_delta.get("dps_pct") is not None:
        parts.append(f"{float(ref_delta['dps_pct']):+.1f}% vs réf.")

    sim_delta = analysis.get("sim_delta")
    if isinstance(sim_delta, dict) and sim_delta.get("dps_pct") is not None:
        parts.append(f"{float(sim_delta['dps_pct']):+.1f}% vs sim")

    items_info = analysis.get("items", {})
    if isinstance(items_info, dict):
        upgrades = items_info.get("upgrades", [])
        if isinstance(upgrades, list) and upgrades:
            top = upgrades[0]
            parts.append(f"top item [{top['id']}] {float(top['deltaPct']):+.2f}%")

    return " | ".join(parts)


def format_cache_status_from_file(cache_path: Path | None) -> str:
    if not cache_path or not cache_path.exists():
        return (
            f"[PilouCoach] Rapport cache SimC : sim_cached=0 | sim_computed=0 | "
            f"profilesets_skipped=[] (0) | fichier absent ({cache_path})"
        )
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return (
            f"[PilouCoach] Rapport cache SimC : sim_cached=0 | sim_computed=0 | "
            f"profilesets_skipped=[] (0) | fichier illisible ({cache_path})"
        )
    entries = raw.get("entries", {}) if isinstance(raw, dict) else {}
    count = len(entries) if isinstance(entries, dict) else 0
    updated_at = raw.get("updated_at", "?") if isinstance(raw, dict) else "?"
    return (
        f"[PilouCoach] Rapport cache SimC (état disque) : sim_cached={count} | "
        f"sim_computed=0 | profilesets_skipped=[] (0) | updated_at={updated_at}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Analyse coach concise des pulls PilouCoach (0 token).")
    parser.add_argument("--config", type=Path, default=Path(__file__).resolve().parent / "config.json", help="Chemin vers daemon/config.json")
    parser.add_argument("--pulls", type=Path, default=DEFAULT_PULLS_HISTORY, help="Chemin vers pulls.jsonl")
    parser.add_argument("--data-lua", type=Path, default=DEFAULT_DATA_LUA, help="Chemin vers Data.lua")
    parser.add_argument("--cache-path", type=Path, default=DEFAULT_CACHE_PATH, help="Chemin vers simc_cache.json")
    parser.add_argument("--sim-dps", type=float, default=None, help="DPS de référence SimC optionnel")
    parser.add_argument("--simc-json", type=Path, default=None, help="Chemin optionnel vers un JSON2 SimC (ex: _test_out.json)")
    parser.add_argument("--json", action="store_true", help="Afficher le JSON enrichi au lieu du texte")
    parser.add_argument("--all", action="store_true", help="Afficher le résumé pour tous les pulls")
    args = parser.parse_args()

    cfg: dict[str, object] = {}
    if args.config and args.config.exists():
        try:
            loaded = json.loads(args.config.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                cfg = loaded
        except (OSError, json.JSONDecodeError):
            cfg = {}

    pulls = load_pulls_jsonl(args.pulls)
    if not pulls:
        print(f"[Coach] Aucun pull trouvé dans {args.pulls}")
        return

    data_lua = parse_data_lua(args.data_lua)
    simc_json_path = args.simc_json if args.simc_json else (DEFAULT_SIMC_JSON if DEFAULT_SIMC_JSON.exists() else None)
    simc_ref = load_simc_reference(simc_json_path)
    has_spec_map = isinstance(cfg.get("simc_profiles_by_spec"), dict) and bool(cfg.get("simc_profiles_by_spec"))
    indices = range(len(pulls)) if args.all else [len(pulls) - 1]
    analyses: list[dict[str, object]] = []
    for idx in indices:
        pull = pulls[idx]
        pull_spec_id = pull.get("spec_id")
        spec_profile = resolve_simc_profile_for_spec(cfg, pull_spec_id) if has_spec_map else None
        simc_enabled = True
        if has_spec_map and pull_spec_id is not None and spec_profile is None:
            simc_enabled = False
        elif has_spec_map and pull_spec_id is None and args.sim_dps is None:
            simc_enabled = False
        analyses.append(
            analyze_pull_record(
                pulls,
                idx,
                data_lua,
                sim_dps_override=args.sim_dps,
                simc_ref=simc_ref,
                simc_enabled=simc_enabled,
            )
        )
    if args.json:
        print(json.dumps(analyses if args.all else analyses[0], ensure_ascii=False, indent=2))
        return

    for i, analysis in enumerate(analyses):
        print(format_coach_summary(analysis))
        if i != len(analyses) - 1:
            print()

    print(format_cache_status_from_file(args.cache_path))


if __name__ == "__main__":
    main()
