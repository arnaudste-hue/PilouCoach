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

AOE_TARGET_KEYWORDS = ("zone", "aoe", "cleave", "multi", "pack", "group")


def format_pull_type_title(mode: str) -> str:
    """Return canonical display/file title: Poteau, MM+ or Raid."""
    m = (mode or "").strip().lower()
    if m in {"mm+", "m+", "mythic+", "mythic_plus", "dungeon", "donjon", "key"}:
        return "MM+"
    if m in {"raid", "boss", "encounter"}:
        return "Raid"
    return "Poteau"


def infer_scenario_hint(target: str) -> str:
    lower = (target or "").strip().lower()
    if not lower:
        return "unknown"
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

    # Deduplicate by action/spell name keeping highest mean executes (class-agnostic).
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
            prev = best_by_name.get(spell_name)
            if prev is None or exec_mean > float(prev["casts"]):
                best_by_name[spell_name] = {
                    "id": spell_id_int,
                    "name": spell_name,
                    "casts": round(exec_mean, 2),
                    "casts_per_min": round(exec_mean / minutes, 2),
                }

    top_actions = sorted(
        best_by_name.values(),
        key=lambda row: (-float(row["casts_per_min"]), str(row["name"])),
    )[:8]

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


def resolve_simc_reference_for_pull(
    scenario_hint: str,
    build_hash: str = "",
    ref_cache_path: Path = DEFAULT_REF_CACHE_PATH,
    simc_json_st: Path | None = None,
    simc_json_aoe: Path | None = None,
    buff_sig: str = "nobuff",
) -> tuple[dict[str, object] | None, dict[str, object]]:
    """Select best SimC reference: build+buff-specific cache first, then generic AoE/ST report."""
    scen = "aoe" if (scenario_hint or "").strip().lower() == "aoe" else "st"
    clean_hash = (build_hash or "").strip().lower()
    clean_buff = (buff_sig or "nobuff").strip().lower()
    cache_key = f"{clean_hash}:{scen}" if clean_buff in ("", "nobuff") else f"{clean_hash}:{scen}:{clean_buff}"
    meta: dict[str, object] = {
        "build_hash": clean_hash or "generic",
        "fight_style": "",
        "desired_targets": None,
        "scenario": scen,
        "buff_sig": clean_buff or "nobuff",
        "buffs_options": [],
        "source": "generic_simc",
        "json_path": "",
    }

    # 1. Try build-specific cache (build_hash, scenario, buff_sig)
    if clean_hash and ref_cache_path and ref_cache_path.exists():
        try:
            raw_cache = json.loads(ref_cache_path.read_text(encoding="utf-8-sig"))
            entries = raw_cache.get("entries", {}) if isinstance(raw_cache, dict) else {}
            if isinstance(entries, dict):
                entry = entries.get(cache_key)
                if isinstance(entry, dict) and isinstance(entry.get("json_path"), str):
                    p = Path(entry["json_path"])
                    if p.exists():
                        ref = load_simc_reference(p)
                        if ref is not None:
                            meta["source"] = "build_simc"
                            meta["build_hash"] = clean_hash
                            meta["fight_style"] = str(ref.get("fight_style", "") or entry.get("fight_style", ""))
                            meta["desired_targets"] = ref.get("desired_targets", entry.get("desired_targets"))
                            meta["buff_sig"] = str(entry.get("buff_sig", clean_buff))
                            meta["buffs_detected"] = entry.get("buffs_detected")
                            meta["buffs_options"] = entry.get("buffs_options", [])
                            meta["json_path"] = str(p)
                            ref["ref_source"] = "build_simc"
                            ref["build_hash"] = clean_hash
                            return ref, meta
        except (OSError, json.JSONDecodeError):
            pass

    # 2. Fallback to generic AoE/ST report
    aoe_path = simc_json_aoe if simc_json_aoe is not None else DEFAULT_SIMC_JSON_AOE
    st_path = simc_json_st if simc_json_st is not None else DEFAULT_SIMC_JSON
    candidate = aoe_path if (scen == "aoe" and aoe_path and aoe_path.exists()) else st_path
    if candidate and candidate.exists():
        ref = load_simc_reference(candidate)
        if ref is not None:
            meta["source"] = "generic_simc"
            meta["fight_style"] = str(ref.get("fight_style", "") or "")
            meta["desired_targets"] = ref.get("desired_targets")
            meta["json_path"] = str(candidate)
            ref["ref_source"] = "generic_simc"
            ref["build_hash"] = "generic"
            return ref, meta

    return None, meta


def compute_deltas_cpm(
    spell_summary: list[dict[str, object]],
    simc_ref: dict[str, object] | None,
    talent_spell_ids: list[int] | None = None,
) -> list[dict[str, object]]:
    """Pre-compute CPM deltas between pull spells and SimC reference, tagging not_talented spells."""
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

        matched = pull_by_id.get(aid) if aid is not None else None
        if matched is None and aname_low:
            matched = pull_by_name.get(aname_low)

        pull_cpm = float(matched.get("casts_per_min", 0.0) or 0.0) if matched else 0.0
        delta = round(pull_cpm - ref_cpm, 2)

        if matched is None and aid is not None and talented_set and aid not in talented_set:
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

    # Scenario mismatch check (ST vs AoE)
    if isinstance(simc_ref_meta, dict):
        dt = simc_ref_meta.get("desired_targets")
        if scenario_hint == "aoe" and isinstance(dt, (int, float)) and int(dt) == 1:
            deltas.append(
                {
                    "type": "scenario_mismatch",
                    "at_s": 0.0,
                    "delta_s": 0.0,
                    "detail": "Pull AoE compare a une reference SimC monocible (desired_targets=1).",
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
    scenario_hint = str(pull.get("scenario_hint") or infer_scenario_hint(target))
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

    deltas_cpm = compute_deltas_cpm(spell_summary, simc_ref if simc_enabled else None, talent_spell_ids)
    effective_ref_meta = simc_ref_meta if isinstance(simc_ref_meta, dict) else {
        "build_hash": str((simc_ref or {}).get("build_hash", "generic")) if isinstance(simc_ref, dict) else "generic",
        "fight_style": str((simc_ref or {}).get("fight_style", "")) if isinstance(simc_ref, dict) else "",
        "desired_targets": (simc_ref or {}).get("desired_targets") if isinstance(simc_ref, dict) else None,
        "scenario": scenario_hint,
        "source": str((simc_ref or {}).get("ref_source", "generic_simc")) if isinstance(simc_ref, dict) else "none",
    }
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
        "target": target,
        "scenario_hint": scenario_hint,
        "target_breakdown": pull.get("target_breakdown", []),
        "buffs_detected": pull.get("buffs_detected"),
        "talent_info": talent_info,
        "simc_ref_meta": effective_ref_meta,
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
        "target": target_str,
        "scenario_hint": analysis.get("scenario_hint") or infer_scenario_hint(target_str),
        "target_breakdown": analysis.get("target_breakdown", []),
        "buffs_detected": analysis.get("buffs_detected"),
        "talent_info": compact_talent,
        "simc_ref_meta": analysis.get("simc_ref_meta"),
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
    if not bool(analysis.get("simc_enabled", True)):
        deltas_parts.append("sim: désactivé (analyse rotation/trous)")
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
