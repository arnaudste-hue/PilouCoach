from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from log_parser import PoteauTracker, parse_file_full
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
    DEFAULT_SIMC_JSON,
    analyze_pull_record,
    build_llm_payload,
    format_cache_status_from_file,
    format_coach_summary,
    format_compact_debrief,
    format_pull_type_title,
    load_pulls_jsonl,
    load_simc_reference,
    parse_data_lua,
)
from simc_runner import DEFAULT_CACHE_PATH, DEFAULT_MAX_PROFILESETS, write_atomic_utf8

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


def append_pull_history(history_path: Path, summary: dict[str, object]) -> None:
    history_path.parent.mkdir(parents=True, exist_ok=True)
    compact = {
        "mode": summary.get("mode", "poteau"),
        "player": summary.get("player", ""),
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


def _resolve_simc_ref(simc_json_path: Path | None) -> dict[str, object] | None:
    if simc_json_path:
        return load_simc_reference(simc_json_path)
    if DEFAULT_SIMC_JSON.exists():
        return load_simc_reference(DEFAULT_SIMC_JSON)
    return None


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
) -> dict[str, object] | None:
    pulls = load_pulls_jsonl(pulls_history_path)
    if not pulls:
        print(f"[Coach] Aucun pull trouvé dans {pulls_history_path}")
        return None
    data_lua = parse_data_lua(out_data)
    simc_ref = _resolve_simc_ref(simc_json_path)
    indices = range(len(pulls)) if show_all else [len(pulls) - 1]
    analyses: list[dict[str, object]] = []
    for idx in indices:
        analysis = analyze_pull_record(
            pulls,
            idx,
            data_lua,
            sim_dps_override=sim_dps,
            simc_ref=simc_ref,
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
            llm_result = request_llm_advice(
                build_llm_payload(analysis),
                cfg=cfg,
                cache_path=llm_cache_path,
            )
            last_llm_result = llm_result
            if llm_result is not None:
                print(format_llm_output(llm_result))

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

    print(
        f"[PilouCoach] Poteau termine: {summary['duration_s']}s | "
        f"DPS={summary['dps']}{delta_info} | hits={summary['hits']} (pets={summary.get('pet_hits', 0)}) | "
        f"owned={summary.get('owned_guids_count', 0)} | "
        f"gaps>1.6s={summary['gcd_gaps_gt_1_6s']} | max_gap={summary['max_gap_s']}s "
        f"-> {last_pull_path}"
    )

    pulls = load_pulls_jsonl(pulls_history_path)
    simc_ref = _resolve_simc_ref(simc_json_path)
    compact_debrief = f"Pull poteau {summary['duration_s']}s | DPS {summary['dps']}{delta_info}"
    if pulls:
        pre_data = parse_data_lua(out_data)
        pre_analysis = analyze_pull_record(
            pulls,
            len(pulls) - 1,
            pre_data,
            sim_dps_override=sim_dps,
            simc_ref=simc_ref,
        )
        compact_debrief = format_compact_debrief(pre_analysis)

    run_simc_update(
        saved_vars=saved_vars,
        out_data=out_data,
        last_pull_path=last_pull_path,
        simc_exe=simc_exe,
        profile=profile,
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
    player_name: str,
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

    print(f"[PilouCoach] Retraitement du combat log : {resolved}")
    sessions = parse_file_full(resolved, player_name=player_name, idle_timeout_s=idle_timeout_s)
    existing = load_pulls_jsonl(pulls_history_path)
    seen_keys = {_pull_dedup_key(p) for p in existing}

    added = 0
    skipped = 0
    last_added: dict[str, object] | None = None
    for summary in sessions:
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
            f"{summary.get('duration_s', 0.0)}s | DPS={summary.get('dps', 0.0)}"
        )

    print(
        f"[PilouCoach] Retraitement termine : {len(sessions)} pull(s) lus | "
        f"{added} ajoute(s) | {skipped} deja present(s)"
    )

    if last_added is not None:
        pulls = load_pulls_jsonl(pulls_history_path)
        simc_ref = _resolve_simc_ref(simc_json_path)
        compact_debrief = f"Pull {last_added.get('duration_s', 0.0)}s | DPS {last_added.get('dps', 0.0)}"
        if pulls:
            pre_data = parse_data_lua(out_data)
            pre_analysis = analyze_pull_record(
                pulls,
                len(pulls) - 1,
                pre_data,
                sim_dps_override=sim_dps,
                simc_ref=simc_ref,
            )
            compact_debrief = format_compact_debrief(pre_analysis)
        run_simc_update(
            saved_vars=saved_vars,
            out_data=out_data,
            last_pull_path=last_pull_path,
            simc_exe=simc_exe,
            profile=profile,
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

    tracker = PoteauTracker(
        player_name=args.player,
        idle_timeout_s=args.idle_timeout,
    )

    active_log = resolve_latest_combat_log(configured_log)
    last_sv_mtime: float | None = saved_vars.stat().st_mtime if saved_vars.exists() else None
    offset: int = active_log.stat().st_size if active_log.exists() else 0

    print("[PilouCoach] Daemon demarre (mode 0 token)")
    print(f"  Joueur       : {args.player}")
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

            # 3) Detect SavedVariables mtime change -> trigger simc_runner.py
            if saved_vars.exists():
                current_mtime = saved_vars.stat().st_mtime
                if last_sv_mtime is None or current_mtime > last_sv_mtime:
                    last_sv_mtime = current_mtime
                    print(f"[PilouCoach] Changement detecte dans {saved_vars.name} -> simc_runner.py")
                    run_simc_update(
                        saved_vars,
                        out_data,
                        last_pull_path,
                        simc_exe,
                        profile,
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
        default=str(cfg.get("player", "Piloufä")),
        help="Nom (ou prefixe) du personnage suivi (defaut: Piloufä)",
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
        help="Chemin optionnel vers le profil .simc de Pilou",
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
            simc_ref = _resolve_simc_ref(args.simc_json)
            debrief = None
            if pulls:
                pre_data = parse_data_lua(args.out_data)
                pre_analysis = analyze_pull_record(
                    pulls,
                    len(pulls) - 1,
                    pre_data,
                    sim_dps_override=args.sim_dps,
                    simc_ref=simc_ref,
                )
                debrief = format_compact_debrief(pre_analysis)
            run_simc_update(
                saved_vars=args.saved_vars,
                out_data=args.out_data,
                last_pull_path=args.last_pull,
                simc_exe=args.simc_exe,
                profile=args.profile,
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
            )
            if not args.json:
                print(format_cache_status_from_file(args.simc_cache))
        return
    watch_loop(args, cfg=cfg)


if __name__ == "__main__":
    main()
