use serde::Deserialize;
use std::collections::HashMap;

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GapEvent {
    #[serde(default)]
    pub at_s: f64,
    #[serde(default)]
    pub gap_s: f64,
    #[serde(default)]
    pub from: String,
    #[serde(default)]
    pub to: String,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GapDistribution {
    #[serde(default)]
    pub threshold_s: f64,
    #[serde(default)]
    pub count: usize,
    #[serde(default)]
    pub by_phase: HashMap<String, usize>,
    #[serde(default)]
    pub largest: Vec<GapEvent>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SpellEntry {
    pub id: Option<u64>,
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub casts: f64,
    #[serde(default)]
    pub casts_per_min: f64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct DeltaVsPrev {
    #[serde(default)]
    pub dps: f64,
    pub dps_pct: Option<f64>,
    #[serde(default)]
    pub gcd_gaps_gt_1_6s: i64,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct PullRecord {
    #[serde(default)]
    pub mode: String,
    #[serde(default)]
    pub player: String,
    #[serde(default)]
    pub target: String,
    #[serde(default)]
    pub started_at: String,
    #[serde(default)]
    pub ended_at: String,
    #[serde(default)]
    pub duration_s: f64,
    #[serde(default)]
    pub total_damage: u64,
    #[serde(default)]
    pub dps: f64,
    #[serde(default)]
    pub hits: usize,
    #[serde(default)]
    pub casts: usize,
    #[serde(default)]
    pub casts_success: Option<usize>,
    #[serde(default)]
    pub casts_canceled: usize,
    #[serde(default)]
    pub interrupts: usize,
    #[serde(default)]
    pub gcd_gaps_gt_1_6s: usize,
    #[serde(default)]
    pub max_gap_s: f64,
    #[serde(default)]
    pub gap_distribution: Option<GapDistribution>,
    #[serde(default)]
    pub spell_summary: Vec<SpellEntry>,
    #[serde(default)]
    pub delta_vs_prev: Option<DeltaVsPrev>,
}

impl PullRecord {
    pub fn effective_casts_success(&self) -> usize {
        self.casts_success.unwrap_or(self.casts)
    }

    pub fn casts_per_min(&self) -> f64 {
        if self.duration_s <= 0.0 {
            return 0.0;
        }
        (self.effective_casts_success() as f64) / (self.duration_s / 60.0)
    }

    pub fn short_time(&self) -> String {
        if let Some((_, time_part)) = self.ended_at.split_once('T') {
            time_part.to_string()
        } else {
            self.ended_at.clone()
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct ReferenceExtract {
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub dps: f64,
    #[serde(default)]
    pub fight_length_s: f64,
    #[serde(default)]
    pub casts_per_min: f64,
    #[serde(default)]
    pub top_actions: Vec<SpellEntry>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CastCountersCompact {
    #[serde(default)]
    pub casts_per_min: f64,
    #[serde(default)]
    pub casts_canceled: usize,
    #[serde(default)]
    pub interrupts: usize,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct CompactPayload {
    #[serde(default)]
    pub duration_s: f64,
    #[serde(default)]
    pub dps: f64,
    #[serde(default)]
    pub gcd_gaps_gt_1_6s: usize,
    #[serde(default)]
    pub max_gap_s: f64,
    #[serde(default)]
    pub gap_distribution: Option<GapDistribution>,
    #[serde(default)]
    pub casts: Option<CastCountersCompact>,
    #[serde(default)]
    pub spell_summary: Vec<SpellEntry>,
    #[serde(default)]
    pub reference: Option<ReferenceExtract>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct LlmResult {
    #[serde(default)]
    pub status: String,
    #[serde(default)]
    pub cached: bool,
    #[serde(default)]
    pub hash: String,
    #[serde(default)]
    pub model: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub error: String,
    #[serde(default)]
    pub prompt_tokens: u64,
    #[serde(default)]
    pub completion_tokens: u64,
    #[serde(default)]
    pub cached_prompt_tokens: u64,
    #[serde(default)]
    pub cached_completion_tokens: u64,
    // Optional explicit structured fields from future daemon updates.
    pub diagnostic: Option<String>,
    pub point_critique: Option<String>,
    pub action_prochain_pull: Option<String>,
}

impl LlmResult {
    /// Returns (diagnostic, point_critique, action_prochain_pull).
    /// Supports both explicit JSON keys and the 3-line text format produced by llm_coach.py.
    pub fn structured_advice(&self) -> (String, String, String) {
        if self.diagnostic.is_some()
            || self.point_critique.is_some()
            || self.action_prochain_pull.is_some()
        {
            return (
                self.diagnostic.clone().unwrap_or_default(),
                self.point_critique.clone().unwrap_or_default(),
                self.action_prochain_pull.clone().unwrap_or_default(),
            );
        }

        let lines: Vec<String> = self
            .text
            .lines()
            .map(|l| strip_list_prefix(l.trim()))
            .filter(|l| !l.is_empty())
            .collect();

        let d = lines.first().cloned().unwrap_or_default();
        let p = lines.get(1).cloned().unwrap_or_default();
        let a = lines.get(2).cloned().unwrap_or_default();
        (d, p, a)
    }
}

fn strip_list_prefix(line: &str) -> String {
    let trimmed = line.trim_start();
    for prefix in ["1)", "2)", "3)", "1.", "2.", "3.", "- ", "* "] {
        if let Some(rest) = trimmed.strip_prefix(prefix) {
            return rest.trim().to_string();
        }
    }
    trimmed.to_string()
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct GeminiAnalysisBundle {
    #[serde(default)]
    pub generated_at: String,
    #[serde(default)]
    pub pull_hash: String,
    #[serde(default)]
    pub compact_payload: Option<CompactPayload>,
    #[serde(default)]
    pub coach_summary_text: String,
    #[serde(default)]
    pub llm: Option<LlmResult>,
}

#[derive(Debug, Clone, Default, Deserialize)]
pub struct SimcCacheFile {
    #[serde(default)]
    pub version: u32,
    #[serde(default)]
    pub updated_at: String,
    #[serde(default)]
    pub entries: HashMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Default)]
pub struct DataLuaStatus {
    pub mode: String,
    pub total_items: usize,
    pub unsimulated_items: usize,
}

#[derive(Debug, Clone, Default)]
pub struct CoachSnapshot {
    pub last_pull: Option<PullRecord>,
    pub pulls: Vec<PullRecord>,
    pub gemini: Option<GeminiAnalysisBundle>,
    pub simc_cache: Option<SimcCacheFile>,
    pub data_lua: DataLuaStatus,
    pub warnings: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct SpellRow {
    pub id: Option<u64>,
    pub name: String,
    pub real_cpm: f64,
    pub simc_cpm: Option<f64>,
    pub delta_cpm: Option<f64>,
}

pub fn build_spell_rows(
    real_spells: &[SpellEntry],
    simc_actions: &[SpellEntry],
) -> Vec<SpellRow> {
    let mut simc_by_id: HashMap<u64, &SpellEntry> = HashMap::new();
    let mut simc_by_name: HashMap<String, &SpellEntry> = HashMap::new();
    for act in simc_actions {
        if let Some(id) = act.id {
            simc_by_id.insert(id, act);
        }
        simc_by_name.insert(act.name.to_lowercase(), act);
    }

    let mut matched_ids = std::collections::HashSet::new();
    let mut rows = Vec::new();

    for real in real_spells {
        let matched = real
            .id
            .and_then(|id| simc_by_id.get(&id).copied())
            .or_else(|| simc_by_name.get(&real.name.to_lowercase()).copied());

        if let Some(m) = matched {
            if let Some(id) = m.id {
                matched_ids.insert(id);
            }
        }

        let simc_cpm = matched.map(|m| m.casts_per_min);
        let delta_cpm = simc_cpm.map(|s| real.casts_per_min - s);
        rows.push(SpellRow {
            id: real.id,
            name: real.name.clone(),
            real_cpm: real.casts_per_min,
            simc_cpm,
            delta_cpm,
        });
    }

    // Also include top unmatched SimC actions so missing casts stand out.
    for act in simc_actions {
        if let Some(id) = act.id {
            if matched_ids.contains(&id) {
                continue;
            }
        }
        rows.push(SpellRow {
            id: act.id,
            name: act.name.clone(),
            real_cpm: 0.0,
            simc_cpm: Some(act.casts_per_min),
            delta_cpm: Some(-act.casts_per_min),
        });
    }

    rows
}
