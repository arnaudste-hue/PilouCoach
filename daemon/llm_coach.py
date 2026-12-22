from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LLM_CACHE_PATH = Path(__file__).resolve().parent / "llm_coach_cache.json"
DEFAULT_GEMINI_ANALYSIS_PATH = PROJECT_ROOT / "history" / "gemini_analysis.json"
DEFAULT_LLM_TIMEOUT_S = 15.0
DEFAULT_OPENAI_ENDPOINT = "https://api.openai.com/v1/chat/completions"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_LOCAL_MODEL = "local"
PROMPT_VERSION = 5

STRICT_SYSTEM_PROMPT = (
    "Tu es un coach WoW direct, factuel et concis. 0 blabla, 0 introduction, 0 conclusion.\n"
    "Regle absolue 1 : les sorts bloques par manque de ressource, recharge (CD) ou spell-queue ne coutent PAS de GCD ; "
    "ne les qualifie JAMAIS d'erreur et ne conseille JAMAIS d'attendre avant d'appuyer sur une touche.\n"
    "Regle absolue 2 (APL & cible) : compare UNIQUEMENT a la reference APL SimC fournie (reference.fight_style, "
    "reference.desired_targets, reference.casts_per_min, reference.top_actions, simc_ref_meta) et respecte scenario_hint / target.\n"
    "Si le pull est en AoE (scenario_hint='aoe' ou cible 'degats de zone') et que la sim est monocible (ou inversement), "
    "signale cet ecart de scenario et ne conseille JAMAIS d'arreter un sort AoE comme si c'etait du monocible.\n"
    "Regle absolue 3 (Talents & build) : ne conseille JAMAIS d'ajouter ou lancer un sort marque status='not_talented' dans deltas_cpm "
    "ou type='build_diff' dans timeline_comparison.deltas. Si simc_ref_meta.source='generic_simc' ou si le build_hash differe, "
    "ne traite JAMAIS un ecart de build comme une erreur d'execution.\n"
    "Base ton diagnostic strictement sur : (a) les vrais temps morts joueur (>1.6s hors casts longs/debut/fin, "
    "by_phase et top 5 largest avec t, dur, from->to), (b) casts_canceled et interrupts, "
    "et (c) l'ecart de cadence/repartition des sorts (casts_per_min, deltas_cpm, timeline_comparison) vs reference SimC.\n"
    "Reponds en francais en 3 a 5 lignes maximum :\n"
    "1) Diagnostic rotation & cadence vs SimC (1 ligne)\n"
    "2) Vrai defaut d'execution (temps morts / cancels / interrupts) a corriger (1 ligne)\n"
    "3) Action concrete pour le prochain pull (1 ligne)"
)


def _write_atomic_utf8(target: Path, content: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".llm_", suffix=".tmp", dir=str(target.parent))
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


def _normalize_endpoint(raw_endpoint: str) -> str:
    url = raw_endpoint.strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    if url.endswith("/v1"):
        return f"{url}/chat/completions"
    return f"{url}/v1/chat/completions"


def resolve_llm_config(cfg: dict[str, object] | None = None) -> dict[str, object] | None:
    """Resolve API key / OpenAI-compatible endpoint from env vars or optional config.json."""
    cfg = cfg or {}
    raw_endpoint = (
        os.environ.get("PILOU_LLM_ENDPOINT")
        or os.environ.get("OPENAI_BASE_URL")
        or str(cfg.get("llm_endpoint", "") or "")
    ).strip()
    explicit_api_key = (
        os.environ.get("PILOU_LLM_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or str(cfg.get("llm_api_key", "") or "")
    ).strip()
    gemini_api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model = (
        os.environ.get("PILOU_LLM_MODEL")
        or os.environ.get("OPENAI_MODEL")
        or str(cfg.get("llm_model", "") or "")
    ).strip()
    timeout_raw = os.environ.get("PILOU_LLM_TIMEOUT_S") or cfg.get("llm_timeout_s") or DEFAULT_LLM_TIMEOUT_S
    try:
        timeout_s = float(timeout_raw)
    except (TypeError, ValueError):
        timeout_s = DEFAULT_LLM_TIMEOUT_S

    if raw_endpoint:
        endpoint = _normalize_endpoint(raw_endpoint)
        api_key = explicit_api_key or gemini_api_key
        if not model:
            model = DEFAULT_LOCAL_MODEL
    elif explicit_api_key:
        endpoint = DEFAULT_OPENAI_ENDPOINT
        api_key = explicit_api_key
        if not model:
            model = DEFAULT_OPENAI_MODEL
    elif gemini_api_key:
        endpoint = DEFAULT_GEMINI_ENDPOINT
        api_key = gemini_api_key
        if not model:
            model = DEFAULT_GEMINI_MODEL
    else:
        return None

    return {
        "endpoint": endpoint,
        "api_key": api_key,
        "model": model,
        "timeout_s": timeout_s,
    }


def compute_pull_hash(compact_payload: dict[str, object], model: str = "") -> str:
    canonical = json.dumps(compact_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    raw = f"v{PROMPT_VERSION}|{model}|{canonical}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def load_llm_cache(cache_path: Path) -> dict[str, dict[str, object]]:
    if not cache_path.exists():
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


def save_llm_cache(cache_path: Path, entries: dict[str, dict[str, object]]) -> None:
    payload = {
        "version": PROMPT_VERSION,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "entries": entries,
    }
    _write_atomic_utf8(cache_path, json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _clamp_lines(text: str, max_lines: int = 5) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return "\n".join(lines[:max_lines])


def request_llm_advice(
    compact_payload: dict[str, object],
    cfg: dict[str, object] | None = None,
    cache_path: Path = DEFAULT_LLM_CACHE_PATH,
) -> dict[str, object] | None:
    """Call configured OpenAI-compatible LLM with cached response by pull hash.

    Returns None silently when no API key or endpoint is configured.
    """
    llm_cfg = resolve_llm_config(cfg)
    if llm_cfg is None:
        return None

    model = str(llm_cfg["model"])
    endpoint = str(llm_cfg["endpoint"])
    api_key = str(llm_cfg["api_key"])
    timeout_s = float(llm_cfg["timeout_s"])

    pull_hash = compute_pull_hash(compact_payload, model=model)
    cache_entries = load_llm_cache(cache_path)
    cached = cache_entries.get(pull_hash)
    if cached is not None and isinstance(cached.get("text"), str):
        return {
            "status": "ok",
            "cached": True,
            "hash": pull_hash,
            "model": cached.get("model", model),
            "text": cached["text"],
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cached_prompt_tokens": int(cached.get("prompt_tokens", 0) or 0),
            "cached_completion_tokens": int(cached.get("completion_tokens", 0) or 0),
        }

    compact_json_str = json.dumps(compact_payload, ensure_ascii=False, separators=(",", ":"))
    body: dict[str, object] = {
        "model": model,
        "temperature": 0.2,
        "max_tokens": 512,
        "messages": [
            {"role": "system", "content": STRICT_SYSTEM_PROMPT},
            {"role": "user", "content": compact_json_str},
        ],
    }
    if "generativelanguage.googleapis.com" in endpoint:
        body["reasoning_effort"] = "low"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    resp_raw = ""
    last_exc: Exception | None = None
    for attempt in range(2):
        req = urllib.request.Request(
            endpoint,
            data=payload_bytes,
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                resp_raw = resp.read().decode("utf-8", errors="replace")
            last_exc = None
            break
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (429, 503) and attempt == 0:
                time.sleep(1.0)
                continue
            break
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_exc = exc
            break

    if last_exc is not None:
        return {
            "status": "error",
            "cached": False,
            "hash": pull_hash,
            "model": model,
            "error": str(last_exc),
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }

    try:
        data = json.loads(resp_raw)
    except json.JSONDecodeError as exc:
        return {
            "status": "error",
            "cached": False,
            "hash": pull_hash,
            "model": model,
            "error": f"JSON invalide: {exc}",
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }

    choices = data.get("choices", []) if isinstance(data, dict) else []
    content = ""
    if choices and isinstance(choices, list) and isinstance(choices[0], dict):
        message = choices[0].get("message", {})
        if isinstance(message, dict):
            content = str(message.get("content", "") or "")
    text = _clamp_lines(content, max_lines=5)
    if not text:
        return {
            "status": "error",
            "cached": False,
            "hash": pull_hash,
            "model": model,
            "error": "Reponse LLM vide",
            "prompt_tokens": 0,
            "completion_tokens": 0,
        }

    usage = data.get("usage", {}) if isinstance(data, dict) else {}
    prompt_tokens = int(usage.get("prompt_tokens", 0) or 0) if isinstance(usage, dict) else 0
    completion_tokens = int(usage.get("completion_tokens", 0) or 0) if isinstance(usage, dict) else 0

    cache_entries[pull_hash] = {
        "model": model,
        "text": text,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    save_llm_cache(cache_path, cache_entries)

    return {
        "status": "ok",
        "cached": False,
        "hash": pull_hash,
        "model": model,
        "text": text,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
    }


def format_llm_output(result: dict[str, object]) -> str:
    status = result.get("status")
    model = result.get("model", "?")
    short_hash = str(result.get("hash", ""))[:10]
    if status != "ok":
        return f"[Coach LLM] Erreur ({model}): {result.get('error', 'inconnue')}"

    if result.get("cached"):
        orig_p = int(result.get("cached_prompt_tokens", 0) or 0)
        orig_c = int(result.get("cached_completion_tokens", 0) or 0)
        header = (
            f"[Coach LLM] ({model} | cache hit {short_hash} | "
            f"tokens: prompt=0 / completion=0 | origine: {orig_p}/{orig_c})"
        )
    else:
        pt = int(result.get("prompt_tokens", 0) or 0)
        ct = int(result.get("completion_tokens", 0) or 0)
        header = (
            f"[Coach LLM] ({model} | hash {short_hash} | "
            f"tokens: prompt={pt} / completion={ct} / total={pt + ct})"
        )
    return f"{header}\n{result.get('text', '')}"


def save_external_ai_prompt(
    out_dir: Path,
    pull_type: str,
    ended_at: str,
    compact_payload: dict[str, object],
    coach_summary_text: str,
    llm_result: dict[str, object] | None = None,
) -> Path:
    """Save a self-contained Markdown prompt titled Poteau, MM+ or Raid ready for any other AI."""
    safe_type = pull_type if pull_type in {"Poteau", "MM+", "Raid"} else "Poteau"
    raw_ts = (ended_at or datetime.now().isoformat(timespec="seconds")).replace(":", "-").replace("T", "_")
    safe_ts = "".join(ch for ch in raw_ts if ch.isalnum() or ch in ("-", "_"))
    out_path = out_dir / f"{safe_type}_{safe_ts}.md"

    ref = compact_payload.get("reference") if isinstance(compact_payload.get("reference"), dict) else {}
    ref_meta_raw = compact_payload.get("simc_ref_meta")
    ref_details_raw = compact_payload.get("simc_ref_details")
    ref_meta = ref_details_raw if isinstance(ref_details_raw, dict) else (ref_meta_raw if isinstance(ref_meta_raw, dict) else {})
    talent_info = compact_payload.get("talent_info") if isinstance(compact_payload.get("talent_info"), dict) else {}
    timeline = compact_payload.get("timeline_comparison") if isinstance(compact_payload.get("timeline_comparison"), dict) else {}

    ref_line = "N/A"
    if ref:
        src = ref_meta.get("source") or ref.get("source", "?")
        fs = ref_meta.get("fight_style") or ref.get("fight_style") or "?"
        dt = ref_meta.get("desired_targets", ref.get("desired_targets"))
        ver = ref.get("simc_version") or "?"
        bhash = ref_meta.get("build_hash") or "generic"
        ref_line = f"{src} (build={bhash}) | fight_style={fs} | desired_targets={dt} | simc={ver} | cpm={ref.get('casts_per_min', '?')}"

    talent_line = f"spec_id={talent_info.get('spec_id', '?')} | build_hash={talent_info.get('build_hash') or '?'} | talents_actifs={talent_info.get('talent_spell_count', 0)}"

    timeline_md: list[str] = []
    if timeline:
        deltas = timeline.get("deltas") if isinstance(timeline.get("deltas"), list) else []
        if deltas:
            timeline_md.extend(["", "## Timeline pratique vs théorique (écarts notables)", ""])
            for d in deltas[:10]:
                if isinstance(d, dict):
                    timeline_md.append(
                        f"- `{d.get('type', '?')}` @ `{d.get('at_s', 0)}s` (Δ `{d.get('delta_s', 0)}s`) : {d.get('detail', '')}"
                    )

    payload_pretty = json.dumps(compact_payload, ensure_ascii=False, indent=2)
    sections = [
        f"# Analyse PilouCoach — {safe_type} ({ended_at or datetime.now().isoformat(timespec='seconds')})",
        "",
        f"- **Type de log** : {safe_type}",
        f"- **Personnage / Build** : {compact_payload.get('char_name', '?')} ({talent_line})",
        f"- **Cible** : {compact_payload.get('target', '?')}",
        f"- **Scénario détecté** : {compact_payload.get('scenario_hint', 'unknown')}",
        f"- **Référence APL SimC** : {ref_line}",
        "",
        "## Consigne (copier-coller dans n'importe quelle IA)",
        "",
        STRICT_SYSTEM_PROMPT,
        "",
        "*(Vérifie explicitement les dernières APL en vigueur pour cette spécialisation et ce nombre de cibles avant de conclure.)*",
        *timeline_md,
        "",
        "## Données compactes du pull (JSON)",
        "",
        "```json",
        payload_pretty,
        "```",
        "",
        "## Résumé local (0 token)",
        "",
        "```text",
        coach_summary_text.strip(),
        "```",
    ]
    if isinstance(llm_result, dict) and llm_result.get("status") == "ok" and llm_result.get("text"):
        sections.extend(
            [
                "",
                f"## Avis Coach IA actuel ({llm_result.get('model', '?')})",
                "",
                str(llm_result["text"]).strip(),
            ]
        )
    sections.append("")
    _write_atomic_utf8(out_path, "\n".join(sections))
    return out_path


def save_gemini_analysis_file(
    out_path: Path,
    compact_payload: dict[str, object],
    coach_summary_text: str,
    llm_result: dict[str, object] | None = None,
    model: str = "",
) -> Path:
    """Write a compact JSON bundle ready for Gemini analysis (or storing its cached response)."""
    pull_hash = compute_pull_hash(compact_payload, model=model or DEFAULT_GEMINI_MODEL)
    bundle: dict[str, object] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "pull_hash": pull_hash,
        "system_prompt": STRICT_SYSTEM_PROMPT,
        "talent_info": compact_payload.get("talent_info"),
        "simc_ref_meta": compact_payload.get("simc_ref_meta"),
        "timeline_comparison": compact_payload.get("timeline_comparison"),
        "compact_payload": compact_payload,
        "coach_summary_text": coach_summary_text,
        "llm": llm_result,
    }
    _write_atomic_utf8(out_path, json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Analyse un fichier JSON compact de pull via LLM (avec cache SHA-256)."
    )
    parser.add_argument(
        "--input-file",
        type=Path,
        default=DEFAULT_GEMINI_ANALYSIS_PATH,
        help=f"Fichier JSON compact ou bundle gemini_analysis.json (defaut: {DEFAULT_GEMINI_ANALYSIS_PATH})",
    )
    parser.add_argument(
        "--out-file",
        type=Path,
        default=None,
        help="Met a jour ce fichier bundle avec la reponse LLM (defaut: --input-file si bundle).",
    )
    parser.add_argument(
        "--cache-path",
        type=Path,
        default=DEFAULT_LLM_CACHE_PATH,
        help=f"Chemin vers llm_coach_cache.json (defaut: {DEFAULT_LLM_CACHE_PATH})",
    )
    args = parser.parse_args()

    if not args.input_file.exists():
        raise SystemExit(f"[Coach LLM] Fichier introuvable: {args.input_file}")

    raw = json.loads(args.input_file.read_text(encoding="utf-8-sig"))
    is_bundle = isinstance(raw, dict) and isinstance(raw.get("compact_payload"), dict)
    compact_payload = raw["compact_payload"] if is_bundle else raw
    if not isinstance(compact_payload, dict):
        raise SystemExit(f"[Coach LLM] Format JSON invalide dans {args.input_file}")

    result = request_llm_advice(compact_payload, cache_path=args.cache_path)
    if result is None:
        print("[Coach LLM] Aucune cle API ni endpoint configure (mode 0 token).")
        return

    print(format_llm_output(result))

    out_target = args.out_file or (args.input_file if is_bundle else None)
    if out_target is not None:
        summary_text = str(raw.get("coach_summary_text", "")) if is_bundle else ""
        save_gemini_analysis_file(
            out_target,
            compact_payload=compact_payload,
            coach_summary_text=summary_text,
            llm_result=result,
            model=str(result.get("model", "") or ""),
        )
        print(f"[Coach LLM] Fichier analyse mis a jour: {out_target}")


if __name__ == "__main__":
    main()
