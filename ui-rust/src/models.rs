use serde::Deserialize;

#[derive(Debug, Clone, Default, Deserialize)]
pub struct BuffsDetected {
    #[serde(default)]
    pub bloodlust: bool,
    #[serde(default)]
    pub flask: bool,
    #[serde(default)]
    pub food: bool,
    #[serde(default)]
    pub potion: bool,
    #[serde(default)]
    pub augmentation: bool,
    #[serde(default)]
    pub temporary_enchant: bool,
    #[serde(default)]
    pub raid_buffs: Vec<String>,
}

impl BuffsDetected {
    pub fn signature(&self) -> String {
        let mut parts: Vec<String> = Vec::new();
        if self.bloodlust {
            parts.push("bl".to_string());
        }
        if self.flask {
            parts.push("flask".to_string());
        }
        if self.food {
            parts.push("food".to_string());
        }
        if self.potion {
            parts.push("pot".to_string());
        }
        if self.augmentation {
            parts.push("aug".to_string());
        }
        if self.temporary_enchant {
            parts.push("tench".to_string());
        }
        if !self.raid_buffs.is_empty() {
            let mut rb = self.raid_buffs.clone();
            rb.sort();
            parts.push(format!("rb:{}", rb.join("+")));
        }
        if parts.is_empty() {
            "nobuff".to_string()
        } else {
            parts.join(",")
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PullRecord {
    #[serde(default)]
    pub ended_at: String,
    #[serde(default)]
    pub duration_s: f64,
    #[serde(default)]
    pub dps: f64,
    #[serde(default)]
    pub player: String,
    #[serde(default)]
    pub char_name: String,
    #[serde(default)]
    pub spec_id: Option<u32>,
    #[serde(default)]
    pub scenario_hint: String,
    #[serde(default)]
    pub build_hash: String,
    #[serde(default)]
    pub talent_spell_ids: Vec<u32>,
    #[serde(default)]
    pub buffs_detected: Option<BuffsDetected>,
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

    pub fn buff_sig(&self) -> String {
        self.buffs_detected
            .as_ref()
            .map(|b| b.signature())
            .unwrap_or_else(|| "nobuff".to_string())
    }
}

#[derive(Debug, Clone, Default)]
pub struct SimcRefStatus {
    pub matched: bool,
    pub partial: bool,
    pub detail: String,
}

#[derive(Debug, Clone, Default)]
pub struct DataLuaStatus {
    pub mode: String,
}

#[derive(Debug, Clone, Default)]
pub struct CoachSnapshot {
    pub last_pull: Option<PullRecord>,
    pub data_lua: DataLuaStatus,
    pub simc_ref: SimcRefStatus,
    pub warnings: Vec<String>,
}
