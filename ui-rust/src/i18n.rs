#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Lang {
    Fr,
    En,
}

impl Lang {
    pub fn from_code(code: &str) -> Self {
        if code.trim().eq_ignore_ascii_case("en") {
            Self::En
        } else {
            Self::Fr
        }
    }

    pub fn code(self) -> &'static str {
        match self {
            Self::Fr => "fr",
            Self::En => "en",
        }
    }

    pub fn toggle(self) -> Self {
        match self {
            Self::Fr => Self::En,
            Self::En => Self::Fr,
        }
    }
}

pub struct Strings {
    pub history: &'static str,
    pub no_pull: &'static str,
    pub waiting_pull: &'static str,
    pub reanalyze: &'static str,
    pub analyzing: &'static str,
    pub reprocess_log: &'static str,
    pub config_btn: &'static str,
    pub show_log: &'static str,
    pub hide_log: &'static str,
    pub kpi_duration: &'static str,
    pub kpi_dps: &'static str,
    pub kpi_cpm: &'static str,
    pub kpi_gaps: &'static str,
    pub coach_card: &'static str,
    pub diag: &'static str,
    pub critical: &'static str,
    pub next_action: &'static str,
    pub no_ai_advice: &'static str,
    pub spells_title: &'static str,
    pub col_spell: &'static str,
    pub col_real: &'static str,
    pub col_simc: &'static str,
    pub col_delta: &'static str,
    pub top_gaps_title: &'static str,
    pub no_gaps: &'static str,
    pub config_title: &'static str,
    pub save: &'static str,
    pub close: &'static str,
    pub unsimulated: &'static str,
    pub gaps_unit: &'static str,
    pub vs_prev: &'static str,
}

pub fn strings(lang: Lang) -> Strings {
    match lang {
        Lang::Fr => Strings {
            history: "Historique",
            no_pull: "Aucun pull.",
            waiting_pull: "En attente d'un pull dans history/pulls.jsonl...",
            reanalyze: "Réanalyser",
            analyzing: "Analyse...",
            reprocess_log: "Retraiter log",
            config_btn: "Config",
            show_log: "Afficher journal",
            hide_log: "Masquer journal",
            kpi_duration: "Durée",
            kpi_dps: "DPS",
            kpi_cpm: "CPM réel",
            kpi_gaps: "Vrais trous >1.6s",
            coach_card: "Avis Coach IA",
            diag: "Diagnostic",
            critical: "Point critique",
            next_action: "Action prochain pull",
            no_ai_advice: "Aucune analyse IA disponible. Clique sur \"Réanalyser\".",
            spells_title: "Sorts (CPM réel vs SimC)",
            col_spell: "Sort",
            col_real: "Réel CPM",
            col_simc: "SimC CPM",
            col_delta: "Écart",
            top_gaps_title: "Top 5 vrais trous (>1.6s)",
            no_gaps: "Aucun vrai trou hors fin de combat.",
            config_title: "Configuration des dossiers & référence (daemon/config.json)",
            save: "Enregistrer",
            close: "Fermer",
            unsimulated: "non simulés",
            gaps_unit: "trous",
            vs_prev: "vs préc.",
        },
        Lang::En => Strings {
            history: "History",
            no_pull: "No pull yet.",
            waiting_pull: "Waiting for a pull in history/pulls.jsonl...",
            reanalyze: "Reanalyze",
            analyzing: "Analyzing...",
            reprocess_log: "Reprocess log",
            config_btn: "Config",
            show_log: "Show log",
            hide_log: "Hide log",
            kpi_duration: "Duration",
            kpi_dps: "DPS",
            kpi_cpm: "Real CPM",
            kpi_gaps: "True gaps >1.6s",
            coach_card: "AI Coach Advice",
            diag: "Diagnosis",
            critical: "Critical point",
            next_action: "Next pull action",
            no_ai_advice: "No AI analysis yet. Click \"Reanalyze\".",
            spells_title: "Spells (Real CPM vs SimC)",
            col_spell: "Spell",
            col_real: "Real CPM",
            col_simc: "SimC CPM",
            col_delta: "Delta",
            top_gaps_title: "Top 5 true gaps (>1.6s)",
            no_gaps: "No true dead-time gap outside pull tail.",
            config_title: "Directories & reference config (daemon/config.json)",
            save: "Save",
            close: "Close",
            unsimulated: "unsimulated",
            gaps_unit: "gaps",
            vs_prev: "vs prev",
        },
    }
}
