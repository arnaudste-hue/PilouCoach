from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DAEMON_DIR = PROJECT_ROOT / "daemon"
WEB_ROOT = Path(r"C:\temp\PilouCoachWeb")

if str(DAEMON_DIR) not in sys.path:
    sys.path.insert(0, str(DAEMON_DIR))

from simc_runner import (
    DEFAULT_REF_CACHE_PATH,
    DEFAULT_REF_EXPORT_PATH,
    export_simc_ref_bundle,
)


def main() -> int:
    errors: list[str] = []

    print("[check_sync] 1/3 Exporting & verifying Piloufä dummy reference (404acfd8, spec_id=266)...")
    profile_path = PROJECT_ROOT / "pilou.simc"
    bundle = export_simc_ref_bundle(
        ref_cache_path=DEFAULT_REF_CACHE_PATH,
        export_path=DEFAULT_REF_EXPORT_PATH,
        preferred_build_hash="404acfd8",
        preferred_scenario="st",
        profile_path=profile_path if profile_path.exists() else None,
    )
    if not bundle or not DEFAULT_REF_EXPORT_PATH.exists():
        errors.append("history/simc_ref_export.json n'a pas pu être généré.")
    else:
        active = bundle.get("active")
        if not isinstance(active, dict):
            errors.append("Aucune référence active dans simc_ref_export.json.")
        else:
            bhash = active.get("build_hash")
            spec_id = active.get("spec_id")
            if bhash != "404acfd8" or spec_id != 266:
                errors.append(f"Référence active inattendue: build_hash={bhash}, spec_id={spec_id}")
            if active.get("is_fallback_sample") is True:
                errors.append("La référence active est un fallback sample au lieu du vrai profil.")
            print(
                f"  OK: build_ref_key={active.get('build_ref_key')} | spec_id={spec_id} | "
                f"gear_hash={active.get('gear_hash')} | buffs_mode={active.get('buffs_mode')} | "
                f"duration_bucket={active.get('duration_bucket')} | dps={active.get('dps')}"
            )

    print("[check_sync] 2/3 Checking shared paths/ports coherence...")
    if not WEB_ROOT.exists():
        errors.append(f"PilouCoachWeb introuvable ({WEB_ROOT})")
    else:
        server_ts = WEB_ROOT / "server.ts"
        if not server_ts.exists():
            errors.append("PilouCoachWeb/server.ts introuvable.")
        else:
            txt = server_ts.read_text(encoding="utf-8", errors="ignore")
            for token in ("/api/daemon/simc-ref", "simc_ref_export.json", "const PORT = 3000"):
                if token not in txt:
                    errors.append(f"server.ts ne contient pas '{token}'.")
            print("  OK: port 3000, /api/daemon/simc-ref et simc_ref_export.json cohérents.")

    print("[check_sync] 3/3 Running Python tests...")
    py_test = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", str(DAEMON_DIR), "-p", "test_*.py", "-v"],
        cwd=str(PROJECT_ROOT),
        check=False,
    )
    if py_test.returncode != 0:
        errors.append("Les tests Python daemon/test_simc_pipeline.py ont échoué.")

    if errors:
        print("[check_sync] ECHEC:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print("[check_sync] OK: Synchronisation PilouCoach <-> PilouCoachWeb valide.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
