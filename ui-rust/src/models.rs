use serde::Deserialize;

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PullRecord {
    #[serde(default)]
    pub ended_at: String,
    #[serde(default)]
    pub dps: f64,
    #[serde(default)]
    pub player: String,
    #[serde(default)]
    pub char_name: String,
    #[serde(default)]
    pub spec_id: Option<u32>,
}

impl PullRecord {
    pub fn short_time(&self) -> String {
        if let Some((_, time_part)) = self.ended_at.split_once('T') {
            time_part.to_string()
        } else if self.ended_at.is_empty() {
            "—".to_string()
        } else {
            self.ended_at.clone()
        }
    }

    pub fn display_char_spec(&self) -> String {
        let name = if !self.char_name.trim().is_empty() {
            self.char_name.trim()
        } else {
            self.player.split('-').next().unwrap_or("").trim()
        };
        match (name.is_empty(), self.spec_id) {
            (false, Some(spec)) => format!("{name} · spec {spec}"),
            (false, None) => name.to_string(),
            (true, Some(spec)) => format!("spec {spec}"),
            (true, None) => "—".to_string(),
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct DataLuaStatus {
    pub mode: String,
}

#[derive(Debug, Clone, Default)]
pub struct CoachSnapshot {
    pub last_pull: Option<PullRecord>,
    pub data_lua: DataLuaStatus,
    pub warnings: Vec<String>,
}
