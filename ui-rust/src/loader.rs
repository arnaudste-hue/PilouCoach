use crate::models::{
    CoachSnapshot, DataLuaStatus, GeminiAnalysisBundle, PullRecord, SimcCacheFile,
};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::SystemTime;

pub const ROOT_DIR: &str = r"C:\temp\PilouCoach";

#[derive(Debug, Clone)]
pub struct CoachPaths {
    pub config_json: PathBuf,
    pub last_pull: PathBuf,
    pub pulls_jsonl: PathBuf,
    pub gemini_analysis: PathBuf,
    pub simc_cache: PathBuf,
    pub data_lua: PathBuf,
    pub watch_coach_py: PathBuf,
}

impl Default for CoachPaths {
    fn default() -> Self {
        let root = PathBuf::from(ROOT_DIR);
        Self {
            config_json: root.join("daemon").join("config.json"),
            last_pull: root.join("history").join("last_pull.json"),
            pulls_jsonl: root.join("history").join("pulls.jsonl"),
            gemini_analysis: root.join("history").join("gemini_analysis.json"),
            simc_cache: root.join("daemon").join("simc_cache.json"),
            data_lua: root.join("addon").join("PilouCoach").join("Data.lua"),
            watch_coach_py: root.join("daemon").join("watch_coach.py"),
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct ConfigForm {
    pub player: String,
    pub wow_dir: String,
    pub combat_log: String,
    pub saved_vars: String,
    pub out_data: String,
    pub last_pull: String,
    pub pulls_history: String,
    pub gemini_file: String,
    pub simc_cache: String,
    pub simc_exe: String,
    pub profile: String,
    pub simc_json: String,
    pub llm_model: String,
    pub ui_lang: String,
}

impl ConfigForm {
    pub fn from_defaults(paths: &CoachPaths) -> Self {
        Self {
            player: "Pilou".to_string(),
            wow_dir: r"C:\Apps\World of Warcraft\_retail_".to_string(),
            combat_log: r"C:\Apps\World of Warcraft\_retail_\Logs\WoWCombatLog.txt".to_string(),
            saved_vars: r"C:\Apps\World of Warcraft\_retail_\WTF\Account\<ACCOUNT>\<REALM>\<CHARACTER>\SavedVariables\PilouCoach.lua".to_string(),
            out_data: paths.data_lua.display().to_string(),
            last_pull: paths.last_pull.display().to_string(),
            pulls_history: paths.pulls_jsonl.display().to_string(),
            gemini_file: paths.gemini_analysis.display().to_string(),
            simc_cache: paths.simc_cache.display().to_string(),
            simc_exe: String::new(),
            profile: String::new(),
            simc_json: PathBuf::from(ROOT_DIR).join("_test_out.json").display().to_string(),
            llm_model: String::new(),
            ui_lang: "fr".to_string(),
        }
    }

    pub fn load(paths: &CoachPaths) -> Self {
        let mut form = Self::from_defaults(paths);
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
                if !s.is_empty() || matches!(k, "simc_exe" | "profile" | "simc_json" | "llm_model") {
                    *cur = s.to_string();
                }
            }
        };
        get_str("player", &mut form.player);
        get_str("wow_dir", &mut form.wow_dir);
        get_str("combat_log", &mut form.combat_log);
        get_str("saved_vars", &mut form.saved_vars);
        get_str("out_data", &mut form.out_data);
        get_str("last_pull", &mut form.last_pull);
        get_str("pulls_history", &mut form.pulls_history);
        get_str("gemini_file", &mut form.gemini_file);
        get_str("simc_cache", &mut form.simc_cache);
        get_str("simc_exe", &mut form.simc_exe);
        get_str("profile", &mut form.profile);
        get_str("simc_json", &mut form.simc_json);
        get_str("llm_model", &mut form.llm_model);
        get_str("ui_lang", &mut form.ui_lang);
        form
    }

    pub fn apply_to_paths(&self, paths: &mut CoachPaths) {
        if !self.out_data.trim().is_empty() {
            paths.data_lua = PathBuf::from(self.out_data.trim());
        }
        if !self.last_pull.trim().is_empty() {
            paths.last_pull = PathBuf::from(self.last_pull.trim());
        }
        if !self.pulls_history.trim().is_empty() {
            paths.pulls_jsonl = PathBuf::from(self.pulls_history.trim());
        }
        if !self.gemini_file.trim().is_empty() {
            paths.gemini_analysis = PathBuf::from(self.gemini_file.trim());
        }
        if !self.simc_cache.trim().is_empty() {
            paths.simc_cache = PathBuf::from(self.simc_cache.trim());
        }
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

        let mut set = |k: &str, v: &str| {
            map.insert(k.to_string(), serde_json::Value::String(v.trim().to_string()));
        };
        set("player", &self.player);
        set("wow_dir", &self.wow_dir);
        set("combat_log", &self.combat_log);
        set("saved_vars", &self.saved_vars);
        set("out_data", &self.out_data);
        set("last_pull", &self.last_pull);
        set("pulls_history", &self.pulls_history);
        set("gemini_file", &self.gemini_file);
        set("simc_cache", &self.simc_cache);
        set("simc_exe", &self.simc_exe);
        set("profile", &self.profile);
        set("simc_json", &self.simc_json);
        set("llm_model", &self.llm_model);
        set("ui_lang", &self.ui_lang);

        let serialized = serde_json::to_string_pretty(&serde_json::Value::Object(map))
            .map_err(|e| e.to_string())?
            + "\n";
        if let Some(parent) = config_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        fs::write(config_path, serialized).map_err(|e| e.to_string())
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
    pub pulls_jsonl: FileStamp,
    pub gemini_analysis: FileStamp,
    pub simc_cache: FileStamp,
    pub data_lua: FileStamp,
}

impl AllStamps {
    pub fn capture(paths: &CoachPaths) -> Self {
        Self {
            last_pull: FileStamp::from_path(&paths.last_pull),
            pulls_jsonl: FileStamp::from_path(&paths.pulls_jsonl),
            gemini_analysis: FileStamp::from_path(&paths.gemini_analysis),
            simc_cache: FileStamp::from_path(&paths.simc_cache),
            data_lua: FileStamp::from_path(&paths.data_lua),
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
            total_items: 0,
            unsimulated_items: 0,
        };
    };

    let mut mode = "inconnu".to_string();
    let mut total_items = 0usize;
    let mut unsimulated_items = 0usize;

    for line in text.lines() {
        let trimmed = line.trim();
        if mode == "inconnu" && trimmed.starts_with("mode = \"") {
            if let Some(rest) = trimmed.strip_prefix("mode = \"") {
                if let Some(end_idx) = rest.find('"') {
                    mode = rest[..end_idx].to_string();
                }
            }
        }
        if trimmed.starts_with('[') && trimmed.contains("simulated =") {
            total_items += 1;
            if trimmed.contains("simulated = false") {
                unsimulated_items += 1;
            }
        }
    }

    DataLuaStatus {
        mode,
        total_items,
        unsimulated_items,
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

    if paths.pulls_jsonl.exists() {
        match read_text_utf8_bom(&paths.pulls_jsonl) {
            Ok(content) => {
                for (idx, raw_line) in content.lines().enumerate() {
                    let line = raw_line.trim();
                    if line.is_empty() {
                        continue;
                    }
                    match serde_json::from_str::<PullRecord>(line) {
                        Ok(rec) => snap.pulls.push(rec),
                        Err(e) => snap
                            .warnings
                            .push(format!("pulls.jsonl L{}: {e}", idx + 1)),
                    }
                }
            }
            Err(e) => snap.warnings.push(e),
        }
    }

    if paths.gemini_analysis.exists() {
        match read_text_utf8_bom(&paths.gemini_analysis).and_then(|s| {
            serde_json::from_str::<GeminiAnalysisBundle>(&s).map_err(|e| e.to_string())
        }) {
            Ok(bundle) => snap.gemini = Some(bundle),
            Err(e) => snap.warnings.push(format!("gemini_analysis.json: {e}")),
        }
    }

    if paths.simc_cache.exists() {
        match read_text_utf8_bom(&paths.simc_cache)
            .and_then(|s| serde_json::from_str::<SimcCacheFile>(&s).map_err(|e| e.to_string()))
        {
            Ok(cache) => snap.simc_cache = Some(cache),
            Err(e) => snap.warnings.push(format!("simc_cache.json: {e}")),
        }
    }

    snap.data_lua = parse_data_lua_status(&paths.data_lua);
    snap
}
