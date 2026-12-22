from __future__ import annotations

import argparse
import csv
import json
import re
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

DUMMY_KEYWORDS = ("dummy", "mannequin", "training")
DAMAGE_EVENTS = {
    "SPELL_DAMAGE",
    "SPELL_PERIODIC_DAMAGE",
    "RANGE_DAMAGE",
    "SWING_DAMAGE",
    "SWING_DAMAGE_LANDED",
}
SPELL_DAMAGE_EVENTS = {
    "SPELL_DAMAGE",
    "SPELL_PERIODIC_DAMAGE",
    "RANGE_DAMAGE",
}

# WoW Retail 12.1.7 timestamp examples:
#   "12/21/2026 21:38:28.8361"
#   "12/21/2026 21:30:15.123-1"
#   "12/21/2026 21:30:15.123+01:00"
#   "12/21 21:30:15.123"
_TS_RE = re.compile(
    r"^(?P<month>\d{1,2})/(?P<day>\d{1,2})(?:/(?P<year>\d{4}))?\s+"
    r"(?P<hour>\d{1,2}):(?P<minute>\d{2}):(?P<second>\d{2})\.(?P<frac>\d{1,6})"
)


def parse_combat_timestamp(ts_raw: str) -> float | None:
    match = _TS_RE.match(ts_raw.strip())
    if not match:
        return None
    year = int(match.group("year")) if match.group("year") else datetime.now().year
    microsecond = int(match.group("frac").ljust(6, "0")[:6])
    dt = datetime(
        year=year,
        month=int(match.group("month")),
        day=int(match.group("day")),
        hour=int(match.group("hour")),
        minute=int(match.group("minute")),
        second=int(match.group("second")),
        microsecond=microsecond,
    )
    return dt.timestamp()


def _parse_int(value: str) -> int | None:
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _is_guid(value: str) -> bool:
    return "-" in value or value == "0000000000000000"


def _extract_damage_amount(event: str, fields: list[str]) -> int:
    """Extract damage amount from WoW Retail ACL v22 (or non-advanced) combat log rows.

    Verified against Retail 12.1.7 (COMBAT_LOG_VERSION 22, ADVANCED_LOG_ENABLED=1):
      - SWING_DAMAGE / SWING_DAMAGE_LANDED (len 38):
          fields[9] is unitGUID (19 advanced fields: 9..27), amount is fields[28].
      - SPELL_DAMAGE / SPELL_PERIODIC_DAMAGE / RANGE_DAMAGE (len 42):
          fields[12] is unitGUID (19 advanced fields: 12..30), amount is fields[31].
      - Non-advanced fallback:
          SWING amount at fields[9], SPELL/RANGE amount at fields[12].
    """
    if event in SPELL_DAMAGE_EVENTS:
        if len(fields) <= 12:
            return 0
        if _is_guid(fields[12]):
            idx = 31 if len(fields) > 31 else 29
        else:
            idx = 12
    else:
        if len(fields) <= 9:
            return 0
        if _is_guid(fields[9]):
            idx = 28 if len(fields) > 28 else 26
        else:
            idx = 9

    if len(fields) <= idx:
        return 0
    amount = _parse_int(fields[idx])
    return amount if amount and amount > 0 else 0


def parse_combat_line(line: str) -> tuple[float, list[str]] | None:
    stripped = line.strip()
    if not stripped or "  " not in stripped:
        return None
    ts_raw, payload = stripped.split("  ", 1)
    ts = parse_combat_timestamp(ts_raw)
    if ts is None:
        return None
    try:
        fields = next(csv.reader([payload]))
    except (csv.Error, StopIteration):
        return None
    if len(fields) < 9:
        return None
    return ts, fields


# Bilingual EN/FR substrings classifying spell-queueing noise vs actionable failures.
QUEUE_FAIL_PATTERNS = (
    "not yet recovered",
    "another action is in progress",
    "spell is not ready yet",
    "you are busy",
    "global cooldown",
    "pas encore récupéré",
    "récupération incomplète",
    "pas encore prêt",
    "autre action est en cours",
    "sort n'est pas encore prêt",
    "déjà en cours",
    "occupé",
)
NO_RESOURCE_PATTERNS = (
    "not enough",
    "insufficient",
    "mana",
    "soul shard",
    "éclat",
    "énergie",
    "energy",
    "rage",
    "fury",
    "fureur",
    "focus",
    "ressource",
    "resource",
    "pas assez",
    "runic",
    "essence",
    "chi",
    "combo",
    "holy power",
    "puissance sacrée",
    "insanity",
    "insanité",
    "astral",
    "maelstrom",
)
TARGET_RANGE_PATTERNS = (
    "out of range",
    "no target",
    "target",
    "line of sight",
    "in front",
    "facing",
    "invalid",
    "dead",
    "trop loin",
    "hors de portée",
    "portée",
    "cible",
    "champ de vision",
    "ligne de vue",
    "devant vous",
    "invalide",
    "mort",
)
COOLDOWN_PATTERNS = (
    "cooldown",
    "recharge",
    "not ready",
    "pas prêt",
    "charge",
)


def classify_cast_failure(failed_type: str) -> str:
    """Classify SPELL_CAST_FAILED reason into queue_fail or actionable category."""
    reason = (failed_type or "").strip().lower()
    if not reason:
        return "other"
    if any(pat in reason for pat in QUEUE_FAIL_PATTERNS):
        return "queue_fail"
    if any(pat in reason for pat in NO_RESOURCE_PATTERNS):
        return "no_resource"
    if any(pat in reason for pat in TARGET_RANGE_PATTERNS):
        return "target_range"
    if any(pat in reason for pat in COOLDOWN_PATTERNS):
        return "cooldown"
    return "other"


class PoteauTracker:
    """Tracks dummy (poteau) pulls for Piloufä/Pilou from WoWCombatLog*.txt lines."""

    def __init__(
        self,
        player_name: str = "Piloufä",
        idle_timeout_s: float = 6.0,
        gcd_gap_threshold_s: float = 1.6,
        min_hits: int = 1,
    ) -> None:
        self.player_name = player_name
        self.idle_timeout_s = idle_timeout_s
        self.gcd_gap_threshold_s = gcd_gap_threshold_s
        self.min_hits = min_hits

        # Persists across pulls so pre-summoned pets/demons stay attributed.
        self.player_guid: str | None = None
        self.owned_guids: set[str] = set()
        self.source_name: str = self.player_name
        self._reset_pull()

    def _reset_pull(self) -> None:
        self.active: bool = False
        self.start_ts: float = 0.0
        self.last_event_ts: float = 0.0
        self.last_wall_ts: float = 0.0
        self.total_damage: int = 0
        self.hits: int = 0
        self.pet_hits: int = 0
        self.summon_count: int = 0
        self.cast_times: list[float] = []
        self.cast_counts: Counter[str] = Counter()
        self.spell_counts: Counter[tuple[int | None, str]] = Counter()
        self.casts_start: int = 0
        self.casts_success: int = 0
        self.casts_failed: int = 0
        self.queue_fail: int = 0
        self.casts_failed_actionable: int = 0
        self.casts_canceled: int = 0
        self.interrupts: int = 0
        self.failed_categories: Counter[str] = Counter()
        self.failed_reasons: Counter[str] = Counter()
        self.actionable_failed_reasons: Counter[str] = Counter()
        self.target_counts: Counter[str] = Counter()
        # True player dead-time tracking (excludes active cast time, pre-pull and end tail).
        self.in_cast: bool = False
        self.in_channel: bool = False
        self.current_cast_spell: str = ""
        self.last_player_busy_end: float | None = None
        self.last_player_spell: str = ""
        self.first_player_cast_ts: float | None = None
        self.last_player_cast_ts: float | None = None
        self.raw_dead_gaps: list[tuple[float, float, str, str]] = []

    def _is_player_name(self, name: str) -> bool:
        if not name or name == "nil":
            return False
        base_name = name.split("-", 1)[0].strip().lower()
        target = self.player_name.strip().lower()
        return base_name == target or base_name.startswith(target)

    def _is_player_or_owned(self, src_guid: str, src_name: str) -> tuple[bool, bool]:
        """Return (matches_player_or_owned, is_owned_pet)."""
        if self.player_guid and src_guid == self.player_guid:
            return True, False
        if src_guid in self.owned_guids:
            return True, True
        if self._is_player_name(src_name):
            return True, False
        return False, False

    @staticmethod
    def _is_dummy(dest_name: str) -> bool:
        lower = dest_name.lower()
        return any(kw in lower for kw in DUMMY_KEYWORDS)

    def _build_summary(self) -> dict[str, Any] | None:
        if not self.active or (self.hits < self.min_hits and not self.cast_times):
            self._reset_pull()
            return None

        duration = max(0.0, self.last_event_ts - self.start_ts)
        effective_duration = duration if duration > 0 else 1.0
        dps = self.total_damage / effective_duration

        gap_events: list[dict[str, Any]] = []
        by_phase = {"debut": 0, "milieu": 0, "fin": 0}
        by_quarter = {"0-25%": 0, "25-50%": 0, "50-75%": 0, "75-100%": 0}
        by_severity = {"1.6-2.5s": 0, "2.5-4.0s": 0, ">=4.0s": 0}

        window_start = self.first_player_cast_ts if self.first_player_cast_ts is not None else self.start_ts
        window_end = self.last_player_cast_ts if self.last_player_cast_ts is not None else self.last_event_ts
        window_duration = max(0.0, window_end - window_start)
        phase_denom = window_duration if window_duration > 0.0 else effective_duration

        gcd_gaps_gt = 0
        max_gap = 0.0
        for gap_start_ts, gap_dur, from_spell, to_spell in self.raw_dead_gaps:
            if gap_dur > max_gap:
                max_gap = gap_dur
            if gap_dur > self.gcd_gap_threshold_s:
                gcd_gaps_gt += 1
                at_s = max(0.0, gap_start_ts - window_start)
                gap_events.append(
                    {
                        "at_s": round(at_s, 2),
                        "gap_s": round(gap_dur, 2),
                        "from": from_spell or "?",
                        "to": to_spell or "?",
                    }
                )
                ratio = (at_s / phase_denom) if phase_denom > 0.0 else 0.0
                if ratio < (1.0 / 3.0):
                    by_phase["debut"] += 1
                elif ratio < (2.0 / 3.0):
                    by_phase["milieu"] += 1
                else:
                    by_phase["fin"] += 1
                if ratio < 0.25:
                    by_quarter["0-25%"] += 1
                elif ratio < 0.50:
                    by_quarter["25-50%"] += 1
                elif ratio < 0.75:
                    by_quarter["50-75%"] += 1
                else:
                    by_quarter["75-100%"] += 1
                if gap_dur < 2.5:
                    by_severity["1.6-2.5s"] += 1
                elif gap_dur < 4.0:
                    by_severity["2.5-4.0s"] += 1
                else:
                    by_severity[">=4.0s"] += 1

        gap_events_largest = sorted(gap_events, key=lambda e: (-e["gap_s"], e["at_s"]))[:5]
        gap_distribution: dict[str, Any] = {
            "threshold_s": self.gcd_gap_threshold_s,
            "count": gcd_gaps_gt,
            "by_phase": by_phase,
            "by_quarter": by_quarter,
            "by_severity": by_severity,
            "largest": gap_events_largest,
        }

        primary_target = self.target_counts.most_common(1)[0][0] if self.target_counts else "Unknown Dummy"
        top_casts = [
            {"spell": spell, "count": count}
            for spell, count in self.cast_counts.most_common(10)
        ]
        minutes = effective_duration / 60.0
        spell_summary = [
            {
                "id": spell_id,
                "name": spell_name,
                "casts": count,
                "casts_per_min": round(count / minutes, 2) if minutes > 0 else 0.0,
            }
            for (spell_id, spell_name), count in self.spell_counts.most_common(12)
        ]

        failed_categories = {
            "no_resource": int(self.failed_categories.get("no_resource", 0)),
            "target_range": int(self.failed_categories.get("target_range", 0)),
            "cooldown": int(self.failed_categories.get("cooldown", 0)),
            "other": int(self.failed_categories.get("other", 0)),
        }

        summary: dict[str, Any] = {
            "mode": "poteau",
            "player": self.source_name,
            "player_guid": self.player_guid,
            "target": primary_target,
            "started_at": datetime.fromtimestamp(self.start_ts).isoformat(timespec="seconds"),
            "ended_at": datetime.fromtimestamp(self.last_event_ts).isoformat(timespec="seconds"),
            "duration_s": round(duration, 2),
            "total_damage": self.total_damage,
            "dps": round(dps, 1),
            "hits": self.hits,
            "pet_hits": self.pet_hits,
            "owned_guids_count": len(self.owned_guids),
            "summons": self.summon_count,
            "casts": len(self.cast_times),
            "casts_start": self.casts_start,
            "casts_success": self.casts_success,
            "casts_failed": self.casts_failed,
            "queue_fail": self.queue_fail,
            "casts_failed_actionable": self.casts_failed_actionable,
            "failed_categories": failed_categories,
            "casts_canceled": self.casts_canceled,
            "interrupts": self.interrupts,
            "gcd_gaps_gt_1_6s": gcd_gaps_gt,
            "max_gap_s": round(max_gap, 2),
            "gap_distribution": gap_distribution,
            "spell_summary": spell_summary,
            "top_casts": top_casts,
        }
        if self.actionable_failed_reasons:
            summary["failed_reasons"] = [
                {"reason": reason, "count": count}
                for reason, count in self.actionable_failed_reasons.most_common(5)
            ]
        self._reset_pull()
        return summary

    def feed_line(self, line: str, wall_now: float | None = None) -> dict[str, Any] | None:
        parsed = parse_combat_line(line)
        if not parsed:
            return None
        ts, fields = parsed
        event = fields[0]

        src_guid = fields[1]
        src_name = fields[2]
        dst_guid = fields[5]
        dst_name = fields[6]

        # Capture player_guid as soon as any line matches the player prefix.
        if self._is_player_name(src_name) and src_guid.startswith("Player-"):
            self.player_guid = src_guid
            self.source_name = src_name

        # Track interrupts targeting the player while a pull is active.
        if event == "SPELL_INTERRUPT" and self.active:
            if (self.player_guid and dst_guid == self.player_guid) or self._is_player_name(dst_name):
                self.interrupts += 1
                if self.in_cast or self.in_channel:
                    self.in_cast = False
                    self.in_channel = False
                    self.last_player_busy_end = ts
                    self.last_player_spell = self.current_cast_spell or self.last_player_spell
                    self.current_cast_spell = ""
            return None

        # Track player channel start/stop when emitted by combat log.
        if event == "SPELL_CHANNEL_START" and self.active:
            is_player_src = (self.player_guid and src_guid == self.player_guid) or self._is_player_name(src_name)
            if is_player_src:
                spell_name = fields[10] if len(fields) > 10 else "Unknown"
                if (
                    self.last_player_busy_end is not None
                    and not self.in_cast
                    and not self.in_channel
                    and ts > self.last_player_busy_end
                ):
                    self.raw_dead_gaps.append(
                        (self.last_player_busy_end, ts - self.last_player_busy_end, self.last_player_spell, spell_name)
                    )
                self.in_channel = True
                self.current_cast_spell = spell_name
                if self.first_player_cast_ts is None:
                    self.first_player_cast_ts = ts
                self.last_player_cast_ts = ts
            return None

        if event == "SPELL_CHANNEL_STOP" and self.active:
            is_player_src = (self.player_guid and src_guid == self.player_guid) or self._is_player_name(src_name)
            if is_player_src and self.in_channel:
                self.in_channel = False
                self.last_player_busy_end = ts
                self.last_player_spell = self.current_cast_spell or self.last_player_spell
                self.current_cast_spell = ""
                self.last_player_cast_ts = ts
            return None

        # Track player failed/canceled/interrupted casts only during an active pull,
        # separating spell-queueing noise from actionable failures.
        if event == "SPELL_CAST_FAILED":
            is_player_src = (self.player_guid and src_guid == self.player_guid) or self._is_player_name(src_name)
            if self.active and is_player_src:
                self.casts_failed += 1
                failed_type = fields[12].strip() if len(fields) > 12 else ""
                reason_lower = failed_type.lower()
                is_cancel = "cancel" in reason_lower or "annul" in reason_lower or "abort" in reason_lower
                is_interrupt = "interrupt" in reason_lower or "interromp" in reason_lower
                if is_cancel:
                    self.casts_canceled += 1
                if is_interrupt:
                    self.interrupts += 1
                if (is_cancel or is_interrupt) and (self.in_cast or self.in_channel):
                    self.in_cast = False
                    self.in_channel = False
                    self.last_player_busy_end = ts
                    self.last_player_spell = self.current_cast_spell or self.last_player_spell
                    self.current_cast_spell = ""

                category = classify_cast_failure(failed_type)
                if category == "queue_fail":
                    self.queue_fail += 1
                else:
                    self.casts_failed_actionable += 1
                    self.failed_categories[category] += 1
                    if failed_type:
                        self.actionable_failed_reasons[failed_type] += 1
                if failed_type:
                    self.failed_reasons[failed_type] += 1
            return None

        # Track summoned demons/pets belonging to the player.
        if event == "SPELL_SUMMON" and self.player_guid and src_guid == self.player_guid:
            if dst_guid and dst_guid != "0000000000000000":
                self.owned_guids.add(dst_guid)
            if self.active:
                spell_name = fields[10] if len(fields) > 10 else "Unknown Summon"
                self.cast_counts[spell_name] += 1
                self.summon_count += 1
                self.last_event_ts = ts
                self.last_wall_ts = time.monotonic() if wall_now is None else wall_now
            return None

        finished: dict[str, Any] | None = None
        if self.active and (ts - self.last_event_ts) > self.idle_timeout_s:
            finished = self._build_summary()

        is_ours, is_pet = self._is_player_or_owned(src_guid, src_name)
        if not is_ours:
            return finished

        is_dummy_target = self._is_dummy(dst_name)
        is_relevant_damage = event in DAMAGE_EVENTS and is_dummy_target
        is_relevant_cast = (
            not is_pet
            and event in {"SPELL_CAST_START", "SPELL_CAST_SUCCESS"}
            and (is_dummy_target or self.active)
        )

        if not (is_relevant_damage or is_relevant_cast):
            return finished

        now = time.monotonic() if wall_now is None else wall_now
        if not self.active:
            self.active = True
            self.start_ts = ts

        self.last_event_ts = ts
        self.last_wall_ts = now

        if is_dummy_target and dst_name:
            self.target_counts[dst_name] += 1

        if is_relevant_damage:
            amount = _extract_damage_amount(event, fields)
            self.total_damage += amount
            self.hits += 1
            if is_pet:
                self.pet_hits += 1
        elif event == "SPELL_CAST_START":
            spell_name = fields[10] if len(fields) > 10 else "Unknown"
            if (
                self.last_player_busy_end is not None
                and not self.in_cast
                and not self.in_channel
                and ts > self.last_player_busy_end
            ):
                self.raw_dead_gaps.append(
                    (self.last_player_busy_end, ts - self.last_player_busy_end, self.last_player_spell, spell_name)
                )
            self.casts_start += 1
            self.in_cast = True
            self.current_cast_spell = spell_name
            if self.first_player_cast_ts is None:
                self.first_player_cast_ts = ts
            self.last_player_cast_ts = ts
        elif event == "SPELL_CAST_SUCCESS":
            spell_id = _parse_int(fields[9]) if len(fields) > 9 else None
            spell_name = fields[10] if len(fields) > 10 else "Unknown"
            if self.in_cast:
                # Finishing a cast we saw start: no dead gap during cast time.
                self.in_cast = False
                self.current_cast_spell = ""
            elif (
                not self.in_channel
                and self.last_player_busy_end is not None
                and ts > self.last_player_busy_end
            ):
                # Instant cast: measure true dead time since previous player busy end.
                self.raw_dead_gaps.append(
                    (self.last_player_busy_end, ts - self.last_player_busy_end, self.last_player_spell, spell_name)
                )
            self.casts_success += 1
            self.cast_times.append(ts)
            self.cast_counts[spell_name] += 1
            self.spell_counts[(spell_id, spell_name)] += 1
            if self.first_player_cast_ts is None:
                self.first_player_cast_ts = ts
            self.last_player_cast_ts = ts
            if not self.in_channel:
                self.last_player_busy_end = ts
                self.last_player_spell = spell_name

        return finished

    def flush(self, wall_now: float | None = None) -> dict[str, Any] | None:
        if not self.active:
            return None
        now = time.monotonic() if wall_now is None else wall_now
        if (now - self.last_wall_ts) >= self.idle_timeout_s:
            return self._build_summary()
        return None

    def finalize(self) -> dict[str, Any] | None:
        return self._build_summary()


def parse_file_full(
    log_path: Path,
    player_name: str = "Piloufä",
    idle_timeout_s: float = 6.0,
) -> list[dict[str, Any]]:
    tracker = PoteauTracker(player_name=player_name, idle_timeout_s=idle_timeout_s)
    sessions: list[dict[str, Any]] = []
    with log_path.open("r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            finished = tracker.feed_line(line)
            if finished is not None:
                sessions.append(finished)
    final = tracker.finalize()
    if final is not None:
        sessions.append(final)
    return sessions


def main() -> None:
    parser = argparse.ArgumentParser(description="Parse WoWCombatLog*.txt pour les pulls poteau.")
    parser.add_argument("--log", type=Path, required=True, help="Chemin vers WoWCombatLog*.txt")
    parser.add_argument(
        "--player",
        type=str,
        default="Piloufä",
        help="Prefixe du personnage suivi (defaut: Piloufä)",
    )
    parser.add_argument(
        "--idle-timeout",
        type=float,
        default=6.0,
        help="Delai d'inactivite (s) avant cloture d'un pull (defaut: 6.0)",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Parse tout le fichier depuis le debut et affiche le JSON des sessions.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Chemin optionnel pour ecrire la derniere session (ex: history/last_pull.json).",
    )
    args = parser.parse_args()

    sessions: list[dict[str, Any]] = []
    if args.full:
        sessions = parse_file_full(
            args.log,
            player_name=args.player,
            idle_timeout_s=args.idle_timeout,
        )
    else:
        sessions = parse_file_full(
            args.log,
            player_name=args.player,
            idle_timeout_s=args.idle_timeout,
        )

    if args.out and sessions:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            json.dumps(sessions[-1], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps(sessions, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
