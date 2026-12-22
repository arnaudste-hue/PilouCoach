from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

from log_parser import PoteauTracker, extract_char_name, parse_file_full
from llm_coach import (
    DEFAULT_GEMINI_ANALYSIS_PATH,
    DEFAULT_LLM_CACHE_PATH,
    format_llm_output,
    request_llm_advice,
    resolve_llm_config,
    save_external_ai_prompt,
    save_gemini_analysis_file,
)
from pull_coach import (
    DEFAULT_AI_PROMPTS_DIR,
    DEFAULT_REF_CACHE_PATH,
    DEFAULT_SIMC_JSON,
    DEFAULT_SIMC_JSON_AOE,
    analyze_pull_record,
    build_llm_payload,
    format_cache_status_from_file,
    format_coach_summary,
    format_compact_debrief,
    format_pull_type_title,
    infer_desired_targets,
    infer_scenario_hint,
    load_pulls_jsonl,
    load_simc_reference,
    parse_data_lua,
    resolve_simc_profile_for_spec,
    resolve_simc_reference_for_pull,
)
from simc_runner import (
    DEFAULT_CACHE_PATH,
    DEFAULT_MAX_PROFILESETS,
    DEFAULT_REF_EXPORT_PATH,
    compute_buff_signature,
    compute_gear_hash,
    export_simc_ref_bundle,
    parse_saved_variables_talents,
    run_simc_build_reference,
    write_atomic_utf8,
)

DEFAULT_WOW_DIR = Path(r"C:\Apps\World of Warcraft\_retail_")
DEFAULT_COMBAT_LOG = DEFAULT_WOW_DIR / "Logs" / "WoWCombatLog.txt"
DEFAULT_SAVED_VARS = (
    DEFAULT_WOW_DIR
    / "WTF"
    / "Account"
    / "<ACCOUNT>"
    / "<REALM>"
    / "<CHARACTER>"
    / "SavedVariables"
    / "PilouCoach.lua"
)
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DATA = PROJECT_ROOT / "addon" / "PilouCoach" / "Data.lua"
DEFAULT_LAST_PULL = PROJECT_ROOT / "history" / "last_pull.json"
DEFAULT_PULLS_HISTORY = PROJECT_ROOT / "history" / "pulls.jsonl"
DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.json"


def load_config(config_path: Path) -> dict[str, object]:
    if not config_path.exists():
        return {}
    return json.loads(config_path.read_text(encoding="utf-8-sig"))


def resolve_latest_combat_log(target: Path) -> Path:
    """Resolve the newest WoWCombatLog-*.txt when target is Logs/ or WoWCombatLog.txt."""
    if target.is_dir():
        logs_dir = target
        fallback = target / "WoWCombatLog.txt"
    elif target.name.lower() == "wowcombatlog.txt":
        logs_dir = target.parent
        fallback = target
    else:
        logs_dir = target.parent
        fallback = target

    if logs_dir.exists():
        candidates = sorted(
            logs_dir.glob("WoWCombatLog-*.txt"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return fallback


def _load_previous_pull(
    current: dict[str, object],
    pulls_history_path: Path,
    last_pull_path: Path,
) -> tuple[dict[str, object] | None, bool]:
    """Find previous pull preferring same mode and target."""
    candidates: list[dict[str, object]] = []

    if pulls_history_path.exists():
        try:
            for line in pulls_history_path.read_text(encoding="utf-8-sig", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    candidates.append(obj)
        except (OSError, json.JSONDecodeError):
            candidates = []

    if not candidates and last_pull_path.exists():
        try:
            raw = json.loads(last_pull_path.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                candidates.append(raw)
            elif isinstance(raw, list):
                candidates.extend(entry for entry in raw if isinstance(entry, dict))
        except (OSError, json.JSONDecodeError):
            pass

    if not candidates:
        return None, False

    mode = str(current.get("mode", ""))
    target = str(current.get("target", ""))
    for prev in reversed(candidates):
        if str(prev.get("mode", "")) == mode and str(prev.get("target", "")) == target:
            return prev, True
    return candidates[-1], False


def compute_delta_vs_prev(
    current: dict[str, object],
    prev: dict[str, object],
    matched_same_target: bool,
) -> dict[str, object]:
    curr_dps = float(current.get("dps", 0.0) or 0.0)
    prev_dps = float(prev.get("dps", 0.0) or 0.0)
    curr_gaps = int(current.get("gcd_gaps_gt_1_6s", 0) or 0)
    prev_gaps = int(prev.get("gcd_gaps_gt_1_6s", 0) or 0)

    dps_diff = round(curr_dps - prev_dps, 1)
    dps_pct = round((dps_diff / prev_dps) * 100.0, 2) if prev_dps > 0.0 else None

    return {
        "prev_ended_at": str(prev.get("ended_at", "")),
        "matched_same_target": matched_same_target,
        "dps": dps_diff,
        "dps_pct": dps_pct,
        "gcd_gaps_gt_1_6s": curr_gaps - prev_gaps,
    }


def save_last_pull(out_path: Path, summary: dict[str, object]) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    write_atomic_utf8(out_path, payload)


_SV_PLAYER_RE = re.compile(r'(?:\[\s*["\']player["\']\s*\]|\bplayer\b)\s*=\s*"([^"]+)"')
_SV_SPEC_RE = re.compile(r'(?:\[\s*["\'](?:specID|spec_id|specId)["\']\s*\]|\b(?:specID|spec_id|specId)\b)\s*=\s*(\d+)')


def resolve_latest_saved_vars(configured: Path, wow_dir: Path | None = None) -> Path:
    """Resolve explicit SavedVariables path or auto-discover the newest PilouCoach.lua."""
    raw = str(configured)
    if "<" not in raw and configured.exists():
        return configured
    search_root = (wow_dir or DEFAULT_WOW_DIR) / "WTF" / "Account"
    if search_root.exists():
        candidates = sorted(
            search_root.glob("*/*/*/SavedVariables/PilouCoach.lua"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return configured


def extract_saved_vars_identity(sv_path: Path | None) -> tuple[str, int | None]:
    """Extract (char_name, spec_id) from SavedVariables/PilouCoach.lua if available."""
    if not sv_path or "<" in str(sv_path) or not sv_path.exists():
        return "", None
    char_name = ""
    spec_id: int | None = None
    try:
        text = sv_path.read_text(encoding="utf-8-sig", errors="ignore")
        m_player = _SV_PLAYER_RE.search(text)
        if m_player:
            char_name = extract_char_name(m_player.group(1))
        m_spec = _SV_SPEC_RE.search(text)
        if m_spec:
            val = int(m_spec.group(1))
            if val > 0:
                spec_id = val
    except (OSError, ValueError):
        pass
    if not char_name:
        try:
            # .../WTF/Account/<ACC>/<REALM>/<CHAR>/SavedVariables/PilouCoach.lua
            parent_char = sv_path.parent.parent.name
            if parent_char and "<" not in parent_char and parent_char.lower() != "savedvariables":
                char_name = parent_char
        except IndexError:
            pass
    return char_name, spec_id


def resolve_simc_for_pull(
    cfg: dict[str, object] | None,
    default_profile: Path | None,
    spec_id: object,
) -> tuple[Path | None, bool]:
    """Return (profile_path, simc_enabled) for a pull based on simc_profiles_by_spec."""
    has_spec_map = (
        isinstance(cfg, dict)
        and isinstance(cfg.get("simc_profiles_by_spec"), dict)
        and bool(cfg.get("simc_profiles_by_spec"))
    )
    spec_int: int | None = None
    if isinstance(spec_id, (int, float)) and not isinstance(spec_id, bool):
        spec_int = int(spec_id)
    elif isinstance(spec_id, str) and spec_id.strip().isdigit():
        spec_int = int(spec_id.strip())

    if has_spec_map:
        mapped = resolve_simc_profile_for_spec(cfg, spec_int)
        if mapped is not None:
            return mapped, True
        return None, False

    if default_profile is not None and default_profile.exists():
        return default_profile, True
    return None, False


def append_pull_history(history_path: Path, summary: dict[str, object]) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    player_val = str(summary.get("player", "") or "")
    char_name_val = str(summary.get("char_name") or extract_char_name(player_val))
    compact = {
        "mode": summary.get("mode", "poteau"),
        "player": player_val,
        "char_name": char_name_val,
        "spec_id": summary.get("spec_id"),
        "target": summary.get("target", ""),
        "started_at": summary.get("started_at", ""),
        "ended_at": summary.get("ended_at", ""),
        "duration_s": summary.get("duration_s", 0.0),
        "total_damage": summary.get("total_damage", 0),
        "dps": summary.get("dps", 0.0),
        "hits": summary.get("hits", 0),
        "pet_hits": summary.get("pet_hits", 0),
        "owned_guids_count": summary.get("owned_guids_count", 0),
        "gcd_gaps_gt_1_6s": summary.get("gcd_gaps_gt_1_6s", 0),
        "max_gap_s": summary.get("max_gap_s", 0.0),
    }
    for extra_key in (
        "scenario_hint",
        "target_breakdown",
        "buffs_detected",
        "build_hash",
        "talent_string",
        "talent_spell_ids",
        "casts",
        "casts_start",
        "casts_success",
        "casts_failed",
        "queue_fail",
        "casts_failed_actionable",
        "failed_categories",
        "casts_canceled",
        "interrupts",
        "gap_distribution",
        "spell_summary",
        "cast_events",
        "failed_reasons",
        "delta_vs_prev",
    ):
        if extra_key in summary:
            compact[extra_key] = summary[extra_key]
    line = json.dumps(compact, ensure_ascii=False, separators=(",", ":")) + "\n"
    with history_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(line)


def format_cache_report(stdout_text: str, cache_path: Path | None = None) -> str:
    """Format a concise SimC cache report from simc_runner.py JSON output."""
    text = (stdout_text or "").strip()
    if text:
        try:
            payload = json.loads(text)
            if isinstance(payload, dict):
                mode = payload.get("mode", "?")
                sim_cached = payload.get("sim_cached", 0)
                sim_computed = payload.get("sim_computed", 0)
                skipped = payload.get("profilesets_skipped", [])
                skipped_count = len(skipped) if isinstance(skipped, list) else skipped
                invalidated = payload.get("cache_invalidated", False)
                return (
                    f"[PilouCoach] Rapport cache SimC : mode={mode} | "
                    f"sim_cached={sim_cached} | sim_computed={sim_computed} | "
                    f"profilesets_skipped={skipped} ({skipped_count}) | "
                    f"cache_invalidated={invalidated}"
                )
        except json.JSONDecodeError:
            pass
    return format_cache_status_from_file(cache_path)


def run_simc_update(
    saved_vars: Path,
    out_data: Path,
    last_pull_path: Path,
    simc_exe: Path | None,
    profile: Path | None,
    debrief: str | None = None,
    max_profilesets: int = DEFAULT_MAX_PROFILESETS,
    force_resim: bool = False,
    cache_path: Path = DEFAULT_CACHE_PATH,
) -> dict[str, object] | None:
    simc_script = Path(__file__).resolve().parent / "simc_runner.py"
    cmd = [
        sys.executable,
        str(simc_script),
        "--out",
        str(out_data),
        "--saved-vars",
        str(saved_vars),
        "--last-pull",
        str(last_pull_path),
        "--cache-path",
        str(cache_path),
        "--max-profilesets",
        str(max_profilesets),
        "--debrief",
        debrief or f"Scan sacs mis a jour ({time.strftime('%H:%M:%S')}).",
    ]
    if simc_exe:
        cmd.extend(["--simc-exe", str(simc_exe)])
    if profile:
        cmd.extend(["--profile", str(profile)])
    if force_resim:
        cmd.append("--force-resim")

    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode == 0:
        stdout = result.stdout.strip()
        print(f"[PilouCoach] SimC update OK: {stdout}")
        print(format_cache_report(stdout, cache_path))
        try:
            parsed = json.loads(stdout)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None
    print(
        f"[PilouCoach] SimC update erreur (code {result.returncode}): {result.stderr.strip()}",
        file=sys.stderr,
    )
    print(format_cache_status_from_file(cache_path), file=sys.stderr)
    return None


def _resolve_simc_ref(
    simc_json_path: Path | None,
    pull: dict[str, object] | None = None,
    cfg: dict[str, object] | None = None,
) -> tuple[dict[str, object] | None, dict[str, object]]:
    if simc_json_path and pull is None:
        ref = load_simc_reference(simc_json_path)
        meta: dict[str, object] = {
            "build_hash": "generic",
            "fight_style": str(ref.get("fight_style", "")) if isinstance(ref, dict) else "",
            "desired_targets": ref.get("desired_targets") if isinstance(ref, dict) else None,
            "scenario": "st",
            "source": "generic_simc",
            "json_path": str(simc_json_path),
        }
        return ref, meta
    scenario_hint = "st"
    build_hash = ""
    buff_sig = "nobuff"
    desired_targets: int | None = None
    duration_s: float | None = None
    gear_hash = ""
    if isinstance(pull, dict):
        t_breakdown = pull.get("target_breakdown") if isinstance(pull.get("target_breakdown"), list) else None
        target_name = str(pull.get("target", ""))
        scenario_hint = str(pull.get("scenario_hint") or infer_scenario_hint(target_name, t_breakdown))
        desired_targets = infer_desired_targets(scenario_hint, target_name, t_breakdown)
        dur_raw = pull.get("duration_s")
        if isinstance(dur_raw, (int, float)) and float(dur_raw) > 0:
            duration_s = float(dur_raw)
        build_hash = str(pull.get("build_hash", "") or "")
        buffs_det = pull.get("buffs_detected")
        if isinstance(buffs_det, dict):
            buff_sig = compute_buff_signature(buffs_det)
    if isinstance(cfg, dict) and cfg.get("profile"):
        prof_p = Path(str(cfg["profile"]))
        if prof_p.exists():
            try:
                gear_hash = compute_gear_hash(prof_p.read_text(encoding="utf-8-sig", errors="ignore"))
            except OSError:
                pass
    ref_cache_path = Path(str(cfg.get("simc_ref_cache", DEFAULT_REF_CACHE_PATH))) if isinstance(cfg, dict) else DEFAULT_REF_CACHE_PATH
    simc_json_st = simc_json_path if simc_json_path else (
        Path(str(cfg["simc_json"])) if isinstance(cfg, dict) and cfg.get("simc_json") else DEFAULT_SIMC_JSON
    )
    simc_json_aoe = (
        Path(str(cfg["simc_json_aoe"])) if isinstance(cfg, dict) and cfg.get("simc_json_aoe") else DEFAULT_SIMC_JSON_AOE
    )
    return resolve_simc_reference_for_pull(
        scenario_hint=scenario_hint,
        build_hash=build_hash,
        ref_cache_path=ref_cache_path,
        simc_json_st=simc_json_st,
        simc_json_aoe=simc_json_aoe,
        buff_sig=buff_sig,
        desired_targets=desired_targets,
        duration_s=duration_s,
        gear_hash=gear_hash,
        buffs_mode="nobuff" if buff_sig in ("", "nobuff") else "raidbuff",
    )


def ensure_simc_build_reference(
    pull: dict[str, object],
    simc_exe: Path | None,
    profile_path: Path | None,
    cfg: dict[str, object] | None = None,
    force_resim: bool = False,
) -> dict[str, object] | None:
    """Auto-run SimC for the pull's exact build, gear, scenario, targets, duration and buffs if not cached."""
    if not simc_exe or not simc_exe.exists() or not profile_path or not profile_path.exists():
        return None
    t_breakdown = pull.get("target_breakdown") if isinstance(pull.get("target_breakdown"), list) else None
    target_name = str(pull.get("target", ""))
    scenario_hint = str(pull.get("scenario_hint") or infer_scenario_hint(target_name, t_breakdown))
    scen = "aoe" if scenario_hint == "aoe" else ("cleave" if scenario_hint == "cleave" else "st")
    desired_targets = infer_desired_targets(scen, target_name, t_breakdown)
    dur_raw = pull.get("duration_s")
    duration_s = float(dur_raw) if isinstance(dur_raw, (int, float)) and float(dur_raw) > 0 else None
    talent_string = str(pull.get("talent_string", "") or "")
    build_hash = str(pull.get("build_hash", "") or "")
    spec_id_raw = pull.get("spec_id")
    spec_id = int(spec_id_raw) if isinstance(spec_id_raw, (int, float)) and not isinstance(spec_id_raw, bool) else None
    buffs_det = pull.get("buffs_detected") if isinstance(pull.get("buffs_detected"), dict) else None
    buff_sig = compute_buff_signature(buffs_det)
    buffs_mode = "nobuff" if buff_sig in ("", "nobuff") else "raidbuff"
    ref_cache_path = Path(str(cfg.get("simc_ref_cache", DEFAULT_REF_CACHE_PATH))) if isinstance(cfg, dict) else DEFAULT_REF_CACHE_PATH
    res = run_simc_build_reference(
        simc_exe=simc_exe,
        profile_path=profile_path,
        scenario=scen,
        talent_string=talent_string,
        build_hash=build_hash,
        spec_id=spec_id,
        ref_cache_path=ref_cache_path,
        force_resim=force_resim,
        buffs_detected=buffs_det,
        desired_targets=desired_targets,
        duration_s=duration_s,
        fight_style="Patchwerk",
        buffs_mode=buffs_mode,
    )
    scen_res = (res.get("results") or {}).get(scen) if isinstance(res, dict) else None
    if isinstance(scen_res, dict) and scen_res.get("status") == "ok":
        cached_lbl = "cache" if scen_res.get("cached") else "calcule"
        print(
            f"[PilouCoach] SimC ref build ({cached_lbl}): build={res.get('build_hash')} "
            f"scen={scen} targets={desired_targets} max_time={scen_res.get('max_time')}s "
            f"buffs={buffs_mode} key={scen_res.get('build_ref_key')} dps={scen_res.get('dps')}"
        )
    elif isinstance(res, dict):
        print(
            f"[PilouCoach] SimC ref build avertissement: {scen_res or res}",
            file=sys.stderr,
        )
    return res


def analyze_pulls_history(
    pulls_history_path: Path,
    out_data: Path,
    sim_dps: float | None = None,
    show_all: bool = False,
    simc_json_path: Path | None = None,
    coach_enabled: bool = False,
    cfg: dict[str, object] | None = None,
    llm_cache_path: Path = DEFAULT_LLM_CACHE_PATH,
    gemini_file: Path | None = None,
    as_json: bool = False,
    default_profile: Path | None = None,
) -> dict[str, object] | None:
    pulls = load_pulls_jsonl(pulls_history_path)
    if not pulls:
        print(f"[Coach] Aucun pull trouvé dans {pulls_history_path}")
        return None
    data_lua = parse_data_lua(out_data)
    indices = range(len(pulls)) if show_all else [len(pulls) - 1]
    analyses: list[dict[str, object]] = []
    for idx in indices:
        pull_obj = pulls[idx]
        simc_ref, simc_ref_meta = _resolve_simc_ref(simc_json_path, pull=pull_obj, cfg=cfg)
        _, simc_enabled = resolve_simc_for_pull(cfg, default_profile, pull_obj.get("spec_id"))
        analysis = analyze_pull_record(
            pulls,
            idx,
            data_lua,
            sim_dps_override=sim_dps,
            simc_ref=simc_ref,
            simc_enabled=simc_enabled or (sim_dps is not None),
            simc_ref_meta=simc_ref_meta,
        )
        analyses.append(analysis)

    if as_json:
        print(json.dumps(analyses if show_all else analyses[-1], ensure_ascii=False, indent=2))
        return analyses[-1]

    last_llm_result: dict[str, object] | None = None
    last_summary_text = ""
    for analysis in analyses:
        summary_text = format_coach_summary(analysis)
        print(summary_text)
        last_summary_text = summary_text
        if coach_enabled:
            print(
                "[PilouCoach] Passe IA locale desactivee : "
                "lancer l'analyse manuellement depuis PilouCoachWeb (export prompt IA tiers privilegie)."
            )

    if gemini_file is not None:
        latest = analyses[-1]
        pull_type = format_pull_type_title(str(latest.get("mode", "poteau")))
        ended_at = str(latest.get("ended_at", ""))
        compact_payload = build_llm_payload(latest)
        model_name = ""
        if isinstance(last_llm_result, dict):
            model_name = str(last_llm_result.get("model", "") or "")
        else:
            llm_cfg = resolve_llm_config(cfg)
            if llm_cfg is not None:
                model_name = str(llm_cfg.get("model", "") or "")
        save_gemini_analysis_file(
            gemini_file,
            compact_payload=compact_payload,
            coach_summary_text=last_summary_text,
            llm_result=last_llm_result,
            model=model_name,
        )
        print(f"[PilouCoach] [{pull_type}] Fichier Gemini : {gemini_file}")
        prompt_path = save_external_ai_prompt(
            DEFAULT_AI_PROMPTS_DIR,
            pull_type=pull_type,
            ended_at=ended_at,
            compact_payload=compact_payload,
            coach_summary_text=last_summary_text,
            llm_result=last_llm_result,
        )
        print(f"[PilouCoach] [{pull_type}] Prompt AI sauvegarde : {prompt_path}")
    return analyses[-1]


def handle_pull_finished(
    summary: dict[str, object],
    last_pull_path: Path,
    pulls_history_path: Path,
    saved_vars: Path,
    out_data: Path,
    simc_exe: Path | None,
    profile: Path | None,
    coach_enabled: bool,
    simc_max_profilesets: int = DEFAULT_MAX_PROFILESETS,
    force_resim: bool = False,
    cache_path: Path = DEFAULT_CACHE_PATH,
    sim_dps: float | None = None,
    simc_json_path: Path | None = None,
    cfg: dict[str, object] | None = None,
    llm_cache_path: Path = DEFAULT_LLM_CACHE_PATH,
    gemini_file: Path = DEFAULT_GEMINI_ANALYSIS_PATH,
) -> None:
    sv_talents = parse_saved_variables_talents(saved_vars)
    sv_char_name = str(sv_talents.get("char_name", "") or "")
    sv_spec_id = sv_talents.get("spec_id")
    if not str(summary.get("char_name") or "").strip():
        fallback_char = extract_char_name(str(summary.get("player", "") or "")) or sv_char_name
        summary["char_name"] = fallback_char
        if not str(summary.get("player", "") or "").strip() and fallback_char:
            summary["player"] = fallback_char
    if summary.get("spec_id") is None and isinstance(sv_spec_id, int):
        summary["spec_id"] = sv_spec_id
    if not summary.get("scenario_hint"):
        summary["scenario_hint"] = infer_scenario_hint(str(summary.get("target", "")))
    if not summary.get("build_hash") and sv_talents.get("build_hash"):
        summary["build_hash"] = str(sv_talents["build_hash"])
    if not summary.get("talent_string") and sv_talents.get("talent_string"):
        summary["talent_string"] = str(sv_talents["talent_string"])
    if not summary.get("talent_spell_ids") and isinstance(sv_talents.get("talent_spell_ids"), list):
        summary["talent_spell_ids"] = list(sv_talents["talent_spell_ids"])

    prev, matched = _load_previous_pull(summary, pulls_history_path, last_pull_path)
    if prev is not None:
        summary["delta_vs_prev"] = compute_delta_vs_prev(summary, prev, matched)

    save_last_pull(last_pull_path, summary)
    append_pull_history(pulls_history_path, summary)

    delta_info = ""
    delta = summary.get("delta_vs_prev")
    if isinstance(delta, dict) and delta.get("dps_pct") is not None:
        sign = "+" if float(delta["dps_pct"]) >= 0 else ""
        delta_info = f" ({sign}{delta['dps_pct']}% vs prev)"

    who_char = str(summary.get("char_name") or "?")
    who_spec = summary.get("spec_id")
    who_label = f"{who_char} (spec {who_spec})" if who_spec is not None else who_char
    print(
        f"[PilouCoach] Poteau termine [{who_label}]: {summary['duration_s']}s | "
        f"DPS={summary['dps']}{delta_info} | hits={summary['hits']} (pets={summary.get('pet_hits', 0)}) | "
        f"owned={summary.get('owned_guids_count', 0)} | "
        f"gaps>1.6s={summary['gcd_gaps_gt_1_6s']} | max_gap={summary['max_gap_s']}s "
        f"-> {last_pull_path}"
    )

    effective_profile, simc_enabled = resolve_simc_for_pull(cfg, profile, summary.get("spec_id"))
    if not simc_enabled:
        print(
            f"[PilouCoach] Aucun profil .simc configure pour spec={summary.get('spec_id')} "
            "-> delta SimC desactive (mode analyse rotation/trous uniquement)."
        )
    else:
        ensure_simc_build_reference(
            summary,
            simc_exe=simc_exe,
            profile_path=effective_profile,
            cfg=cfg,
            force_resim=force_resim,
        )

    pulls = load_pulls_jsonl(pulls_history_path)
    simc_ref, simc_ref_meta = _resolve_simc_ref(simc_json_path, pull=summary, cfg=cfg) if simc_enabled else (None, None)
    compact_debrief = f"Pull poteau {summary['duration_s']}s | DPS {summary['dps']}{delta_info}"
    if pulls:
        pre_data = parse_data_lua(out_data)
        pre_analysis = analyze_pull_record(
            pulls,
            len(pulls) - 1,
            pre_data,
            sim_dps_override=sim_dps if simc_enabled else None,
            simc_ref=simc_ref,
            simc_enabled=simc_enabled,
            simc_ref_meta=simc_ref_meta,
        )
        compact_debrief = format_compact_debrief(pre_analysis)

    run_simc_update(
        saved_vars=saved_vars,
        out_data=out_data,
        last_pull_path=last_pull_path,
        simc_exe=simc_exe if simc_enabled else None,
        profile=effective_profile if simc_enabled else None,
        debrief=compact_debrief,
        max_profilesets=simc_max_profilesets,
        force_resim=force_resim,
        cache_path=cache_path,
    )

    analyze_pulls_history(
        pulls_history_path,
        out_data,
        sim_dps=sim_dps,
        show_all=False,
        simc_json_path=simc_json_path,
        coach_enabled=coach_enabled,
        cfg=cfg,
        llm_cache_path=llm_cache_path,
        gemini_file=gemini_file,
        default_profile=profile,
    )


def _pull_dedup_key(record: dict[str, object]) -> tuple[str, str, str, str, int]:
    return (
        str(record.get("mode", "")),
        str(record.get("target", "")),
        str(record.get("started_at", "")),
        str(record.get("ended_at", "")),
        int(record.get("total_damage", 0) or 0),
    )


def reprocess_combat_log(
    log_path: Path,
    player_name: str | None,
    idle_timeout_s: float,
    last_pull_path: Path,
    pulls_history_path: Path,
    saved_vars: Path,
    out_data: Path,
    simc_exe: Path | None,
    profile: Path | None,
    coach_enabled: bool,
    simc_max_profilesets: int,
    force_resim: bool,
    cache_path: Path,
    sim_dps: float | None,
    simc_json_path: Path | None,
    cfg: dict[str, object] | None,
    llm_cache_path: Path,
    gemini_file: Path,
) -> int:
    """Re-parse a combat log file and append any missing pulls (deduplicated)."""
    resolved = resolve_latest_combat_log(log_path)
    if not resolved.exists():
        print(f"[PilouCoach] Retraitement impossible : fichier introuvable ({resolved})", file=sys.stderr)
        return 0

    sv_talents = parse_saved_variables_talents(saved_vars)
    sv_char_name, sv_spec_id = extract_saved_vars_identity(saved_vars)
    print(f"[PilouCoach] Retraitement du combat log : {resolved}")
    sessions = parse_file_full(
        resolved,
        player_name=player_name,
        idle_timeout_s=idle_timeout_s,
        spec_id=sv_spec_id,
        char_name=sv_char_name or None,
    )
    existing = load_pulls_jsonl(pulls_history_path)
    seen_keys = {_pull_dedup_key(p) for p in existing}

    added = 0
    skipped = 0
    last_added: dict[str, object] | None = None
    for summary in sessions:
        if not str(summary.get("char_name") or "").strip():
            summary["char_name"] = extract_char_name(str(summary.get("player", "") or "")) or sv_char_name
        if summary.get("spec_id") is None and sv_spec_id is not None:
            summary["spec_id"] = sv_spec_id
        if not summary.get("build_hash") and sv_talents.get("build_hash"):
            summary["build_hash"] = str(sv_talents["build_hash"])
        if not summary.get("talent_string") and sv_talents.get("talent_string"):
            summary["talent_string"] = str(sv_talents["talent_string"])
        if not summary.get("talent_spell_ids") and isinstance(sv_talents.get("talent_spell_ids"), list):
            summary["talent_spell_ids"] = list(sv_talents["talent_spell_ids"])
        key = _pull_dedup_key(summary)
        if key in seen_keys:
            skipped += 1
            continue
        prev, matched = _load_previous_pull(summary, pulls_history_path, last_pull_path)
        if prev is not None:
            summary["delta_vs_prev"] = compute_delta_vs_prev(summary, prev, matched)
        save_last_pull(last_pull_path, summary)
        append_pull_history(pulls_history_path, summary)
        seen_keys.add(key)
        added += 1
        last_added = summary
        pull_type = format_pull_type_title(str(summary.get("mode", "poteau")))
        print(
            f"[PilouCoach] [{pull_type}] Pull ajoute : {summary.get('started_at', '?')} | "
            f"{summary.get('char_name', '?')} (spec={summary.get('spec_id')}) | "
            f"{summary.get('duration_s', 0.0)}s | DPS={summary.get('dps', 0.0)}"
        )

    print(
        f"[PilouCoach] Retraitement termine : {len(sessions)} pull(s) lus | "
        f"{added} ajoute(s) | {skipped} deja present(s)"
    )

    if last_added is not None:
        effective_profile, simc_enabled = resolve_simc_for_pull(cfg, profile, last_added.get("spec_id"))
        if simc_enabled:
            ensure_simc_build_reference(
                last_added,
                simc_exe=simc_exe,
                profile_path=effective_profile,
                cfg=cfg,
                force_resim=force_resim,
            )
        pulls = load_pulls_jsonl(pulls_history_path)
        simc_ref, simc_ref_meta = _resolve_simc_ref(simc_json_path, pull=last_added, cfg=cfg) if simc_enabled else (None, None)
        compact_debrief = f"Pull {last_added.get('duration_s', 0.0)}s | DPS {last_added.get('dps', 0.0)}"
        if pulls:
            pre_data = parse_data_lua(out_data)
            pre_analysis = analyze_pull_record(
                pulls,
                len(pulls) - 1,
                pre_data,
                sim_dps_override=sim_dps if simc_enabled else None,
                simc_ref=simc_ref,
                simc_enabled=simc_enabled,
                simc_ref_meta=simc_ref_meta,
            )
            compact_debrief = format_compact_debrief(pre_analysis)
        run_simc_update(
            saved_vars=saved_vars,
            out_data=out_data,
            last_pull_path=last_pull_path,
            simc_exe=simc_exe if simc_enabled else None,
            profile=effective_profile if simc_enabled else None,
            debrief=compact_debrief,
            max_profilesets=simc_max_profilesets,
            force_resim=force_resim,
            cache_path=cache_path,
        )
        analyze_pulls_history(
            pulls_history_path,
            out_data,
            sim_dps=sim_dps,
            show_all=False,
            simc_json_path=simc_json_path,
            coach_enabled=coach_enabled,
            cfg=cfg,
            llm_cache_path=llm_cache_path,
            gemini_file=gemini_file,
            default_profile=profile,
        )
    return added


def watch_loop(args: argparse.Namespace, cfg: dict[str, object] | None = None) -> None:
    configured_log: Path = args.log
    saved_vars: Path = args.saved_vars
    out_data: Path = args.out_data
    last_pull_path: Path = args.last_pull
    pulls_history_path: Path = args.pulls_history
    simc_exe: Path | None = args.simc_exe
    profile: Path | None = args.profile
    simc_max_profilesets: int = args.simc_max_profilesets
    force_resim: bool = args.force_resim
    cache_path: Path = args.simc_cache
    sim_dps: float | None = args.sim_dps
    simc_json_path: Path | None = args.simc_json
    llm_cache_path: Path = args.llm_cache
    gemini_file: Path = args.gemini_file
    poll_interval: float = args.poll_interval

    last_pull_path.parent.mkdir(parents=True, exist_ok=True)
    pulls_history_path.parent.mkdir(parents=True, exist_ok=True)

    wow_dir = Path(str(cfg.get("wow_dir", DEFAULT_WOW_DIR))) if isinstance(cfg, dict) else DEFAULT_WOW_DIR
    saved_vars = resolve_latest_saved_vars(saved_vars, wow_dir)
    sv_char_name, sv_spec_id = extract_saved_vars_identity(saved_vars)

    tracker = PoteauTracker(
        player_name=args.player,
        idle_timeout_s=args.idle_timeout,
        spec_id=sv_spec_id,
        char_name=sv_char_name or None,
    )

    active_log = resolve_latest_combat_log(configured_log)
    last_sv_mtime: float | None = saved_vars.stat().st_mtime if saved_vars.exists() else None
    offset: int = active_log.stat().st_size if active_log.exists() else 0

    player_label = args.player if args.player else f"auto-detection (SV: {sv_char_name or 'aucun'}, spec={sv_spec_id})"
    print("[PilouCoach] Daemon demarre (mode 0 token)")
    print(f"  Joueur       : {player_label}")
    print(f"  Combat log   : {active_log} (seek fin offset={offset})")
    print(f"  SavedVars    : {saved_vars}")
    print(f"  Data.lua     : {out_data}")
    print(f"  last_pull    : {last_pull_path}")
    print(f"  pulls.jsonl  : {pulls_history_path}")
    print(f"  simc_exe     : {simc_exe if simc_exe else '(non configure -> passthrough)'}")
    print(f"  simc_max_ps  : {simc_max_profilesets}")
    print(f"  simc_cache   : {cache_path}")
    print(f"  force_resim  : {'ON' if force_resim else 'OFF'}")
    print(f"  idle_s       : {args.idle_timeout}")
    llm_cfg = resolve_llm_config(cfg) if args.coach else None
    llm_label = f"ON ({llm_cfg['model']})" if llm_cfg else ("ON (non configure -> 0 token)" if args.coach else "OFF (defaut)")
    print(f"  --coach      : {llm_label}")
    print(f"  llm_cache    : {llm_cache_path}")
    print(f"  gemini_file  : {gemini_file}")

    try:
        while True:
            # 0) Auto-switch to a newer WoWCombatLog-*.txt if one appears
            latest_log = resolve_latest_combat_log(configured_log)
            if latest_log != active_log:
                active_log = latest_log
                offset = 0
                print(f"[PilouCoach] Nouveau combat log detecte: {active_log}")

            # 1) Streaming tail on active combat log
            if active_log.exists():
                current_size = active_log.stat().st_size
                if current_size < offset:
                    offset = 0
                if current_size > offset:
                    with active_log.open("r", encoding="utf-8", errors="ignore") as f:
                        f.seek(offset, 0)
                        while True:
                            line = f.readline()
                            if not line:
                                break
                            finished = tracker.feed_line(line)
                            if finished is not None:
                                handle_pull_finished(
                                    finished,
                                    last_pull_path,
                                    pulls_history_path,
                                    saved_vars,
                                    out_data,
                                    simc_exe,
                                    profile,
                                    args.coach,
                                    simc_max_profilesets,
                                    force_resim,
                                    cache_path,
                                    sim_dps,
                                    simc_json_path,
                                    cfg,
                                    llm_cache_path,
                                    gemini_file,
                                )
                        offset = f.tell()

            # 2) Flush active pull if idle timeout elapsed
            flushed = tracker.flush()
            if flushed is not None:
                handle_pull_finished(
                    flushed,
                    last_pull_path,
                    pulls_history_path,
                    saved_vars,
                    out_data,
                    simc_exe,
                    profile,
                    args.coach,
                    simc_max_profilesets,
                    force_resim,
                    cache_path,
                    sim_dps,
                    simc_json_path,
                    cfg,
                    llm_cache_path,
                    gemini_file,
                )

            # 3) Detect SavedVariables mtime change -> refresh identity + trigger simc_runner.py
            if saved_vars.exists():
                current_mtime = saved_vars.stat().st_mtime
                if last_sv_mtime is None or current_mtime > last_sv_mtime:
                    last_sv_mtime = current_mtime
                    new_char_name, new_spec_id = extract_saved_vars_identity(saved_vars)
                    if new_spec_id is not None:
                        tracker.spec_id = new_spec_id
                    if tracker.auto_detect_player and not tracker.active and new_char_name:
                        tracker.char_name = new_char_name
                    effective_profile, simc_enabled = resolve_simc_for_pull(cfg, profile, new_spec_id)
                    print(
                        f"[PilouCoach] Changement detecte dans {saved_vars.name} "
                        f"(char={new_char_name or '?'}, spec={new_spec_id}) -> simc_runner.py"
                    )
                    run_simc_update(
                        saved_vars,
                        out_data,
                        last_pull_path,
                        simc_exe if simc_enabled else None,
                        effective_profile if simc_enabled else None,
                        max_profilesets=simc_max_profilesets,
                        force_resim=force_resim,
                        cache_path=cache_path,
                    )

            time.sleep(poll_interval)
    except KeyboardInterrupt:
        print("\n[PilouCoach] Arret demande.")
        final = tracker.finalize()
        if final is not None:
            handle_pull_finished(
                final,
                last_pull_path,
                pulls_history_path,
                saved_vars,
                out_data,
                simc_exe,
                profile,
                args.coach,
                simc_max_profilesets,
                force_resim,
                cache_path,
                sim_dps,
                simc_json_path,
                cfg,
                llm_cache_path,
                gemini_file,
            )


def build_parser(cfg: dict[str, object]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Watchdog PilouCoach (streaming WoWCombatLog*.txt + suivi SavedVariables)."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG,
        help="Chemin optionnel vers daemon/config.json",
    )
    parser.add_argument(
        "--player",
        type=str,
        default=str(cfg.get("player", "") or "").strip() or None,
        help="Nom (ou prefixe) du personnage suivi (defaut: auto-detection)",
    )
    parser.add_argument(
        "--log",
        "--combat-log",
        dest="log",
        type=Path,
        default=Path(str(cfg.get("combat_log", DEFAULT_COMBAT_LOG))),
        help=f"Chemin vers WoWCombatLog.txt, WoWCombatLog-*.txt ou dossier Logs (defaut: {DEFAULT_COMBAT_LOG})",
    )
    parser.add_argument(
        "--saved-vars",
        type=Path,
        default=Path(str(cfg.get("saved_vars", DEFAULT_SAVED_VARS))),
        help=f"Chemin vers SavedVariables/PilouCoach.lua (defaut: {DEFAULT_SAVED_VARS})",
    )
    parser.add_argument(
        "--out-data",
        type=Path,
        default=Path(str(cfg.get("out_data", DEFAULT_OUT_DATA))),
        help=f"Chemin vers addon/PilouCoach/Data.lua (defaut: {DEFAULT_OUT_DATA})",
    )
    parser.add_argument(
        "--last-pull",
        type=Path,
        default=Path(str(cfg.get("last_pull", DEFAULT_LAST_PULL))),
        help=f"Chemin de sortie JSON du dernier pull (defaut: {DEFAULT_LAST_PULL})",
    )
    parser.add_argument(
        "--pulls-history",
        type=Path,
        default=Path(str(cfg.get("pulls_history", DEFAULT_PULLS_HISTORY))),
        help=f"Chemin de l'historique append-only JSONL (defaut: {DEFAULT_PULLS_HISTORY})",
    )
    parser.add_argument(
        "--simc-exe",
        type=Path,
        default=Path(str(cfg["simc_exe"])) if cfg.get("simc_exe") else None,
        help="Chemin optionnel vers simc.exe",
    )
    parser.add_argument(
        "--profile",
        type=Path,
        default=Path(str(cfg["profile"])) if cfg.get("profile") else None,
        help="Chemin optionnel vers le profil .simc par defaut",
    )
    parser.add_argument(
        "--simc-max-profilesets",
        type=int,
        default=int(cfg.get("simc_max_profilesets", DEFAULT_MAX_PROFILESETS)),
        help=(
            f"Plafond de profilesets SimC lances par le watcher automatique "
            f"(<= 0 = illimite, defaut: {DEFAULT_MAX_PROFILESETS})"
        ),
    )
    parser.add_argument(
        "--simc-cache",
        "--cache-path",
        dest="simc_cache",
        type=Path,
        default=Path(str(cfg.get("simc_cache", DEFAULT_CACHE_PATH))),
        help=f"Chemin vers le cache JSON SimC (defaut: {DEFAULT_CACHE_PATH})",
    )
    parser.add_argument(
        "--sim-dps",
        type=float,
        default=float(cfg["sim_dps"]) if cfg.get("sim_dps") else None,
        help="DPS de reference SimC optionnel pour l'ecart vs sim.",
    )
    parser.add_argument(
        "--simc-json",
        type=Path,
        default=Path(str(cfg["simc_json"])) if cfg.get("simc_json") else None,
        help="Chemin optionnel vers un rapport json2 SimC (ex: _test_out.json).",
    )
    parser.add_argument(
        "--llm-cache",
        type=Path,
        default=Path(str(cfg.get("llm_cache", DEFAULT_LLM_CACHE_PATH))),
        help=f"Chemin vers le cache JSON des reponses LLM (defaut: {DEFAULT_LLM_CACHE_PATH}).",
    )
    parser.add_argument(
        "--gemini-file",
        type=Path,
        default=Path(str(cfg.get("gemini_file", DEFAULT_GEMINI_ANALYSIS_PATH))),
        help=f"Fichier JSON compact exporte pour analyse par Gemini (defaut: {DEFAULT_GEMINI_ANALYSIS_PATH}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=False,
        help="Avec --analyze-pulls, affiche le JSON enrichi au lieu du texte.",
    )
    parser.add_argument(
        "--reprocess-log",
        type=Path,
        default=None,
        help="Retraite un fichier WoWCombatLog-*.txt complet et ajoute les pulls manquants (dedoublonnes).",
    )
    parser.add_argument(
        "--reprocess-latest",
        action="store_true",
        default=False,
        help="Retraite le dernier WoWCombatLog-*.txt detecte et ajoute les pulls manquants (dedoublonnes).",
    )
    parser.add_argument(
        "--analyze-pulls",
        action="store_true",
        default=False,
        help="Analyse pulls.jsonl a la demande, affiche le resume coach et le rapport de cache puis quitte.",
    )
    parser.add_argument(
        "--all-pulls",
        action="store_true",
        default=False,
        help="Avec --analyze-pulls, affiche le resume pour chaque pull de pulls.jsonl.",
    )
    parser.add_argument(
        "--refresh-simc",
        action="store_true",
        default=False,
        help="Avec --analyze-pulls, lance aussi simc_runner.py (--simc-max-profilesets et simc_cache.json).",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=float(cfg.get("idle_timeout_s", 6.0)),
        help="Delai d'inactivite (s) avant cloture d'un pull poteau (defaut: 6.0)",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=float(cfg.get("poll_interval_s", 0.5)),
        help="Intervalle de polling (s) (defaut: 0.5)",
    )
    parser.add_argument(
        "--force-resim",
        action="store_true",
        default=False,
        help="Transmet --force-resim a simc_runner.py pour invalider le cache SimC.",
    )
    parser.add_argument(
        "--coach",
        action="store_true",
        default=False,
        help="Active le hook coaching (desactive par defaut pour 0 token).",
    )
    parser.add_argument(
        "--simc-build",
        action="store_true",
        default=False,
        help="Relance SimC sur le build actif (talents SavedVariables) et met a jour simc_ref_cache.json.",
    )
    parser.add_argument(
        "--scenario",
        choices=["st", "aoe", "both"],
        default="both",
        help="Scenario pour --simc-build (st, aoe, both; defaut: both).",
    )
    parser.add_argument(
        "--request",
        type=Path,
        default=None,
        help="Fichier JSON optionnel exporte par PilouCoachWeb (simc_build_request.json).",
    )
    parser.add_argument(
        "--spec",
        type=int,
        default=None,
        help="Spec ID optionnel pour --simc-build (ex: 266).",
    )
    parser.add_argument(
        "--build-hash",
        type=str,
        default="",
        help="build_hash optionnel pour --simc-build (ex: 404acfd8).",
    )
    return parser


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    known, _ = pre.parse_known_args()
    cfg = load_config(known.config)

    parser = build_parser(cfg)
    args = parser.parse_args()
    if args.simc_build:
        req_data: dict[str, Any] = {}
        if args.request is not None and args.request.is_file():
            try:
                loaded_req = json.loads(args.request.read_text(encoding="utf-8-sig"))
                if isinstance(loaded_req, dict):
                    req_data = loaded_req
            except (OSError, json.JSONDecodeError) as exc:
                print(f"[PilouCoach] Avertissement lecture --request {args.request}: {exc}")
        elif args.request is not None:
            print(f"[PilouCoach] Info: --request introuvable ({args.request}), repli sur SavedVariables.")

        wow_dir = Path(str(cfg.get("wow_dir", DEFAULT_WOW_DIR))) if isinstance(cfg, dict) else DEFAULT_WOW_DIR
        sv_path = resolve_latest_saved_vars(args.saved_vars, wow_dir)
        talents = parse_saved_variables_talents(sv_path)
        req_spec = req_data.get("spec_id")
        spec_id = (
            args.spec
            if args.spec is not None
            else (int(req_spec) if isinstance(req_spec, (int, float)) and not isinstance(req_spec, bool) else talents.get("spec_id"))
        )
        req_talent = str(req_data.get("talent_string") or "").strip()
        sv_talent = str(talents.get("talent_string", "") or "").strip()
        is_sample_talent = (
            not req_talent
            or req_talent.endswith("==")
            or req_talent.startswith("CoQA/8d0zP3x")
            or req_talent.startswith("CoQA/genericSimcRef")
        )
        if is_sample_talent and sv_talent:
            if req_talent:
                print("[PilouCoach] Info: talent_string de démo ignoré dans --request, utilisation des SavedVariables.")
            talent_string = sv_talent
        else:
            talent_string = req_talent or sv_talent

        req_hash = str(args.build_hash or req_data.get("build_hash") or "").strip()
        sv_hash = str(talents.get("build_hash", "") or "").strip()
        if (not req_hash or req_hash.lower().startswith("demo-")) and sv_hash:
            build_hash = sv_hash
        else:
            build_hash = req_hash or sv_hash
        buffs_detected = req_data.get("buffs_detected") if isinstance(req_data.get("buffs_detected"), dict) else None
        eff_profile, _ = resolve_simc_for_pull(cfg, args.profile, spec_id)
        ref_cache_path = Path(str(cfg.get("simc_ref_cache", DEFAULT_REF_CACHE_PATH))) if isinstance(cfg, dict) else DEFAULT_REF_CACHE_PATH
        res = run_simc_build_reference(
            simc_exe=args.simc_exe,
            profile_path=eff_profile or args.profile,
            scenario=args.scenario,
            talent_string=talent_string,
            build_hash=build_hash,
            spec_id=int(spec_id) if isinstance(spec_id, int) else None,
            ref_cache_path=ref_cache_path,
            force_resim=args.force_resim,
            buffs_detected=buffs_detected,
        )
        export_simc_ref_bundle(
            ref_cache_path=ref_cache_path,
            export_path=DEFAULT_REF_EXPORT_PATH,
            preferred_build_hash=build_hash or None,
            preferred_scenario=args.scenario,
            profile_path=eff_profile or args.profile,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    if args.reprocess_log is not None or args.reprocess_latest:
        target_log = args.reprocess_log if args.reprocess_log is not None else args.log
        reprocess_combat_log(
            log_path=target_log,
            player_name=args.player,
            idle_timeout_s=args.idle_timeout,
            last_pull_path=args.last_pull,
            pulls_history_path=args.pulls_history,
            saved_vars=args.saved_vars,
            out_data=args.out_data,
            simc_exe=args.simc_exe,
            profile=args.profile,
            coach_enabled=args.coach,
            simc_max_profilesets=args.simc_max_profilesets,
            force_resim=args.force_resim,
            cache_path=args.simc_cache,
            sim_dps=args.sim_dps,
            simc_json_path=args.simc_json,
            cfg=cfg,
            llm_cache_path=args.llm_cache,
            gemini_file=args.gemini_file,
        )
        return
    if args.analyze_pulls:
        if args.refresh_simc:
            pulls = load_pulls_jsonl(args.pulls_history)
            simc_ref, simc_ref_meta = _resolve_simc_ref(args.simc_json, pull=(pulls[-1] if pulls else None), cfg=cfg)
            debrief = None
            if pulls:
                pre_data = parse_data_lua(args.out_data)
                pre_analysis = analyze_pull_record(
                    pulls,
                    len(pulls) - 1,
                    pre_data,
                    sim_dps_override=args.sim_dps,
                    simc_ref=simc_ref,
                    simc_ref_meta=simc_ref_meta,
                )
                debrief = format_compact_debrief(pre_analysis)
            run_simc_update(
                saved_vars=args.saved_vars,
                out_data=args.out_data,
                last_pull_path=args.last_pull,
                simc_exe=args.simc_exe if (not pulls or resolve_simc_for_pull(cfg, args.profile, pulls[-1].get("spec_id"))[1]) else None,
                profile=(resolve_simc_for_pull(cfg, args.profile, pulls[-1].get("spec_id"))[0] if pulls else args.profile),
                debrief=debrief,
                max_profilesets=args.simc_max_profilesets,
                force_resim=args.force_resim,
                cache_path=args.simc_cache,
            )
            analyze_pulls_history(
                args.pulls_history,
                args.out_data,
                sim_dps=args.sim_dps,
                show_all=args.all_pulls,
                simc_json_path=args.simc_json,
                coach_enabled=args.coach,
                cfg=cfg,
                llm_cache_path=args.llm_cache,
                gemini_file=args.gemini_file,
                as_json=args.json,
                default_profile=args.profile,
            )
        else:
            analyze_pulls_history(
                args.pulls_history,
                args.out_data,
                sim_dps=args.sim_dps,
                show_all=args.all_pulls,
                simc_json_path=args.simc_json,
                coach_enabled=args.coach,
                cfg=cfg,
                llm_cache_path=args.llm_cache,
                gemini_file=args.gemini_file,
                as_json=args.json,
                default_profile=args.profile,
            )
            if not args.json:
                print(format_cache_status_from_file(args.simc_cache))
        return
    watch_loop(args, cfg=cfg)


if __name__ == "__main__":
    main()
