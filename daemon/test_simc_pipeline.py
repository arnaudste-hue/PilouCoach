from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

DAEMON_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = DAEMON_DIR.parent
if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

from pull_coach import (
    analyze_pull_record,
    compute_deltas_cpm,
    compute_duration_bucket,
    infer_desired_targets,
    load_simc_reference,
    resolve_simc_reference_for_pull,
)
from simc_runner import (
    DEFAULT_REF_CACHE_PATH,
    build_simc_profile_for_pull,
    compute_build_ref_key,
    compute_gear_hash,
    export_simc_ref_bundle,
)


def _sample_pull(build_hash: str = "404acfd8", spec_id: int = 266, dps: float = 150000.0) -> dict[str, object]:
    return {
        "mode": "poteau",
        "player": "Piloufä-Uldaman",
        "char_name": "Piloufä",
        "spec_id": spec_id,
        "build_hash": build_hash,
        "target": "Mannequin d'entraînement",
        "scenario_hint": "st",
        "started_at": "2026-12-22T12:00:00",
        "ended_at": "2026-12-22T12:02:00",
        "duration_s": 120.0,
        "total_damage": int(dps * 120.0),
        "dps": dps,
        "hits": 300,
        "gcd_gaps_gt_1_6s": 2,
        "max_gap_s": 1.9,
        "spell_summary": [
            {"id": 686, "name": "Shadow Bolt", "casts": 30, "casts_per_min": 15.0},
        ],
    }


def _sample_ref(build_hash: str = "404acfd8", is_fallback_sample: bool = False, ref_meta: str = "build_simc") -> dict[str, object]:
    return {
        "source": "simc",
        "ref_source": ref_meta,
        "simc_ref_meta": ref_meta,
        "build_hash": build_hash,
        "build_ref_key": f"{build_hash}:st",
        "gear_hash": "abcd1234",
        "buffs_mode": "nobuff",
        "duration_bucket": "180-360s",
        "is_build_matched": ref_meta == "build_simc" and not is_fallback_sample,
        "is_fallback_sample": is_fallback_sample,
        "dps": 162416.3,
        "fight_length_s": 300.0,
        "casts_per_min": 42.0,
        "fight_style": "Patchwerk",
        "desired_targets": 1,
        "simc_version": "1217-01",
        "profile_source": "pilou.simc (sample)" if is_fallback_sample else "Savefile",
        "top_actions": [
            {"id": 686, "name": "Shadow Bolt", "casts": 75, "casts_per_min": 15.0},
        ],
    }


class TestSimcPipelineContract(unittest.TestCase):
    def test_duration_buckets(self) -> None:
        self.assertEqual(compute_duration_bucket(30.0), "0-60s")
        self.assertEqual(compute_duration_bucket(75.0), "60-90s")
        self.assertEqual(compute_duration_bucket(108.25), "90-120s")
        self.assertEqual(compute_duration_bucket(120.0), "120-180s")
        self.assertEqual(compute_duration_bucket(300.0), "180-360s")
        self.assertEqual(compute_duration_bucket(420.0), "360s+")

    def test_gear_hash_stable(self) -> None:
        p1 = "warlock=Pilou\nhead=,id=1,bonus_id=2\nneck=,id=3\n"
        p2 = "warlock=Pilou\nneck=,id=3\nhead=,id=1,bonus_id=2\n"
        self.assertEqual(compute_gear_hash(p1), compute_gear_hash(p2))
        self.assertEqual(len(compute_gear_hash(p1)), 8)

    def test_matched_build_emits_sim_delta(self) -> None:
        pull = _sample_pull("404acfd8", 266, 150000.0)
        ref = _sample_ref("404acfd8", False, "build_simc")
        meta = {
            "build_ref_key": "404acfd8:st",
            "build_hash": "404acfd8",
            "gear_hash": "abcd1234",
            "fight_style": "Patchwerk",
            "desired_targets": 1,
            "scenario": "st",
            "buffs_mode": "nobuff",
            "duration_bucket": "180-360s",
            "source": "build_simc",
            "simc_ref_meta": "build_simc",
            "is_build_matched": True,
            "is_fallback_sample": False,
        }
        analysis = analyze_pull_record([pull], 0, {"items": {}}, simc_ref=ref, simc_enabled=True, simc_ref_meta=meta)
        self.assertEqual(analysis["simc_ref_meta"], "build_simc")
        self.assertTrue(analysis["is_build_matched"])
        self.assertFalse(analysis["is_fallback_sample"])
        self.assertEqual(analysis["gear_hash"], "abcd1234")
        self.assertEqual(analysis["buffs_mode"], "nobuff")
        self.assertEqual(analysis["duration_bucket"], "180-360s")
        self.assertIsNotNone(analysis["sim_delta"])

    def test_mismatched_or_sample_neutralizes_sim_delta(self) -> None:
        pull = _sample_pull("404acfd8", 266, 150000.0)

        # Case 1: generic / mismatched
        generic_ref = _sample_ref("generic", False, "generic_simc")
        generic_meta = {
            "build_hash": "generic",
            "simc_ref_meta": "generic_simc",
            "source": "generic_simc",
            "is_build_matched": False,
            "is_fallback_sample": False,
        }
        a_gen = analyze_pull_record([pull], 0, {"items": {}}, simc_ref=generic_ref, simc_enabled=True, simc_ref_meta=generic_meta)
        self.assertEqual(a_gen["simc_ref_meta"], "generic_simc")
        self.assertFalse(a_gen["is_build_matched"])
        self.assertIsNone(a_gen["sim_delta"])

        # Case 2: fallback sample
        sample_ref = _sample_ref("demo-ref-7a3c", True, "generic_simc")
        sample_meta = {
            "build_hash": "demo-ref-7a3c",
            "simc_ref_meta": "generic_simc",
            "source": "generic_simc",
            "is_build_matched": False,
            "is_fallback_sample": True,
        }
        a_sample = analyze_pull_record([pull], 0, {"items": {}}, simc_ref=sample_ref, simc_enabled=True, simc_ref_meta=sample_meta)
        self.assertTrue(a_sample["is_fallback_sample"])
        self.assertIsNone(a_sample["sim_delta"])

        # Case 3: missing ref
        a_missing = analyze_pull_record([pull], 0, {"items": {}}, simc_ref=None, simc_enabled=True, simc_ref_meta=None)
        self.assertEqual(a_missing["simc_ref_meta"], "missing")
        self.assertFalse(a_missing["is_build_matched"])
        self.assertIsNone(a_missing["sim_delta"])

    def test_legacy_ref_cache_read_and_export(self) -> None:
        if not DEFAULT_REF_CACHE_PATH.exists():
            self.skipTest("simc_ref_cache.json absent")
        ref, meta = resolve_simc_reference_for_pull(
            scenario_hint="st",
            build_hash="404acfd8",
            ref_cache_path=DEFAULT_REF_CACHE_PATH,
        )
        self.assertIsNotNone(ref)
        self.assertEqual(meta["simc_ref_meta"], "build_simc")
        self.assertTrue(meta["is_build_matched"])
        self.assertFalse(meta["is_fallback_sample"])
        self.assertEqual(meta["build_ref_key"], compute_build_ref_key("404acfd8", "st", "nobuff"))

        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "simc_ref_export.json"
            bundle = export_simc_ref_bundle(
                ref_cache_path=DEFAULT_REF_CACHE_PATH,
                export_path=out_path,
                preferred_build_hash="404acfd8",
                preferred_scenario="st",
                profile_path=PROJECT_ROOT / "pilou.simc",
            )
            self.assertIsNotNone(bundle)
            self.assertTrue(out_path.exists())
            parsed = json.loads(out_path.read_text(encoding="utf-8"))
            active = parsed["active"]
            self.assertEqual(active["build_hash"], "404acfd8")
            self.assertEqual(active["spec_id"], 266)
            self.assertEqual(active["simc_ref_meta"], "build_simc")
            self.assertTrue(active["is_build_matched"])
            self.assertFalse(active["is_fallback_sample"])
            self.assertTrue(bool(active["gear_hash"]))

    def test_composite_key_and_profile_generation_st_300s_vs_aoe_108s_nobuff(self) -> None:
        base_profile = (
            'warlock="Piloufä"\n'
            "spec=demonology\n"
            "talents=OLD_DEFAULT_TALENTS\n"
            "head=,id=271546,bonus_id=13334\n"
            "main_hand=,id=245770,bonus_id=12214\n"
        )
        gear_hash = compute_gear_hash(base_profile)
        talent_str = "CoQAMrNP5kak+EBqLfUa3dMm+yMmZGNbM2mZmZWGAAAAAAAwYGDLwAbjWohFjZGLzyMzMmBAmZMzMmZAMzYmBAAYMzMjhhlZMgB"

        # Case 1: Pull ST 300s nobuff
        st_key = compute_build_ref_key(
            "404acfd8",
            "st",
            "nobuff",
            gear_hash=gear_hash,
            desired_targets=1,
            duration_bucket=compute_duration_bucket(300.0),
            buffs_mode="nobuff",
        )
        self.assertEqual(st_key, f"404acfd8:{gear_hash}:st:t1:nobuff:180-360s")
        st_sim, st_max_time, st_buff_opts = build_simc_profile_for_pull(
            base_profile,
            talent_string=talent_str,
            fight_style="Patchwerk",
            desired_targets=1,
            duration_s=300.0,
            buffs_mode="nobuff",
        )
        self.assertEqual(st_max_time, 300)
        self.assertIn(f"talents={talent_str}", st_sim)
        self.assertNotIn("OLD_DEFAULT_TALENTS", st_sim)
        self.assertIn("fight_style=Patchwerk", st_sim)
        self.assertIn("desired_targets=1", st_sim)
        self.assertIn("max_time=300", st_sim)
        self.assertIn("vary_combat_length=0.05", st_sim)
        self.assertIn("optimal_raid=0", st_buff_opts)
        self.assertIn("flask=disabled", st_buff_opts)
        self.assertIn("potion=disabled", st_buff_opts)
        self.assertIn("override.bloodlust=0", st_buff_opts)

        # Case 2: Pull AoE 5 targets ~108.25s nobuff
        aoe_breakdown = [
            {"name": "Mannequin d'entraînement aux dégâts de zone", "damage": 7000000, "pct": 25.0},
            {"name": "Mannequin d'entraînement aux dégâts de zone", "damage": 5500000, "pct": 20.0},
            {"name": "Mannequin d'entraînement aux dégâts de zone", "damage": 5200000, "pct": 19.0},
            {"name": "Mannequin d'entraînement aux dégâts de zone", "damage": 5000000, "pct": 18.0},
            {"name": "Mannequin d'entraînement aux dégâts de zone", "damage": 4900000, "pct": 18.0},
        ]
        detected_targets = infer_desired_targets("aoe", "Mannequin d'entraînement aux dégâts de zone", aoe_breakdown)
        self.assertEqual(detected_targets, 5)
        aoe_key = compute_build_ref_key(
            "404acfd8",
            "aoe",
            "nobuff",
            gear_hash=gear_hash,
            desired_targets=detected_targets,
            duration_bucket=compute_duration_bucket(108.25),
            buffs_mode="nobuff",
        )
        self.assertEqual(aoe_key, f"404acfd8:{gear_hash}:aoe:t5:nobuff:90-120s")
        aoe_sim, aoe_max_time, _ = build_simc_profile_for_pull(
            base_profile,
            talent_string=talent_str,
            fight_style="Patchwerk",
            desired_targets=detected_targets,
            duration_s=108.25,
            buffs_mode="nobuff",
        )
        self.assertEqual(aoe_max_time, 108)
        self.assertIn("desired_targets=5", aoe_sim)
        self.assertIn("max_time=108", aoe_sim)
        self.assertIn("optimal_raid=0", aoe_sim)

    def test_fallback_vs_exact_alignment_for_aoe_108s_pull(self) -> None:
        st_json = PROJECT_ROOT / "history" / "simc_builds" / "404acfd8_st.json"
        aoe_json = PROJECT_ROOT / "history" / "simc_builds" / "404acfd8_aoe.json"
        if not st_json.exists() or not aoe_json.exists():
            self.skipTest("SimC build JSONs absent")

        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "simc_ref_cache.json"
            # Only a 300s ST ref is cached -> AoE 108.25s 5T pull must be flagged as fallback with mismatches
            cache_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "entries": {
                            "404acfd8:st": {
                                "build_hash": "404acfd8",
                                "scenario": "st",
                                "desired_targets": 1,
                                "buff_sig": "nobuff",
                                "buffs_mode": "nobuff",
                                "duration_bucket": "180-360s",
                                "json_path": str(st_json),
                                "updated_at": "2026-12-22T11:12:16",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            ref_fb, meta_fb = resolve_simc_reference_for_pull(
                scenario_hint="aoe",
                build_hash="404acfd8",
                ref_cache_path=cache_path,
                desired_targets=5,
                duration_s=108.25,
                buffs_mode="nobuff",
            )
            self.assertIsNotNone(ref_fb)
            self.assertEqual(meta_fb["ref_matched"], "fallback")
            self.assertIn("scenario_mismatch", meta_fb["mismatch_reasons"])
            self.assertIn("targets_mismatch", meta_fb["mismatch_reasons"])
            self.assertIn("duration_mismatch", meta_fb["mismatch_reasons"])

            # Add an exact aligned AoE 108s 5T entry -> must resolve as exact!
            exact_key = compute_build_ref_key(
                "404acfd8",
                "aoe",
                "nobuff",
                gear_hash="abcd1234",
                desired_targets=5,
                duration_bucket="90-120s",
                buffs_mode="nobuff",
            )
            cache_path.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "entries": {
                            "404acfd8:st": {
                                "build_hash": "404acfd8",
                                "scenario": "st",
                                "desired_targets": 1,
                                "buff_sig": "nobuff",
                                "buffs_mode": "nobuff",
                                "duration_bucket": "180-360s",
                                "json_path": str(st_json),
                                "updated_at": "2026-12-22T11:12:16",
                            },
                            exact_key: {
                                "build_ref_key": exact_key,
                                "build_hash": "404acfd8",
                                "gear_hash": "abcd1234",
                                "scenario": "aoe",
                                "desired_targets": 5,
                                "buff_sig": "nobuff",
                                "buffs_mode": "nobuff",
                                "duration_bucket": "90-120s",
                                "json_path": str(aoe_json),
                                "updated_at": "2026-12-22T12:30:00",
                            },
                        },
                    }
                ),
                encoding="utf-8",
            )
            ref_ex, meta_ex = resolve_simc_reference_for_pull(
                scenario_hint="aoe",
                build_hash="404acfd8",
                ref_cache_path=cache_path,
                desired_targets=5,
                duration_s=108.25,
                gear_hash="abcd1234",
                buffs_mode="nobuff",
            )
            self.assertIsNotNone(ref_ex)
            self.assertEqual(meta_ex["build_ref_key"], exact_key)
            self.assertEqual(meta_ex["ref_matched"], "exact")
            self.assertEqual(meta_ex["mismatch_reasons"], [])

    def test_no_false_not_talented_on_passive_procs_and_fr_spell_id_mapping(self) -> None:
        aoe_json = PROJECT_ROOT / "history" / "simc_builds" / "404acfd8_aoe.json"
        if not aoe_json.exists():
            self.skipTest("404acfd8_aoe.json absent")
        simc_ref = load_simc_reference(aoe_json)
        self.assertIsNotNone(simc_ref)
        assert simc_ref is not None
        simc_ref["talent_string"] = "CoQ_EXACT_MATCH"

        # Active FR pull spells (using French names + real spell_ids)
        pull_spells = [
            {"id": 105174, "name": "Main de Gul’dan", "casts": 18, "casts_per_min": 10.0},
            {"id": 686, "name": "Trait de l'ombre", "casts": 14, "casts_per_min": 7.8},
            {"id": 264178, "name": "Trait démoniaque", "casts": 12, "casts_per_min": 6.6},
            {"id": 196277, "name": "Implosion", "casts": 6, "casts_per_min": 3.3},
            {"id": 104316, "name": "Appel des traqueffrois", "casts": 4, "casts_per_min": 2.2},
            {"id": 265187, "name": "Invocation\xa0: tyran démoniaque", "casts": 2, "casts_per_min": 1.1},
            {"id": 434506, "name": "Éclair infernal", "casts": 2, "casts_per_min": 1.1},
            {"id": 434635, "name": "Dévastation", "casts": 2, "casts_per_min": 1.1},
        ]
        # Intentionally omit passive/pet IDs (104317, 1309535, 1310209) from talent_spell_ids
        talent_ids = [105174, 686, 264178, 196277, 104316, 265187]
        deltas = compute_deltas_cpm(
            pull_spells,
            simc_ref,
            talent_spell_ids=talent_ids,
            pull_talent_string="CoQ_EXACT_MATCH",
        )
        by_id = {d["id"]: d for d in deltas if d.get("id") is not None}

        # Verify FR spells mapped cleanly by spell_id to EN SimC top_actions
        for sid in (434506, 434635, 265187, 196277):
            self.assertIn(sid, by_id, f"Active spell {sid} should be present in SimC top_actions")
            self.assertEqual(by_id[sid]["action_kind"], "cast_actif")
            self.assertGreater(by_id[sid]["pull_cpm"], 0.0)

        # Verify zero false not_talented on passive procs / pet summons
        for d in deltas:
            if d.get("id") in (104317, 279910):
                self.assertEqual(d["status"], "pet_action")
            if d.get("id") in (1309535, 1310209):
                self.assertEqual(d["status"], "proc_passif")
            self.assertNotEqual(d["status"], "not_talented")

    def test_boss_scenario_raid_events_and_cache_key(self) -> None:
        base = "warlock=Pilou\ntalents=ABC\n"
        sim_text, max_time, _ = build_simc_profile_for_pull(
            base,
            fight_style="LightMovement",
            desired_targets=1,
            duration_s=245,
            buffs_mode="raidbuff",
            raid_events=[
                "/adds,count=3,first=45,cooldown=60,duration=18",
                "raid_events+=/invulnerable,first=120,cooldown=180,duration=12",
                "/invalid;rm -rf /",
            ],
            bloodlust_time=180,
        )
        self.assertEqual(max_time, 245)
        self.assertIn("fight_style=LightMovement", sim_text)
        self.assertIn("bloodlust_time=180", sim_text)
        self.assertIn("raid_events+=/adds,count=3,first=45,cooldown=60,duration=18", sim_text)
        self.assertIn("raid_events+=/invulnerable,first=120,cooldown=180,duration=12", sim_text)
        self.assertNotIn("rm -rf", sim_text)

        key_boss = compute_build_ref_key(
            "404acfd8",
            "st",
            gear_hash="abcd1234",
            desired_targets=1,
            duration_bucket="180-360s",
            buffs_mode="raidbuff",
            fight_style="LightMovement",
            scenario_id="boss_2902_ulgrax",
        )
        self.assertEqual(key_boss, "404acfd8:abcd1234:st:t1:raidbuff:180-360s:boss_2902_ulgrax")


if __name__ == "__main__":
    unittest.main()
