use crate::models::{CoachSnapshot, DataLuaStatus, PullRecord, SimcRefStatus};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

const COMMON_WOW_DIRS: &[&str] = &[
    r"C:\Apps\World of Warcraft\_retail_",
    r"C:\Program Files (x86)\World of Warcraft\_retail_",
    r"D:\World of Warcraft\_retail_",
    r"E:\World of Warcraft\_retail_",
];

const COMMON_SIMC_EXES: &[&str] = &[
    r"C:\Apps\SimC\simc.exe",
    r"C:\Program Files\SimulationCraft\simc.exe",
];

#[derive(Debug, Clone)]
pub struct CoachPaths {
    pub root: PathBuf,
    pub config_json: PathBuf,
    pub watch_coach_py: PathBuf,
    pub last_pull: PathBuf,
    pub ai_prompts_dir: PathBuf,
    pub data_lua: PathBuf,
    pub simc_profile: PathBuf,
    pub simc_ref_cache: PathBuf,
}

impl CoachPaths {
    pub fn auto_detect() -> Self {
        let root = detect_project_root();
        Self {
            config_json: root.join("daemon").join("config.json"),
            watch_coach_py: root.join("daemon").join("watch_coach.py"),
            last_pull: root.join("history").join("last_pull.json"),
            ai_prompts_dir: root.join("history").join("ai_prompts"),
            data_lua: root.join("addon").join("PilouCoach").join("Data.lua"),
            simc_profile: root.join("pilou.simc"),
            simc_ref_cache: root.join("daemon").join("simc_ref_cache.json"),
            root,
        }
    }

    pub fn resolve_relative(&self, raw: &str) -> PathBuf {
        let p = PathBuf::from(raw.trim());
        if p.is_absolute() {
            p
        } else {
            self.root.join(p)
        }
    }

    pub fn resolved_web_dir(&self, cfg: &ConfigForm) -> PathBuf {
        let raw = cfg.web_dir.trim();
        if !raw.is_empty() {
            self.resolve_relative(raw)
        } else {
            self.root
                .parent()
                .unwrap_or(&self.root)
                .join("PilouCoachWeb")
        }
    }
}

fn is_project_root(dir: &Path) -> bool {
    dir.join("daemon").join("watch_coach.py").is_file()
}

fn detect_project_root() -> PathBuf {
    if let Ok(exe) = env::current_exe() {
        for ancestor in exe.ancestors() {
            if is_project_root(ancestor) {
                return ancestor.to_path_buf();
            }
        }
    }
    if let Ok(cwd) = env::current_dir() {
        for ancestor in cwd.ancestors() {
            if is_project_root(ancestor) {
                return ancestor.to_path_buf();
            }
        }
    }
    if let Some(parent) = Path::new(env!("CARGO_MANIFEST_DIR")).parent() {
        if is_project_root(parent) {
            return parent.to_path_buf();
        }
    }
    PathBuf::from(r"C:\temp\PilouCoach")
}

#[derive(Debug, Clone, Default)]
pub struct ConfigForm {
    pub web_url: String,
    pub web_dir: String,
    pub wow_dir: String,
    pub combat_log: String,
    pub saved_vars: String,
    pub simc_exe: String,
    pub profile: String,
    pub llm_endpoint: String,
    pub llm_api_key: String,
    pub llm_model: String,
}

impl ConfigForm {
    pub fn load(paths: &CoachPaths) -> Self {
        let mut form = Self::default();
        let Ok(raw) = read_text_utf8_bom(&paths.config_json) else {
            return form;
        };
        let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
            return form;
        };
        let Some(obj) = val.as_object() else {
            return form;
        };
        let get_str = |k: &str, cur: &mut String| {
            if let Some(s) = obj.get(k).and_then(|v| v.as_str()) {
                *cur = s.trim().to_string();
            }
        };
        get_str("web_url", &mut form.web_url);
        get_str("web_dir", &mut form.web_dir);
        get_str("wow_dir", &mut form.wow_dir);
        get_str("combat_log", &mut form.combat_log);
        get_str("saved_vars", &mut form.saved_vars);
        get_str("simc_exe", &mut form.simc_exe);
        get_str("profile", &mut form.profile);
        get_str("llm_endpoint", &mut form.llm_endpoint);
        get_str("llm_api_key", &mut form.llm_api_key);
        get_str("llm_model", &mut form.llm_model);
        form
    }

    pub fn save(&self, config_path: &Path) -> Result<(), String> {
        let mut map = match read_text_utf8_bom(config_path)
            .ok()
            .and_then(|raw| serde_json::from_str::<serde_json::Value>(&raw).ok())
            .and_then(|v| v.as_object().cloned())
        {
            Some(existing) => existing,
            None => serde_json::Map::new(),
        };

        let has_web_dir = map.contains_key("web_dir");
        let has_llm_endpoint = map.contains_key("llm_endpoint");
        let has_llm_api_key = map.contains_key("llm_api_key");
        let mut set = |k: &str, v: &str| {
            map.insert(k.to_string(), serde_json::Value::String(v.trim().to_string()));
        };
        set("web_url", &self.web_url);
        if !self.web_dir.trim().is_empty() || has_web_dir {
            set("web_dir", &self.web_dir);
        }
        set("wow_dir", &self.wow_dir);
        set("combat_log", &self.combat_log);
        set("saved_vars", &self.saved_vars);
        set("simc_exe", &self.simc_exe);
        set("profile", &self.profile);
        if !self.llm_endpoint.trim().is_empty() || has_llm_endpoint {
            set("llm_endpoint", &self.llm_endpoint);
        }
        if !self.llm_api_key.trim().is_empty() || has_llm_api_key {
            set("llm_api_key", &self.llm_api_key);
        }
        set("llm_model", &self.llm_model);

        let serialized = serde_json::to_string_pretty(&serde_json::Value::Object(map))
            .map_err(|e| e.to_string())?
            + "\n";
        if let Some(parent) = config_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        fs::write(config_path, serialized).map_err(|e| e.to_string())
    }
}

#[derive(Debug, Clone)]
pub struct CheckItem {
    pub ok: bool,
    pub detail: String,
}

#[derive(Debug, Clone)]
pub struct HealthChecks {
    pub wow_logs: CheckItem,
    pub saved_vars: CheckItem,
    pub simc_exe: CheckItem,
    pub simc_profile: CheckItem,
    pub llm: CheckItem,
}

impl HealthChecks {
    pub fn any_missing(&self) -> bool {
        !(self.wow_logs.ok
            && self.saved_vars.ok
            && self.simc_exe.ok
            && self.simc_profile.ok)
    }

    pub fn run(paths: &CoachPaths, cfg: &ConfigForm) -> Self {
        let wow_logs = check_wow_logs(cfg);
        let saved_vars = check_saved_vars(cfg);
        let simc_exe = check_simc_exe(paths, cfg);
        let simc_profile = check_simc_profile(paths, cfg);
        let llm = check_llm(cfg);

        Self {
            wow_logs,
            saved_vars,
            simc_exe,
            simc_profile,
            llm,
        }
    }
}

fn find_latest_combat_log(logs_dir: &Path) -> Option<PathBuf> {
    let entries = fs::read_dir(logs_dir).ok()?;
    let mut best: Option<(SystemTime, PathBuf)> = None;
    for entry in entries.flatten() {
        let path = entry.path();
        if !path.is_file() {
            continue;
        }
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        let lower = name.to_lowercase();
        if lower.starts_with("wowcombatlog-") && lower.ends_with(".txt") {
            let mtime = entry
                .metadata()
                .and_then(|m| m.modified())
                .unwrap_or(SystemTime::UNIX_EPOCH);
            if best.as_ref().map(|(t, _)| mtime > *t).unwrap_or(true) {
                best = Some((mtime, path));
            }
        }
    }
    best.map(|(_, p)| p)
}

fn check_wow_logs(cfg: &ConfigForm) -> CheckItem {
    let mut candidate_dirs: Vec<PathBuf> = Vec::new();
    let cl = cfg.combat_log.trim();
    if !cl.is_empty() {
        let p = PathBuf::from(cl);
        if p.is_dir() {
            candidate_dirs.push(p);
        } else if let Some(parent) = p.parent() {
            candidate_dirs.push(parent.to_path_buf());
        }
    }
    let wd = cfg.wow_dir.trim();
    if !wd.is_empty() {
        candidate_dirs.push(PathBuf::from(wd).join("Logs"));
    }
    for common in COMMON_WOW_DIRS {
        candidate_dirs.push(Path::new(common).join("Logs"));
    }

    for dir in candidate_dirs {
        if let Some(latest) = find_latest_combat_log(&dir) {
            let name = latest
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("WoWCombatLog-*.txt");
            return CheckItem {
                ok: true,
                detail: name.to_string(),
            };
        }
        let fallback = dir.join("WoWCombatLog.txt");
        if fallback.is_file() {
            return CheckItem {
                ok: true,
                detail: "WoWCombatLog.txt".to_string(),
            };
        }
    }

    CheckItem {
        ok: false,
        detail: "WoWCombatLog-*.txt introuvable".to_string(),
    }
}

fn scan_saved_vars_in_wow_dir(wow_dir: &Path) -> Option<PathBuf> {
    let accounts_dir = wow_dir.join("WTF").join("Account");
    let accounts = fs::read_dir(accounts_dir).ok()?;
    let mut best: Option<(SystemTime, PathBuf)> = None;
    for acc in accounts.flatten() {
        let acc_path = acc.path();
        if !acc_path.is_dir() {
            continue;
        }
        let Ok(realms) = fs::read_dir(acc_path) else {
            continue;
        };
        for realm in realms.flatten() {
            let realm_path = realm.path();
            if !realm_path.is_dir() {
                continue;
            }
            let Ok(chars) = fs::read_dir(realm_path) else {
                continue;
            };
            for ch in chars.flatten() {
                let sv = ch.path().join("SavedVariables").join("PilouCoach.lua");
                if sv.is_file() {
                    let mtime = fs::metadata(&sv)
                        .and_then(|m| m.modified())
                        .unwrap_or(SystemTime::UNIX_EPOCH);
                    if best.as_ref().map(|(t, _)| mtime > *t).unwrap_or(true) {
                        best = Some((mtime, sv));
                    }
                }
            }
        }
    }
    best.map(|(_, p)| p)
}

fn check_saved_vars(cfg: &ConfigForm) -> CheckItem {
    let sv = cfg.saved_vars.trim();
    if !sv.is_empty() && !sv.contains('<') {
        let p = PathBuf::from(sv);
        if p.is_file() {
            return CheckItem {
                ok: true,
                detail: p
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or("PilouCoach.lua")
                    .to_string(),
            };
        }
    }

    let mut wow_dirs: Vec<PathBuf> = Vec::new();
    if !cfg.wow_dir.trim().is_empty() {
        wow_dirs.push(PathBuf::from(cfg.wow_dir.trim()));
    }
    for common in COMMON_WOW_DIRS {
        wow_dirs.push(PathBuf::from(common));
    }

    for dir in wow_dirs {
        if let Some(found) = scan_saved_vars_in_wow_dir(&dir) {
            let short = found
                .parent()
                .and_then(|p| p.parent())
                .and_then(|p| p.file_name())
                .and_then(|n| n.to_str())
                .map(|ch| format!("{ch}\\PilouCoach.lua"))
                .unwrap_or_else(|| "PilouCoach.lua".to_string());
            return CheckItem {
                ok: true,
                detail: short,
            };
        }
    }

    CheckItem {
        ok: false,
        detail: "PilouCoach.lua introuvable".to_string(),
    }
}

fn check_simc_exe(paths: &CoachPaths, cfg: &ConfigForm) -> CheckItem {
    let configured = cfg.simc_exe.trim();
    if !configured.is_empty() {
        let p = paths.resolve_relative(configured);
        if p.is_file() {
            return CheckItem {
                ok: true,
                detail: p.display().to_string(),
            };
        }
    }
    for candidate in COMMON_SIMC_EXES {
        let p = Path::new(candidate);
        if p.is_file() {
            return CheckItem {
                ok: true,
                detail: p.display().to_string(),
            };
        }
    }
    if let Some(path_var) = env::var_os("PATH") {
        for dir in env::split_paths(&path_var) {
            let p = dir.join("simc.exe");
            if p.is_file() {
                return CheckItem {
                    ok: true,
                    detail: p.display().to_string(),
                };
            }
        }
    }
    CheckItem {
        ok: false,
        detail: "simc.exe introuvable".to_string(),
    }
}

fn check_simc_profile(paths: &CoachPaths, cfg: &ConfigForm) -> CheckItem {
    let candidate = if !cfg.profile.trim().is_empty() {
        paths.resolve_relative(&cfg.profile)
    } else {
        paths.simc_profile.clone()
    };
    if candidate.is_file() {
        let name = candidate
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("pilou.simc");
        return CheckItem {
            ok: true,
            detail: name.to_string(),
        };
    }
    CheckItem {
        ok: false,
        detail: "pilou.simc introuvable".to_string(),
    }
}

fn non_empty_env(name: &str) -> bool {
    env::var(name).map(|v| !v.trim().is_empty()).unwrap_or(false)
}

fn check_llm(cfg: &ConfigForm) -> CheckItem {
    for var in [
        "GEMINI_API_KEY",
        "PILOU_LLM_ENDPOINT",
        "PILOU_LLM_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
    ] {
        if non_empty_env(var) {
            return CheckItem {
                ok: true,
                detail: var.to_string(),
            };
        }
    }
    if !cfg.llm_endpoint.trim().is_empty() {
        return CheckItem {
            ok: true,
            detail: "config.json (endpoint)".to_string(),
        };
    }
    if !cfg.llm_api_key.trim().is_empty() {
        return CheckItem {
            ok: true,
            detail: "config.json (clé API)".to_string(),
        };
    }
    CheckItem {
        ok: false,
        detail: "optionnel (prompt IA tiers manuel)".to_string(),
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct FileStamp {
    pub exists: bool,
    pub len: u64,
    pub modified: Option<SystemTime>,
}

impl FileStamp {
    pub fn from_path(path: &Path) -> Self {
        match fs::metadata(path) {
            Ok(meta) => Self {
                exists: true,
                len: meta.len(),
                modified: meta.modified().ok(),
            },
            Err(_) => Self::default(),
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub struct AllStamps {
    pub last_pull: FileStamp,
    pub data_lua: FileStamp,
    pub simc_ref_cache: FileStamp,
}

impl AllStamps {
    pub fn capture(paths: &CoachPaths) -> Self {
        Self {
            last_pull: FileStamp::from_path(&paths.last_pull),
            data_lua: FileStamp::from_path(&paths.data_lua),
            simc_ref_cache: FileStamp::from_path(&paths.simc_ref_cache),
        }
    }
}

fn read_text_utf8_bom(path: &Path) -> Result<String, String> {
    let raw = fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
    Ok(raw.strip_prefix('\u{feff}').unwrap_or(&raw).to_string())
}

fn parse_data_lua_status(path: &Path) -> DataLuaStatus {
    let Ok(text) = read_text_utf8_bom(path) else {
        return DataLuaStatus {
            mode: "absent".to_string(),
        };
    };

    for line in text.lines() {
        let trimmed = line.trim();
        if let Some(rest) = trimmed.strip_prefix("mode = \"") {
            if let Some(end_idx) = rest.find('"') {
                return DataLuaStatus {
                    mode: rest[..end_idx].to_string(),
                };
            }
        }
    }

    DataLuaStatus {
        mode: "inconnu".to_string(),
    }
}

fn load_simc_ref_status(path: &Path, last_pull: Option<&PullRecord>) -> SimcRefStatus {
    let Some(pull) = last_pull else {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: "en attente d'un pull".to_string(),
        };
    };
    let hash = pull.build_hash.trim();
    if hash.is_empty() {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: "build_hash absent".to_string(),
        };
    }
    let scenario = if pull.scenario_hint.trim().is_empty() {
        "st"
    } else {
        pull.scenario_hint.trim()
    };
    let want_key = format!("{hash}:{scenario}");
    let want_buff = pull.buff_sig();

    let Ok(raw) = read_text_utf8_bom(path) else {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: format!("cache absent ({want_key})"),
        };
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: "simc_ref_cache.json invalide".to_string(),
        };
    };
    let Some(entries) = val.get("entries").and_then(|v| v.as_object()) else {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: format!("entrée manquante ({want_key})"),
        };
    };
    let Some(entry) = entries.get(&want_key) else {
        return SimcRefStatus {
            matched: false,
            partial: false,
            detail: format!("non simulé ({want_key})"),
        };
    };

    let json_path = entry
        .get("json_path")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let file_exists = !json_path.is_empty() && Path::new(json_path).is_file();
    let entry_buff = entry
        .get("buff_sig")
        .and_then(|v| v.as_str())
        .unwrap_or("nobuff");
    let dps_opt = entry.get("dps").and_then(|v| v.as_f64());
    let dps_str = dps_opt
        .map(|d| format!("{:.0} DPS", d.round()))
        .unwrap_or_else(|| "?".to_string());

    if !file_exists {
        return SimcRefStatus {
            matched: false,
            partial: true,
            detail: format!("{want_key} · JSON manquant"),
        };
    }
    if entry_buff != want_buff {
        return SimcRefStatus {
            matched: false,
            partial: true,
            detail: format!("{want_key} · buffs ≠ ({entry_buff} vs {want_buff})"),
        };
    }

    SimcRefStatus {
        matched: true,
        partial: false,
        detail: format!("{want_key} · {dps_str} · {entry_buff}"),
    }
}

pub fn load_snapshot(paths: &CoachPaths) -> CoachSnapshot {
    let mut snap = CoachSnapshot::default();

    if paths.last_pull.exists() {
        match read_text_utf8_bom(&paths.last_pull)
            .and_then(|s| serde_json::from_str::<PullRecord>(&s).map_err(|e| e.to_string()))
        {
            Ok(rec) => snap.last_pull = Some(rec),
            Err(e) => snap.warnings.push(format!("last_pull.json: {e}")),
        }
    }

    snap.data_lua = parse_data_lua_status(&paths.data_lua);
    snap.simc_ref = load_simc_ref_status(&paths.simc_ref_cache, snap.last_pull.as_ref());
    snap
}
