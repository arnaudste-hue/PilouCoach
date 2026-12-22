from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LAST_PULL = PROJECT_ROOT / "history" / "last_pull.json"
DEFAULT_CACHE_PATH = Path(__file__).resolve().parent / "simc_cache.json"
DEFAULT_REF_CACHE_PATH = Path(__file__).resolve().parent / "simc_ref_cache.json"
DEFAULT_ST_JSON = PROJECT_ROOT / "_test_out.json"
DEFAULT_AOE_JSON = PROJECT_ROOT / "_test_out_aoe.json"
DEFAULT_MAX_PROFILESETS = 15
DEFAULT_TIMEOUT_S = 300
DEFAULT_MAX_RETRIES = 5
CACHE_VERSION = 1
REF_CACHE_VERSION = 1
BAD_PROFILESET_RE = re.compile(r"Profileset 'item_(\d+)'")

EQUIP_LOC_TO_SIMC_SLOT: dict[str, str] = {
    "INVTYPE_TRINKET": "trinket1",
    "INVTYPE_FINGER": "finger1",
    "INVTYPE_HEAD": "head",
    "INVTYPE_NECK": "neck",
    "INVTYPE_SHOULDER": "shoulder",
    "INVTYPE_CLOAK": "back",
    "INVTYPE_CHEST": "chest",
    "INVTYPE_ROBE": "chest",
    "INVTYPE_WRIST": "wrist",
    "INVTYPE_HAND": "hands",
    "INVTYPE_WAIST": "waist",
    "INVTYPE_LEGS": "legs",
    "INVTYPE_FEET": "feet",
    "INVTYPE_2HWEAPON": "main_hand",
    "INVTYPE_WEAPON": "main_hand",
    "INVTYPE_WEAPONMAINHAND": "main_hand",
    "INVTYPE_HOLDABLE": "off_hand",
    "INVTYPE_WEAPONOFFHAND": "off_hand",
}


def _extract_lua_table_block(text: str, key: str) -> str | None:
    pattern = re.compile(rf'(?:\[\s*["\']{re.escape(key)}["\']\s*\]|\b{re.escape(key)}\b)\s*=\s*\{{')
    match = pattern.search(text)
    if not match:
        return None
    start = match.end()
    depth = 1
    in_string = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:idx]
    return None


def parse_saved_variables_bags(sv_path: Path) -> dict[int, dict[str, object]]:
    """Parse PilouCoachCharDB["bags"] tolerating flat [id]=ilvl and nested table formats."""
    if not sv_path.exists():
        return {}
    text = sv_path.read_text(encoding="utf-8-sig", errors="ignore")
    block = _extract_lua_table_block(text, "bags")
    if block is None:
        return {}

    bags: dict[int, dict[str, object]] = {}

    # Format A: [212444] = 626  or  ["212444"] = 626
    for item_id, ilvl in re.findall(r'\[\s*["\']?(\d+)["\']?\s*\]\s*=\s*(\d+)', block):
        iid, lv = int(item_id), int(ilvl)
        prev = bags.get(iid)
        prev_lv = int(prev["ilvl"]) if isinstance(prev, dict) else 0
        if lv > prev_lv:
            bags[iid] = {"ilvl": lv, "equipLoc": prev.get("equipLoc", "") if isinstance(prev, dict) else ""}

    # Format B: [212444] = { ["ilvl"] = 626, ["equipLoc"] = "INVTYPE_TRINKET" } (bracketed or bare keys)
    for item_id, sub_block in re.findall(r'\[\s*["\']?(\d+)["\']?\s*\]\s*=\s*\{([^{}]*)\}', block, re.S):
        ilvl_match = re.search(r'(?:\[\s*["\']ilvl["\']\s*\]|\bilvl\b)\s*=\s*(\d+)', sub_block)
        if not ilvl_match:
            continue
        equip_match = re.search(r'(?:\[\s*["\']equipLoc["\']\s*\]|\bequipLoc\b)\s*=\s*"([^"]*)"', sub_block)
        equip_loc = equip_match.group(1).strip() if equip_match else ""
        iid, lv = int(item_id), int(ilvl_match.group(1))
        prev = bags.get(iid)
        prev_lv = int(prev["ilvl"]) if isinstance(prev, dict) else 0
        prev_loc = str(prev.get("equipLoc", "")) if isinstance(prev, dict) else ""
        if lv > prev_lv:
            bags[iid] = {"ilvl": lv, "equipLoc": equip_loc or prev_loc}
        elif lv == prev_lv and equip_loc and not prev_loc:
            bags[iid] = {"ilvl": lv, "equipLoc": equip_loc}

    return bags


def _fix_mojibake(value: str) -> str:
    """Repair common UTF-8-decoded-as-latin1/cp1252 mojibake without altering valid UTF-8."""
    if not value:
        return value
    if not any(marker in value for marker in ("Ã", "Â", "â")):
        return value
    for enc in ("latin-1", "cp1252"):
        try:
            fixed = value.encode(enc).decode("utf-8")
            if fixed != value:
                return fixed
        except UnicodeError:
            continue
    return value


def _lua_escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\r", " ")
        .replace("\n", " ")
    )


def load_last_pull(last_pull_path: Path | None) -> dict[str, object] | None:
    if not last_pull_path or not last_pull_path.exists():
        return None
    try:
        raw = json.loads(last_pull_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None

    record: object = None
    if isinstance(raw, dict):
        record = raw
    elif isinstance(raw, list) and raw:
        for entry in reversed(raw):
            if isinstance(entry, dict):
                record = entry
                break
    if not isinstance(record, dict):
        return None

    summary: dict[str, object] = {
        "mode": str(record.get("mode", "poteau")),
        "target": _fix_mojibake(str(record.get("target", ""))),
        "endedAt": str(record.get("ended_at", "")),
        "duration": float(record.get("duration_s", 0.0) or 0.0),
        "dps": float(record.get("dps", 0.0) or 0.0),
        "hits": int(record.get("hits", 0) or 0),
        "gaps": int(record.get("gcd_gaps_gt_1_6s", 0) or 0),
        "maxGap": float(record.get("max_gap_s", 0.0) or 0.0),
    }

    delta = record.get("delta_vs_prev")
    if isinstance(delta, dict):
        if delta.get("dps") is not None:
            summary["deltaDps"] = float(delta["dps"])
        if delta.get("dps_pct") is not None:
            summary["deltaDpsPct"] = float(delta["dps_pct"])
        if delta.get("gcd_gaps_gt_1_6s") is not None:
            summary["deltaGaps"] = int(delta["gcd_gaps_gt_1_6s"])

    return summary


def format_data_lua(
    debrief: str,
    items: dict[int, dict[str, object]],
    last_pull: dict[str, object] | None = None,
    meta_mode: str = "passthrough",
    generated_at_iso: str | None = None,
) -> str:
    safe_debrief = _lua_escape(debrief)
    safe_mode = "simc" if meta_mode == "simc" else "passthrough"
    iso_ts = generated_at_iso or datetime.now().isoformat(timespec="seconds")
    lines = [
        "PilouCoachData = {",
        f"    generatedAt = {int(time.time())},",
        "    meta = {",
        f'        mode = "{safe_mode}",',
        f'        generatedAt = "{_lua_escape(iso_ts)}",',
        "    },",
        f'    debrief = "{safe_debrief}",',
    ]

    if last_pull is not None:
        lines.append("    lastPull = {")
        lines.append(f'        mode = "{_lua_escape(str(last_pull.get("mode", "")))}",')
        lines.append(f'        target = "{_lua_escape(_fix_mojibake(str(last_pull.get("target", ""))))}",')
        lines.append(f'        endedAt = "{_lua_escape(str(last_pull.get("endedAt", "")))}",')
        lines.append(f'        duration = {float(last_pull.get("duration", 0.0)):.2f},')
        lines.append(f'        dps = {float(last_pull.get("dps", 0.0)):.1f},')
        lines.append(f'        hits = {int(last_pull.get("hits", 0))},')
        lines.append(f'        gaps = {int(last_pull.get("gaps", 0))},')
        lines.append(f'        maxGap = {float(last_pull.get("maxGap", 0.0)):.2f},')
        if "deltaDps" in last_pull:
            lines.append(f'        deltaDps = {float(last_pull["deltaDps"]):.1f},')
        if "deltaDpsPct" in last_pull:
            lines.append(f'        deltaDpsPct = {float(last_pull["deltaDpsPct"]):.2f},')
        if "deltaGaps" in last_pull:
            lines.append(f'        deltaGaps = {int(last_pull["deltaGaps"])},')
        lines.append("    },")

    lines.append("    items = {")
    for item_id in sorted(items.keys()):
        entry = items[item_id]
        ilvl = int(entry["ilvl"])
        simulated = bool(entry.get("simulated", False))
        sim_str = "true" if simulated else "false"
        delta_raw = entry.get("deltaPct")
        if simulated and isinstance(delta_raw, (int, float)):
            delta_str = f"{float(delta_raw):.2f}"
        else:
            delta_str = "nil"
        lines.append(
            f"        [{item_id}] = {{ ilvl = {ilvl}, simulated = {sim_str}, deltaPct = {delta_str} }},"
        )
    lines.extend(["    },", "}", ""])
    return "\n".join(lines)


def write_atomic_utf8(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".data_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _normalize_bag_entry(entry: object) -> tuple[int, str]:
    if isinstance(entry, dict):
        ilvl = int(entry.get("ilvl", 0) or 0)
        equip_loc = str(entry.get("equipLoc", "") or "")
        return ilvl, equip_loc
    if isinstance(entry, (int, float)):
        return int(entry), ""
    return 0, ""


def _count_bags_with_slot(bags: dict[int, object]) -> int:
    count = 0
    for entry in bags.values():
        ilvl, equip_loc = _normalize_bag_entry(entry)
        if ilvl > 0 and equip_loc in EQUIP_LOC_TO_SIMC_SLOT:
            count += 1
    return count


def _passthrough_items(bags: dict[int, object]) -> dict[int, dict[str, object]]:
    return {
        item_id: {"ilvl": _normalize_bag_entry(entry)[0], "simulated": False, "deltaPct": None}
        for item_id, entry in bags.items()
    }


def parse_saved_variables_equipped_block(sv_path: Path | None) -> str:
    """Extract raw equipped Lua table block from SavedVariables if present."""
    if not sv_path or not sv_path.exists():
        return ""
    text = sv_path.read_text(encoding="utf-8-sig", errors="ignore")
    block = _extract_lua_table_block(text, "equipped")
    return block.strip() if block else ""


def parse_saved_variables_talents(sv_path: Path | None) -> dict[str, object]:
    """Extract talent_string, talent_spell_ids, spec_id, build_hash and char_name from SavedVariables."""
    result: dict[str, object] = {
        "char_name": "",
        "spec_id": None,
        "talent_string": "",
        "talent_spell_ids": [],
        "build_hash": "",
    }
    if not sv_path or "<" in str(sv_path) or not sv_path.exists():
        return result
    try:
        text = sv_path.read_text(encoding="utf-8-sig", errors="ignore")
    except OSError:
        return result

    m_player = re.search(r'(?:\[\s*["\']player["\']\s*\]|\bplayer\b)\s*=\s*"([^"]+)"', text)
    if m_player:
        raw_player = m_player.group(1).strip()
        result["char_name"] = raw_player.split("-", 1)[0].strip()
    if not result["char_name"]:
        parent_char = sv_path.parent.parent.name
        if parent_char and "<" not in parent_char and parent_char.lower() != "savedvariables":
            result["char_name"] = parent_char

    m_spec = re.search(
        r'(?:\[\s*["\'](?:spec_id|specID|specId)["\']\s*\]|\b(?:spec_id|specID|specId)\b)\s*=\s*(\d+)',
        text,
    )
    if m_spec:
        val = int(m_spec.group(1))
        if val > 0:
            result["spec_id"] = val

    m_tstr = re.search(
        r'(?:\[\s*["\']talent_string["\']\s*\]|\btalent_string\b)\s*=\s*"([^"]*)"',
        text,
    )
    if m_tstr:
        result["talent_string"] = m_tstr.group(1).strip()

    m_hash = re.search(
        r'(?:\[\s*["\']build_hash["\']\s*\]|\bbuild_hash\b)\s*=\s*"([^"]*)"',
        text,
    )
    if m_hash:
        result["build_hash"] = m_hash.group(1).strip()

    spell_block = _extract_lua_table_block(text, "talent_spell_ids")
    if spell_block:
        # Strip Lua line comments (e.g. "-- [1]" generated by WoW SavedVariables)
        clean_block = re.sub(r"--[^\r\n]*", "", spell_block)
        ids_set: set[int] = set()
        for num_s in re.findall(r"\b(\d+)\b", clean_block):
            try:
                num = int(num_s)
                if num > 0:
                    ids_set.add(num)
            except ValueError:
                continue
        result["talent_spell_ids"] = sorted(ids_set)

    if not result["build_hash"]:
        tstr = str(result["talent_string"])
        sids = result["talent_spell_ids"]
        if tstr or (isinstance(sids, list) and sids):
            seed = f"{result['spec_id'] or 0}:{tstr}" if tstr else f"{result['spec_id'] or 0}:{','.join(str(x) for x in sids)}"
            result["build_hash"] = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8]

    return result


ALLOWED_RAID_BUFF_OVERRIDES: frozenset[str] = frozenset({
    "arcane_intellect",
    "power_word_fortitude",
    "battle_shout",
    "mark_of_the_wild",
    "blessing_of_the_bronze",
    "skyfury",
    "chaos_brand",
    "mystic_touch",
    "hunters_mark",
})


def normalize_buffs_detected(buffs_detected: dict[str, object] | None) -> dict[str, object]:
    src = buffs_detected if isinstance(buffs_detected, dict) else {}
    raw_raid = src.get("raid_buffs")
    raid_buffs = sorted(
        {
            str(b).strip().lower()
            for b in raw_raid
            if isinstance(b, str) and str(b).strip().lower() in ALLOWED_RAID_BUFF_OVERRIDES
        }
    ) if isinstance(raw_raid, list) else []
    return {
        "bloodlust": bool(src.get("bloodlust", False)),
        "flask": bool(src.get("flask", False)),
        "food": bool(src.get("food", False)),
        "potion": bool(src.get("potion", False)),
        "augmentation": bool(src.get("augmentation", False)),
        "temporary_enchant": bool(src.get("temporary_enchant", False)),
        "raid_buffs": raid_buffs,
    }


def compute_buff_signature(buffs_detected: dict[str, object] | None) -> str:
    norm = normalize_buffs_detected(buffs_detected)
    has_any = (
        bool(norm["bloodlust"])
        or bool(norm["flask"])
        or bool(norm["food"])
        or bool(norm["potion"])
        or bool(norm["augmentation"])
        or bool(norm["temporary_enchant"])
        or bool(norm["raid_buffs"])
    )
    if not has_any:
        return "nobuff"
    payload = json.dumps(norm, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:8]


def build_simc_buff_options(buffs_detected: dict[str, object] | None) -> list[str]:
    """Return SimC options that disable every buff/consumable unless detected in the pull."""
    norm = normalize_buffs_detected(buffs_detected)
    opts: list[str] = [
        "optimal_raid=0",
        f"override.bloodlust={1 if norm['bloodlust'] else 0}",
    ]
    for buff_key in norm["raid_buffs"]:
        opts.append(f"override.{buff_key}=1")
    if not norm["flask"]:
        opts.append("flask=disabled")
    if not norm["food"]:
        opts.append("food=disabled")
    if not norm["potion"]:
        opts.append("potion=disabled")
    if not norm["augmentation"]:
        opts.append("augmentation=disabled")
    if not norm["temporary_enchant"]:
        opts.append("temporary_enchant=disabled")
    return opts


def compute_build_ref_key(build_hash: str, scenario: str, buff_sig: str = "nobuff") -> str:
    clean_hash = (build_hash or "generic").strip().lower()
    clean_scen = "aoe" if (scenario or "").strip().lower() == "aoe" else "st"
    clean_buff = (buff_sig or "nobuff").strip().lower()
    if clean_buff in ("", "nobuff"):
        return f"{clean_hash}:{clean_scen}"
    return f"{clean_hash}:{clean_scen}:{clean_buff}"


def load_simc_ref_cache(cache_path: Path | None = DEFAULT_REF_CACHE_PATH) -> dict[str, dict[str, object]]:
    if not cache_path or not cache_path.exists():
        return {}
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("entries", {})
    if not isinstance(entries, dict):
        return {}
    return {k: v for k, v in entries.items() if isinstance(k, str) and isinstance(v, dict)}


def save_simc_ref_cache(
    cache_path: Path | None,
    entries: dict[str, dict[str, object]],
) -> None:
    if not cache_path:
        return
    payload = {
        "version": REF_CACHE_VERSION,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "entries": entries,
    }
    write_atomic_utf8(cache_path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _replace_talents_in_profile(profile_text: str, talent_string: str) -> str:
    cleaned = (talent_string or "").strip()
    if not cleaned:
        return profile_text
    lines = profile_text.splitlines()
    replaced = False
    out_lines: list[str] = []
    for line in lines:
        if re.match(r"^\s*talents\s*=", line):
            if not replaced:
                out_lines.append(f"talents={cleaned}")
                replaced = True
            continue
        out_lines.append(line)
    if not replaced:
        out_lines.append(f"talents={cleaned}")
    return "\n".join(out_lines) + "\n"


def _compute_ref_sha256(
    profile_text: str,
    talent_string: str,
    scenario: str,
    fight_style: str,
    desired_targets: int,
    buff_options: list[str] | None = None,
) -> str:
    norm = profile_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    buffs_str = "\n".join(buff_options or [])
    raw = (
        f"{norm}\n---TALENTS---\n{talent_string.strip()}"
        f"\n---SCEN---\n{scenario}|{fight_style}|{desired_targets}"
        f"\n---BUFFS---\n{buffs_str}"
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def run_simc_build_reference(
    simc_exe: Path | None,
    profile_path: Path | None,
    scenario: str = "both",
    talent_string: str = "",
    build_hash: str = "",
    spec_id: int | None = None,
    ref_cache_path: Path = DEFAULT_REF_CACHE_PATH,
    out_st_json: Path | None = DEFAULT_ST_JSON,
    out_aoe_json: Path | None = DEFAULT_AOE_JSON,
    force_resim: bool = False,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    buffs_detected: dict[str, object] | None = None,
) -> dict[str, object]:
    """Run SimC for ST and/or AoE using the active build's talent string and detected buffs only."""
    scen_norm = (scenario or "both").strip().lower()
    if scen_norm == "both":
        scenarios = ["st", "aoe"]
    elif scen_norm in {"st", "aoe"}:
        scenarios = [scen_norm]
    else:
        scenarios = ["st", "aoe"]

    resolved_hash = (build_hash or "").strip()
    if not resolved_hash and talent_string:
        resolved_hash = hashlib.sha256(f"{spec_id or 0}:{talent_string}".encode("utf-8")).hexdigest()[:8]
    if not resolved_hash:
        resolved_hash = "generic"

    norm_buffs = normalize_buffs_detected(buffs_detected)
    buff_sig = compute_buff_signature(norm_buffs)
    buff_options = build_simc_buff_options(norm_buffs)

    if not simc_exe or not simc_exe.exists():
        return {"status": "error", "error": f"simc.exe introuvable ({simc_exe})", "build_hash": resolved_hash, "results": {}}
    if not profile_path or not profile_path.exists():
        return {"status": "error", "error": f"profil .simc introuvable ({profile_path})", "build_hash": resolved_hash, "results": {}}

    base_profile = profile_path.read_text(encoding="utf-8-sig", errors="ignore")
    profile_with_talents = _replace_talents_in_profile(base_profile, talent_string)
    cache_entries = load_simc_ref_cache(ref_cache_path)
    results: dict[str, dict[str, object]] = {}
    cache_dirty = False

    for scen in scenarios:
        fight_style = "Patchwerk"
        desired_targets = 5 if scen == "aoe" else 1
        target_json = out_aoe_json if scen == "aoe" else out_st_json
        cache_key = compute_build_ref_key(resolved_hash, scen, buff_sig)
        sha = _compute_ref_sha256(profile_with_talents, talent_string, scen, fight_style, desired_targets, buff_options)

        cached = cache_entries.get(cache_key)
        if (
            not force_resim
            and cached is not None
            and cached.get("sha256") == sha
            and isinstance(cached.get("json_path"), str)
            and Path(cached["json_path"]).exists()
        ):
            results[scen] = {
                "status": "ok",
                "cached": True,
                "key": cache_key,
                "json_path": cached["json_path"],
                "sha256": sha,
                "fight_style": fight_style,
                "desired_targets": desired_targets,
                "buff_sig": buff_sig,
                "buffs_options": buff_options,
                "dps": cached.get("dps"),
            }
            continue

        builds_dir = PROJECT_ROOT / "history" / "simc_builds"
        builds_dir.mkdir(parents=True, exist_ok=True)
        file_suffix = f"{scen}" if buff_sig == "nobuff" else f"{scen}_{buff_sig}"
        out_json_path = (
            builds_dir / f"{resolved_hash}_{file_suffix}.json"
            if resolved_hash != "generic"
            else (target_json if buff_sig == "nobuff" and target_json else (builds_dir / f"generic_{file_suffix}.json"))
        )

        with tempfile.TemporaryDirectory(prefix="piloucoach_build_") as tmp_dir:
            tmp_profile = Path(tmp_dir) / f"build_{scen}.simc"
            sim_lines = [
                profile_with_talents.rstrip(),
                "",
                f"fight_style={fight_style}",
                f"desired_targets={desired_targets}",
                *buff_options,
                "",
            ]
            tmp_profile.write_text("\n".join(sim_lines), encoding="utf-8", newline="\n")
            cmd = [
                str(simc_exe),
                str(tmp_profile),
                f"json2={out_json_path}",
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s if timeout_s > 0 else None,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                results[scen] = {"status": "error", "cached": False, "error": str(exc), "key": cache_key}
                continue

            if proc.returncode != 0 or not out_json_path.exists():
                err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()
                results[scen] = {
                    "status": "error",
                    "cached": False,
                    "key": cache_key,
                    "error": err_tail[-1] if err_tail else f"code {proc.returncode}",
                }
                continue

        dps_val = 0.0
        try:
            data = json.loads(out_json_path.read_text(encoding="utf-8-sig"))
            players = data.get("sim", {}).get("players", [])
            if players and isinstance(players, list):
                dps_val = float(players[0].get("collected_data", {}).get("dps", {}).get("mean", 0.0) or 0.0)
        except (OSError, json.JSONDecodeError):
            pass

        entry: dict[str, object] = {
            "build_hash": resolved_hash,
            "scenario": scen,
            "spec_id": spec_id,
            "talent_string": talent_string,
            "fight_style": fight_style,
            "desired_targets": desired_targets,
            "buff_sig": buff_sig,
            "buffs_detected": norm_buffs,
            "buffs_options": buff_options,
            "sha256": sha,
            "json_path": str(out_json_path),
            "dps": round(dps_val, 1),
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        cache_entries[cache_key] = entry
        cache_dirty = True

        results[scen] = {
            "status": "ok",
            "cached": False,
            "key": cache_key,
            "json_path": str(out_json_path),
            "sha256": sha,
            "fight_style": fight_style,
            "desired_targets": desired_targets,
            "buff_sig": buff_sig,
            "buffs_options": buff_options,
            "dps": round(dps_val, 1),
        }

    if cache_dirty:
        save_simc_ref_cache(ref_cache_path, cache_entries)

    overall_ok = all(r.get("status") == "ok" for r in results.values()) and bool(results)
    return {
        "status": "ok" if overall_ok else "partial_or_error",
        "build_hash": resolved_hash,
        "spec_id": spec_id,
        "scenario": scen_norm,
        "ref_cache_path": str(ref_cache_path),
        "results": results,
    }


def compute_profile_sha256(profile_text: str, equipped_block: str = "") -> str:
    """Compute SHA-256 over the SimC profile content and optional equipped block."""
    normalized_profile = profile_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    normalized_equipped = equipped_block.replace("\r\n", "\n").replace("\r", "\n").strip()
    payload = f"{normalized_profile}\n---EQUIPPED---\n{normalized_equipped}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _make_cache_key(item_id: int, ilvl: int, equip_loc: str) -> str:
    return f"{item_id}:{ilvl}:{equip_loc}"


def load_simc_cache(cache_path: Path | None) -> dict[str, object] | None:
    if not cache_path or not cache_path.exists():
        return None
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if raw.get("version") != CACHE_VERSION:
        return None
    if not isinstance(raw.get("profile_sha256"), str) or not isinstance(raw.get("entries"), dict):
        return None
    return raw


def save_simc_cache(cache_path: Path | None, profile_sha256: str, entries: dict[str, dict[str, object]]) -> None:
    if not cache_path:
        return
    payload = {
        "version": CACHE_VERSION,
        "profile_sha256": profile_sha256,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "entries": entries,
    }
    write_atomic_utf8(cache_path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


@dataclass
class SimcBatchResult:
    items: dict[int, dict[str, object]]
    mode: str
    profilesets_generated: int
    profilesets_matched: int
    profilesets_skipped: list[int]
    sim_cached: int
    sim_computed: int
    cache_invalidated: bool


def run_simc_batch(
    simc_exe: Path | None,
    profile_path: Path | None,
    bags: dict[int, object],
    max_profilesets: int = DEFAULT_MAX_PROFILESETS,
    timeout_s: int = DEFAULT_TIMEOUT_S,
    max_retries: int = DEFAULT_MAX_RETRIES,
    cache_path: Path | None = DEFAULT_CACHE_PATH,
    equipped_block: str = "",
    force_resim: bool = False,
) -> SimcBatchResult:
    """Execute simc.exe on a temp profile with profilesets and JSON caching."""
    if not bags:
        return SimcBatchResult({}, "no-bags", 0, 0, [], 0, 0, False)
    if not simc_exe or not simc_exe.exists() or not profile_path or not profile_path.exists():
        return SimcBatchResult(_passthrough_items(bags), "passthrough", 0, 0, [], 0, 0, False)

    candidates: list[tuple[int, int, str, str]] = []
    for item_id, entry in bags.items():
        ilvl, equip_loc = _normalize_bag_entry(entry)
        slot = EQUIP_LOC_TO_SIMC_SLOT.get(equip_loc)
        if slot and ilvl > 0:
            candidates.append((item_id, ilvl, equip_loc, slot))

    candidates.sort(key=lambda item: (-item[1], item[0]))
    if not candidates:
        return SimcBatchResult(_passthrough_items(bags), "passthrough", 0, 0, [], 0, 0, False)

    base_profile = profile_path.read_text(encoding="utf-8-sig", errors="ignore")
    profile_sha256 = compute_profile_sha256(base_profile, equipped_block)

    cached_data = None if force_resim else load_simc_cache(cache_path)
    cache_invalidated = False
    cache_entries: dict[str, dict[str, object]] = {}

    if cached_data is not None and cached_data.get("profile_sha256") == profile_sha256:
        raw_entries = cached_data.get("entries", {})
        if isinstance(raw_entries, dict):
            for k, v in raw_entries.items():
                if isinstance(k, str) and isinstance(v, dict):
                    cache_entries[k] = v
    else:
        cache_invalidated = cached_data is not None or force_resim

    results: dict[int, dict[str, object]] = _passthrough_items(bags)
    sim_cached = 0
    missing_candidates: list[tuple[int, int, str, str]] = []

    for item_id, ilvl, equip_loc, slot in candidates:
        cache_key = _make_cache_key(item_id, ilvl, equip_loc)
        cached_entry = cache_entries.get(cache_key)
        if (
            cached_entry is not None
            and bool(cached_entry.get("simulated", False))
            and isinstance(cached_entry.get("deltaPct"), (int, float))
        ):
            results[item_id] = {
                "ilvl": ilvl,
                "simulated": True,
                "deltaPct": round(float(cached_entry["deltaPct"]), 2),
            }
            sim_cached += 1
        else:
            missing_candidates.append((item_id, ilvl, equip_loc, slot))

    if max_profilesets > 0:
        selected = missing_candidates[:max_profilesets]
    else:
        selected = missing_candidates

    profilesets_generated = len(selected)
    if profilesets_generated == 0:
        return SimcBatchResult(
            items=results,
            mode="simc-cache" if sim_cached > 0 else "passthrough",
            profilesets_generated=0,
            profilesets_matched=0,
            profilesets_skipped=[],
            sim_cached=sim_cached,
            sim_computed=0,
            cache_invalidated=cache_invalidated,
        )

    with tempfile.TemporaryDirectory(prefix="piloucoach_simc_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        tmp_profile = tmp_root / "pilou_batch.simc"
        tmp_json = tmp_root / "simc_result.json"

        skipped_ids: set[int] = set()
        active_selected = list(selected)
        proc: subprocess.CompletedProcess[str] | None = None
        retries_limit = max(0, max_retries)

        for attempt in range(retries_limit + 1):
            if not active_selected:
                return SimcBatchResult(
                    items=results,
                    mode="simc-cache" if sim_cached > 0 else "passthrough",
                    profilesets_generated=profilesets_generated,
                    profilesets_matched=0,
                    profilesets_skipped=sorted(skipped_ids),
                    sim_cached=sim_cached,
                    sim_computed=0,
                    cache_invalidated=cache_invalidated,
                )

            lines = [base_profile.rstrip(), "", "# PilouCoach profilesets"]
            for item_id, ilvl, _, slot in active_selected:
                lines.append(f'profileset."item_{item_id}"={slot}=,id={item_id},ilevel={ilvl}')
            lines.append("")
            tmp_profile.write_text("\n".join(lines), encoding="utf-8", newline="\n")

            if tmp_json.exists():
                tmp_json.unlink(missing_ok=True)

            cmd = [
                str(simc_exe),
                str(tmp_profile),
                f"json2={tmp_json}",
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s if timeout_s > 0 else None,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return SimcBatchResult(
                    items=results,
                    mode="simc-error",
                    profilesets_generated=profilesets_generated,
                    profilesets_matched=0,
                    profilesets_skipped=sorted(skipped_ids),
                    sim_cached=sim_cached,
                    sim_computed=0,
                    cache_invalidated=cache_invalidated,
                )

            if proc.returncode == 0:
                break

            stderr_text = proc.stderr or ""
            bad_ids = {int(m) for m in BAD_PROFILESET_RE.findall(stderr_text)}
            active_ids = {item_id for item_id, _, _, _ in active_selected}
            newly_bad = bad_ids & active_ids
            if not newly_bad or attempt >= retries_limit:
                return SimcBatchResult(
                    items=results,
                    mode="simc-fallback",
                    profilesets_generated=profilesets_generated,
                    profilesets_matched=0,
                    profilesets_skipped=sorted(skipped_ids | newly_bad),
                    sim_cached=sim_cached,
                    sim_computed=0,
                    cache_invalidated=cache_invalidated,
                )

            skipped_ids.update(newly_bad)
            active_selected = [item for item in active_selected if item[0] not in newly_bad]

        if proc is None or proc.returncode != 0 or not tmp_json.exists():
            return SimcBatchResult(
                items=results,
                mode="simc-fallback",
                profilesets_generated=profilesets_generated,
                profilesets_matched=0,
                profilesets_skipped=sorted(skipped_ids),
                sim_cached=sim_cached,
                sim_computed=0,
                cache_invalidated=cache_invalidated,
            )

        try:
            data = json.loads(tmp_json.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            return SimcBatchResult(
                items=results,
                mode="simc-json-error",
                profilesets_generated=profilesets_generated,
                profilesets_matched=0,
                profilesets_skipped=sorted(skipped_ids),
                sim_cached=sim_cached,
                sim_computed=0,
                cache_invalidated=cache_invalidated,
            )

        base_dps = 0.0
        players = data.get("sim", {}).get("players", [])
        if players and isinstance(players, list):
            base_dps = float(players[0].get("collected_data", {}).get("dps", {}).get("mean", 0.0) or 0.0)

        selected_by_id = {item_id: (ilvl, equip_loc) for item_id, ilvl, equip_loc, _ in active_selected}
        profilesets_matched = 0

        profilesets = data.get("sim", {}).get("profilesets", {}).get("results", [])
        if base_dps > 0.0 and isinstance(profilesets, list):
            for entry in profilesets:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("name", ""))
                m = re.search(r"item_(\d+)", name)
                if not m:
                    continue
                iid = int(m.group(1))
                if iid not in selected_by_id or iid not in results:
                    continue
                mean_dps = float(entry.get("mean", base_dps) or base_dps)
                pct = round(((mean_dps - base_dps) / base_dps) * 100.0, 2)
                results[iid]["simulated"] = True
                results[iid]["deltaPct"] = pct
                ilvl, equip_loc = selected_by_id[iid]
                cache_key = _make_cache_key(iid, ilvl, equip_loc)
                cache_entries[cache_key] = {
                    "item_id": iid,
                    "ilvl": ilvl,
                    "equipLoc": equip_loc,
                    "simulated": True,
                    "deltaPct": pct,
                }
                profilesets_matched += 1

        if profilesets_matched > 0:
            save_simc_cache(cache_path, profile_sha256, cache_entries)
            return SimcBatchResult(
                items=results,
                mode="simc-live",
                profilesets_generated=profilesets_generated,
                profilesets_matched=profilesets_matched,
                profilesets_skipped=sorted(skipped_ids),
                sim_cached=sim_cached,
                sim_computed=profilesets_matched,
                cache_invalidated=cache_invalidated,
            )

        return SimcBatchResult(
            items=results,
            mode="simc-cache" if sim_cached > 0 else "passthrough",
            profilesets_generated=profilesets_generated,
            profilesets_matched=0,
            profilesets_skipped=sorted(skipped_ids),
            sim_cached=sim_cached,
            sim_computed=0,
            cache_invalidated=cache_invalidated,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Genere Data.lua pour PilouCoach (ecriture atomique, 0 token).")
    parser.add_argument("--out", type=Path, required=True, help="Chemin vers addon/PilouCoach/Data.lua")
    parser.add_argument("--saved-vars", type=Path, help="Chemin vers SavedVariables/PilouCoach.lua")
    parser.add_argument("--simc-exe", type=Path, help="Chemin optionnel vers simc.exe")
    parser.add_argument("--profile", type=Path, help="Chemin optionnel vers le profil .simc de Pilou")
    parser.add_argument(
        "--cache-path",
        type=Path,
        default=DEFAULT_CACHE_PATH,
        help=f"Chemin vers le cache JSON SimC (defaut: {DEFAULT_CACHE_PATH})",
    )
    parser.add_argument(
        "--force-resim",
        action="store_true",
        help="Invalide le cache SimC et force le recalcul complet des profilesets.",
    )
    parser.add_argument(
        "--last-pull",
        type=Path,
        default=DEFAULT_LAST_PULL,
        help=f"Chemin vers history/last_pull.json (defaut: {DEFAULT_LAST_PULL})",
    )
    parser.add_argument(
        "--max-profilesets",
        type=int,
        default=DEFAULT_MAX_PROFILESETS,
        help=f"Nombre maximal de profilesets SimC generes (<= 0 = illimite, defaut: {DEFAULT_MAX_PROFILESETS})",
    )
    parser.add_argument(
        "--timeout-s",
        type=int,
        default=DEFAULT_TIMEOUT_S,
        help=f"Timeout d'execution SimC en secondes (<= 0 = sans limite, defaut: {DEFAULT_TIMEOUT_S})",
    )
    parser.add_argument("--debrief", type=str, default="Jalon 3 pret.", help="Ligne de debrief")
    parser.add_argument("--dry-run", action="store_true", help="Genere un Data.lua de test sans simc.exe")
    parser.add_argument(
        "--simc-build",
        action="store_true",
        help="Execute SimC sur le build actif (talents SavedVariables) pour ST/AoE et met a jour simc_ref_cache.json.",
    )
    parser.add_argument(
        "--scenario",
        choices=["st", "aoe", "both"],
        default="both",
        help="Scenario cible pour --simc-build (defaut: both).",
    )
    parser.add_argument(
        "--ref-cache-path",
        type=Path,
        default=DEFAULT_REF_CACHE_PATH,
        help=f"Chemin vers le cache de references SimC par build (defaut: {DEFAULT_REF_CACHE_PATH})",
    )
    parser.add_argument("--talent-string", type=str, default="", help="Override talent_string pour --simc-build.")
    parser.add_argument("--build-hash", type=str, default="", help="Override build_hash pour --simc-build.")
    args = parser.parse_args()

    if args.simc_build:
        talents = parse_saved_variables_talents(args.saved_vars) if args.saved_vars else {}
        t_str = args.talent_string or str(talents.get("talent_string", "") or "")
        b_hash = args.build_hash or str(talents.get("build_hash", "") or "")
        s_id = talents.get("spec_id")
        res = run_simc_build_reference(
            simc_exe=args.simc_exe,
            profile_path=args.profile,
            scenario=args.scenario,
            talent_string=t_str,
            build_hash=b_hash,
            spec_id=int(s_id) if isinstance(s_id, int) else None,
            ref_cache_path=args.ref_cache_path,
            force_resim=args.force_resim,
            timeout_s=args.timeout_s,
        )
        print(json.dumps(res, ensure_ascii=False))
        return

    last_pull = load_last_pull(args.last_pull)

    if args.dry_run:
        sample_items: dict[int, dict[str, object]] = {
            212444: {"ilvl": 626, "simulated": True, "deltaPct": 1.85},
            212445: {"ilvl": 619, "simulated": True, "deltaPct": -0.40},
        }
        content = format_data_lua(
            args.debrief,
            sample_items,
            last_pull=last_pull,
            meta_mode="simc",
        )
        write_atomic_utf8(args.out, content)
        print(
            json.dumps(
                {
                    "status": "ok",
                    "mode": "dry-run",
                    "meta_mode": "simc",
                    "out": str(args.out),
                    "items": len(sample_items),
                    "bags_parsed": len(sample_items),
                    "bags_with_slot": len(sample_items),
                    "profilesets_generated": len(sample_items),
                    "profilesets_matched": len(sample_items),
                    "profilesets_skipped": [],
                    "sim_cached": 0,
                    "sim_computed": len(sample_items),
                    "cache_invalidated": bool(args.force_resim),
                    "has_last_pull": last_pull is not None,
                }
            )
        )
        return

    bags = parse_saved_variables_bags(args.saved_vars) if args.saved_vars else {}
    equipped_block = parse_saved_variables_equipped_block(args.saved_vars)
    bags_parsed = len(bags)
    bags_with_slot = _count_bags_with_slot(bags)
    sim_res = run_simc_batch(
        args.simc_exe,
        args.profile,
        bags,
        max_profilesets=args.max_profilesets,
        timeout_s=args.timeout_s,
        cache_path=args.cache_path,
        equipped_block=equipped_block,
        force_resim=args.force_resim,
    )
    meta_mode = (
        "simc"
        if sim_res.mode in {"simc-live", "simc-cache"} and (sim_res.profilesets_matched > 0 or sim_res.sim_cached > 0)
        else "passthrough"
    )
    content = format_data_lua(
        args.debrief,
        sim_res.items,
        last_pull=last_pull,
        meta_mode=meta_mode,
    )
    write_atomic_utf8(args.out, content)
    print(
        json.dumps(
            {
                "status": "ok",
                "mode": sim_res.mode,
                "meta_mode": meta_mode,
                "out": str(args.out),
                "items": len(sim_res.items),
                "bags_parsed": bags_parsed,
                "bags_with_slot": bags_with_slot,
                "profilesets_generated": sim_res.profilesets_generated,
                "profilesets_matched": sim_res.profilesets_matched,
                "profilesets_skipped": sim_res.profilesets_skipped,
                "sim_cached": sim_res.sim_cached,
                "sim_computed": sim_res.sim_computed,
                "cache_invalidated": sim_res.cache_invalidated,
                "has_last_pull": last_pull is not None,
            }
        )
    )


if __name__ == "__main__":
    main()
