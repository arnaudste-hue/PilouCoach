use crate::i18n::{strings, Lang};
use crate::loader::{load_snapshot, AllStamps, CoachPaths, ConfigForm};
use crate::models::{build_spell_rows, CoachSnapshot, GapEvent, PullRecord, SpellEntry};
use eframe::egui::{self, Color32, RichText, Rounding, Stroke, Vec2};
use std::collections::VecDeque;
use std::io::{BufRead, BufReader};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const POLL_INTERVAL: Duration = Duration::from_secs(2);
const MAX_LOG_LINES: usize = 120;
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;
const COLOR_BG: Color32 = Color32::from_rgb(15, 18, 25);
const COLOR_CARD: Color32 = Color32::from_rgb(24, 29, 40);
const COLOR_ROW_ALT: Color32 = Color32::from_rgb(30, 36, 49);
const COLOR_BORDER: Color32 = Color32::from_rgb(56, 66, 86);
const COLOR_TEXT: Color32 = Color32::from_rgb(232, 238, 248);
const COLOR_MUTED: Color32 = Color32::from_rgb(168, 181, 200);
const COLOR_ACCENT: Color32 = Color32::from_rgb(96, 165, 250);
const COLOR_GREEN: Color32 = Color32::from_rgb(74, 222, 128);
const COLOR_RED: Color32 = Color32::from_rgb(248, 113, 113);
const COLOR_AMBER: Color32 = Color32::from_rgb(251, 191, 36);
const COLOR_SELECT_BG: Color32 = Color32::from_rgb(30, 64, 115);

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SortColumn {
    Name,
    RealCpm,
    SimcCpm,
    Delta,
}

enum ReanalyzeMsg {
    Done(Result<String, String>),
}

enum LogMsg {
    Line(String),
    Exited(String),
}

pub struct PilouCoachApp {
    paths: CoachPaths,
    stamps: AllStamps,
    snapshot: CoachSnapshot,
    selected_pull_idx: Option<usize>,
    last_poll: Instant,
    sort_col: SortColumn,
    sort_desc: bool,
    reanalyze_rx: Option<Receiver<ReanalyzeMsg>>,
    reanalyze_status: Option<String>,
    daemon_child: Option<Child>,
    daemon_rx: Option<Receiver<LogMsg>>,
    daemon_pid: Option<u32>,
    logs: VecDeque<String>,
    show_logs: bool,
    activity_text: String,
    lang: Lang,
    config_form: ConfigForm,
    show_config: bool,
}

impl PilouCoachApp {
    pub fn new(cc: &eframe::CreationContext<'_>) -> Self {
        apply_dark_theme(&cc.egui_ctx);
        let mut paths = CoachPaths::default();
        let config_form = ConfigForm::load(&paths);
        config_form.apply_to_paths(&mut paths);
        let lang = Lang::from_code(&config_form.ui_lang);
        let stamps = AllStamps::capture(&paths);
        let snapshot = load_snapshot(&paths);
        let selected_pull_idx = if snapshot.pulls.is_empty() {
            None
        } else {
            Some(snapshot.pulls.len() - 1)
        };

        let mut app = Self {
            paths,
            stamps,
            snapshot,
            selected_pull_idx,
            last_poll: Instant::now(),
            sort_col: SortColumn::RealCpm,
            sort_desc: true,
            reanalyze_rx: None,
            reanalyze_status: None,
            daemon_child: None,
            daemon_rx: None,
            daemon_pid: None,
            logs: VecDeque::with_capacity(MAX_LOG_LINES),
            show_logs: true,
            activity_text: "Initialisation...".to_string(),
            lang,
            config_form,
            show_config: false,
        };
        app.push_log(format!(
            "[UI] Données chargées ({} pulls)",
            app.snapshot.pulls.len()
        ));
        app.start_daemon();
        app
    }

    fn push_log(&mut self, line: String) {
        let ts = short_now_hms();
        let formatted = format!("[{ts}] {line}");
        if self.logs.len() >= MAX_LOG_LINES {
            self.logs.pop_front();
        }
        self.logs.push_back(formatted);
    }

    fn start_daemon(&mut self) {
        if self.daemon_child.is_some() {
            return;
        }
        let mut cmd = Command::new("python");
        cmd.arg("-u")
            .arg(&self.paths.watch_coach_py)
            .arg("--coach")
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        match cmd.spawn() {
            Ok(mut child) => {
                let pid = child.id();
                let (tx, rx) = mpsc::channel();
                if let Some(stdout) = child.stdout.take() {
                    let tx_out = tx.clone();
                    thread::spawn(move || {
                        let reader = BufReader::new(stdout);
                        for line in reader.lines().map_while(Result::ok) {
                            let trimmed = line.trim();
                            if !trimmed.is_empty() {
                                let _ = tx_out.send(LogMsg::Line(format!("[Daemon] {trimmed}")));
                            }
                        }
                        let _ = tx_out.send(LogMsg::Exited("Flux stdout fermé".to_string()));
                    });
                }
                if let Some(stderr) = child.stderr.take() {
                    let tx_err = tx;
                    thread::spawn(move || {
                        let reader = BufReader::new(stderr);
                        for line in reader.lines().map_while(Result::ok) {
                            let trimmed = line.trim();
                            if !trimmed.is_empty() {
                                let _ = tx_err.send(LogMsg::Line(format!("[Err] {trimmed}")));
                            }
                        }
                    });
                }

                self.daemon_child = Some(child);
                self.daemon_rx = Some(rx);
                self.daemon_pid = Some(pid);
                self.activity_text = format!("Daemon actif (PID {pid}) — surveillance log & fichiers (2s)");
                self.push_log(format!("[UI] Daemon démarré (PID {pid}) : watch_coach.py --coach"));
            }
            Err(e) => {
                self.activity_text = format!("Erreur démarrage daemon : {e}");
                self.push_log(format!("[Err] Impossible de lancer watch_coach.py : {e}"));
            }
        }
    }

    fn stop_daemon(&mut self) {
        if let Some(mut child) = self.daemon_child.take() {
            let pid = self.daemon_pid.take();
            let _ = child.kill();
            let _ = child.wait();
            self.daemon_rx = None;
            self.activity_text = "Daemon arrêté (lecture seule des fichiers)".to_string();
            self.push_log(format!(
                "[UI] Daemon arrêté{}",
                pid.map(|p| format!(" (PID {p})")).unwrap_or_default()
            ));
        }
    }

    fn reload_if_changed(&mut self, force: bool) {
        let new_stamps = AllStamps::capture(&self.paths);
        if force || new_stamps != self.stamps {
            let prev_len = self.snapshot.pulls.len();
            let was_on_latest = self
                .selected_pull_idx
                .map(|i| prev_len > 0 && i == prev_len - 1)
                .unwrap_or(true);

            self.snapshot = load_snapshot(&self.paths);
            self.stamps = new_stamps;

            if self.snapshot.pulls.is_empty() {
                self.selected_pull_idx = None;
            } else if was_on_latest || self.selected_pull_idx.unwrap_or(0) >= self.snapshot.pulls.len() {
                self.selected_pull_idx = Some(self.snapshot.pulls.len() - 1);
            }

            let new_len = self.snapshot.pulls.len();
            if force || new_len != prev_len {
                self.push_log(format!("[UI] Données rechargées ({new_len} pulls)"));
            } else {
                self.push_log("[UI] Fichiers mis à jour — vue rafraîchie".to_string());
            }
        }
    }

    fn run_watch_coach_task(&mut self, args: Vec<&'static str>, label: &'static str) {
        if self.reanalyze_rx.is_some() {
            return;
        }
        let script = self.paths.watch_coach_py.clone();
        let (tx, rx) = mpsc::channel();
        self.reanalyze_rx = Some(rx);
        self.reanalyze_status = Some(format!("{label} en cours..."));
        self.activity_text = format!("{label} en cours...");
        self.push_log(format!(
            "[UI] Lancement : watch_coach.py {}",
            args.join(" ")
        ));

        thread::spawn(move || {
            let mut cmd = Command::new("python");
            cmd.arg("-u")
                .arg(&script)
                .args(&args)
                .env("PYTHONUTF8", "1")
                .env("PYTHONIOENCODING", "utf-8");
            #[cfg(windows)]
            cmd.creation_flags(CREATE_NO_WINDOW);
            let output = cmd.output();

            let msg = match output {
                Ok(out) if out.status.success() => Ok(format!("{label} OK")),
                Ok(out) => {
                    let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                    Err(if err.is_empty() {
                        format!("Code {}", out.status)
                    } else {
                        err.lines().last().unwrap_or("Erreur").to_string()
                    })
                }
                Err(e) => Err(format!("Lancement python impossible: {e}")),
            };
            let _ = tx.send(ReanalyzeMsg::Done(msg));
        });
    }

    fn trigger_reanalyze(&mut self) {
        self.run_watch_coach_task(vec!["--analyze-pulls", "--coach"], "Réanalyse");
    }

    fn trigger_reprocess_latest(&mut self) {
        self.run_watch_coach_task(vec!["--reprocess-latest", "--coach"], "Retraitement log");
    }

    fn poll_background(&mut self) {
        // Drain daemon output messages without blocking UI.
        let mut pending_lines = Vec::new();
        let mut daemon_exited = false;
        if let Some(rx) = &self.daemon_rx {
            while let Ok(msg) = rx.try_recv() {
                match msg {
                    LogMsg::Line(line) => pending_lines.push(line),
                    LogMsg::Exited(_) => daemon_exited = true,
                }
            }
        }
        for line in pending_lines {
            if line.contains("Poteau termine") || line.contains("[Coach]") {
                self.activity_text = line.clone();
            }
            self.push_log(line);
        }

        if let Some(child) = self.daemon_child.as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                let pid = self.daemon_pid.take();
                self.daemon_child = None;
                self.daemon_rx = None;
                self.activity_text = format!("Daemon terminé ({status})");
                self.push_log(format!(
                    "[Err] Daemon arrêté ({status}){}",
                    pid.map(|p| format!(" PID {p}")).unwrap_or_default()
                ));
            }
        } else if daemon_exited {
            self.daemon_rx = None;
        }

        if let Some(rx) = &self.reanalyze_rx {
            if let Ok(ReanalyzeMsg::Done(res)) = rx.try_recv() {
                self.reanalyze_rx = None;
                match res {
                    Ok(ok) => {
                        self.reanalyze_status = Some(ok.clone());
                        self.push_log(format!("[UI] {ok}"));
                    }
                    Err(err) => {
                        self.reanalyze_status = Some(format!("Err: {err}"));
                        self.push_log(format!("[Err] Réanalyse : {err}"));
                    }
                }
                if let Some(pid) = self.daemon_pid {
                    self.activity_text = format!("Daemon actif (PID {pid}) — surveillance log & fichiers (2s)");
                } else {
                    self.activity_text = "Daemon arrêté (lecture seule des fichiers)".to_string();
                }
                self.reload_if_changed(true);
            }
        }

        if self.last_poll.elapsed() >= POLL_INTERVAL {
            self.last_poll = Instant::now();
            self.reload_if_changed(false);
        }
    }

    fn active_pull(&self) -> Option<&PullRecord> {
        self.selected_pull_idx
            .and_then(|idx| self.snapshot.pulls.get(idx))
            .or(self.snapshot.last_pull.as_ref())
    }

    fn render_top_bar(&mut self, ui: &mut egui::Ui) {
        let s = strings(self.lang);
        ui.horizontal_wrapped(|ui| {
            ui.label(
                RichText::new("PilouCoach")
                    .strong()
                    .size(16.0)
                    .color(COLOR_ACCENT),
            );
            ui.separator();

            // SimC status
            let simc_cache_count = self
                .snapshot
                .simc_cache
                .as_ref()
                .map(|c| c.entries.len())
                .unwrap_or(0);
            let mode = &self.snapshot.data_lua.mode;
            let unsim = self.snapshot.data_lua.unsimulated_items;
            let mode_color = if mode == "simc" {
                COLOR_GREEN
            } else {
                COLOR_AMBER
            };
            ui.label(RichText::new(format!("SimC: {mode}")).color(mode_color));
            ui.label(
                RichText::new(format!(
                    "| cache: {simc_cache_count} | {}: {unsim}",
                    s.unsimulated
                ))
                .color(COLOR_MUTED),
            );
            ui.separator();

            // LLM tokens status
            if let Some(llm) = self
                .snapshot
                .gemini
                .as_ref()
                .and_then(|g| g.llm.as_ref())
            {
                if llm.status == "ok" {
                    let tok_label = if llm.cached {
                        format!(
                            "LLM: cache (0 tok, orig {}/{})",
                            llm.cached_prompt_tokens, llm.cached_completion_tokens
                        )
                    } else {
                        format!("LLM: {}/{} tok", llm.prompt_tokens, llm.completion_tokens)
                    };
                    ui.label(RichText::new(tok_label).color(Color32::from_rgb(167, 139, 250)));
                } else {
                    ui.label(RichText::new("LLM: err").color(COLOR_RED));
                }
            } else {
                ui.label(RichText::new("LLM: 0 tok").color(COLOR_MUTED));
            }

            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                if ui.button(s.config_btn).clicked() {
                    self.show_config = !self.show_config;
                }
                if ui
                    .button(RichText::new(self.lang.code().to_uppercase()).strong())
                    .clicked()
                {
                    self.lang = self.lang.toggle();
                    self.config_form.ui_lang = self.lang.code().to_string();
                    let _ = self.config_form.save(&self.paths.config_json);
                }

                let busy = self.reanalyze_rx.is_some();
                let btn_label = if busy {
                    s.analyzing
                } else {
                    s.reanalyze
                };
                if ui
                    .add_enabled(!busy, egui::Button::new(btn_label))
                    .clicked()
                {
                    self.trigger_reanalyze();
                }

                if ui
                    .add_enabled(!busy, egui::Button::new(s.reprocess_log))
                    .clicked()
                {
                    self.trigger_reprocess_latest();
                }

                let daemon_running = self.daemon_child.is_some();
                let d_label = if daemon_running {
                    "Daemon ON"
                } else {
                    "Daemon OFF"
                };
                let d_color = if daemon_running {
                    COLOR_GREEN
                } else {
                    COLOR_RED
                };
                if ui
                    .button(RichText::new(d_label).strong().color(d_color))
                    .clicked()
                {
                    if daemon_running {
                        self.stop_daemon();
                    } else {
                        self.start_daemon();
                    }
                }

                if busy {
                    ui.spinner();
                } else if let Some(status) = &self.reanalyze_status {
                    let color = if status.starts_with("Err:") {
                        COLOR_RED
                    } else {
                        COLOR_GREEN
                    };
                    ui.label(RichText::new(status).small().color(color));
                }
            });
        });
    }

    fn render_config_window(&mut self, ctx: &egui::Context) {
        if !self.show_config {
            return;
        }
        let s = strings(self.lang);
        let mut open = self.show_config;
        let mut should_save = false;
        let mut should_close = false;

        egui::Window::new(s.config_title)
            .open(&mut open)
            .resizable(true)
            .default_width(580.0)
            .show(ctx, |ui| {
                egui::ScrollArea::vertical().max_height(430.0).show(ui, |ui| {
                    egui::Grid::new("cfg_grid")
                        .num_columns(2)
                        .spacing([10.0, 6.0])
                        .show(ui, |ui| {
                            config_row(ui, "player", &mut self.config_form.player);
                            config_row(ui, "wow_dir", &mut self.config_form.wow_dir);
                            config_row(ui, "combat_log", &mut self.config_form.combat_log);
                            config_row(ui, "saved_vars", &mut self.config_form.saved_vars);
                            config_row(ui, "out_data (Data.lua)", &mut self.config_form.out_data);
                            config_row(ui, "last_pull", &mut self.config_form.last_pull);
                            config_row(ui, "pulls_history", &mut self.config_form.pulls_history);
                            config_row(ui, "gemini_file", &mut self.config_form.gemini_file);
                            config_row(ui, "simc_cache", &mut self.config_form.simc_cache);
                            config_row(ui, "simc_exe", &mut self.config_form.simc_exe);
                            config_row(ui, "profile (.simc)", &mut self.config_form.profile);
                            config_row(ui, "simc_json (_test_out)", &mut self.config_form.simc_json);
                            config_row(ui, "llm_model", &mut self.config_form.llm_model);
                        });
                });
                ui.separator();
                ui.horizontal(|ui| {
                    if ui.button(RichText::new(s.save).strong().color(COLOR_GREEN)).clicked() {
                        should_save = true;
                    }
                    if ui.button(s.close).clicked() {
                        should_close = true;
                    }
                });
            });

        self.show_config = open && !should_close;
        if should_save {
            self.config_form.ui_lang = self.lang.code().to_string();
            match self.config_form.save(&self.paths.config_json) {
                Ok(()) => {
                    self.config_form.apply_to_paths(&mut self.paths);
                    self.reload_if_changed(true);
                    self.push_log("[UI] Configuration enregistrée (config.json)".to_string());
                    if self.daemon_child.is_some() {
                        self.stop_daemon();
                        self.start_daemon();
                    }
                    self.show_config = false;
                }
                Err(e) => {
                    self.push_log(format!("[Err] Sauvegarde config.json : {e}"));
                }
            }
        }
    }

    fn render_history_panel(&mut self, ui: &mut egui::Ui) {
        let s = strings(self.lang);
        ui.label(
            RichText::new(s.history)
                .strong()
                .size(14.0)
                .color(COLOR_TEXT),
        );
        ui.add_space(6.0);
        if self.snapshot.pulls.is_empty() {
            ui.label(RichText::new(s.no_pull).color(COLOR_MUTED));
            return;
        }

        egui::ScrollArea::vertical().show(ui, |ui| {
            for idx in (0..self.snapshot.pulls.len()).rev() {
                let pull = &self.snapshot.pulls[idx];
                let selected = self.selected_pull_idx == Some(idx);
                let text_color = if selected { COLOR_TEXT } else { Color32::from_rgb(210, 220, 235) };
                let label = format!(
                    "#{:02}  {}  ({:.0}s)\n{} DPS  |  {} {}",
                    idx + 1,
                    pull.short_time(),
                    pull.duration_s,
                    format_int(pull.dps.round() as i64),
                    pull.gcd_gaps_gt_1_6s,
                    s.gaps_unit,
                );
                let resp = ui.add_sized(
                    [ui.available_width(), 42.0],
                    egui::SelectableLabel::new(
                        selected,
                        RichText::new(label).size(12.0).color(text_color),
                    ),
                );
                if resp.clicked() {
                    self.selected_pull_idx = Some(idx);
                }
                ui.add_space(2.0);
            }
        });
    }

    fn render_kpis(&self, ui: &mut egui::Ui, pull: &PullRecord, simc_cpm: Option<f64>) {
        let is_latest = self
            .selected_pull_idx
            .map(|i| i + 1 == self.snapshot.pulls.len())
            .unwrap_or(true);

        // Prefer compact payload filtered gap count on the latest pull when available.
        let (gaps_count, max_gap_s) = if is_latest {
            if let Some(cp) = self
                .snapshot
                .gemini
                .as_ref()
                .and_then(|g| g.compact_payload.as_ref())
            {
                (cp.gcd_gaps_gt_1_6s, cp.max_gap_s)
            } else {
                (pull.gcd_gaps_gt_1_6s, pull.max_gap_s)
            }
        } else {
            (pull.gcd_gaps_gt_1_6s, pull.max_gap_s)
        };

        let real_cpm = pull.casts_per_min();
        let cpm_sub = match simc_cpm {
            Some(sc) => format!("SimC {:.1} ({:+.1})", sc, real_cpm - sc),
            None => "SimC N/A".to_string(),
        };
        let s = strings(self.lang);
        let dps_sub = match pull.delta_vs_prev.as_ref().and_then(|d| d.dps_pct) {
            Some(pct) => format!("{:+.1}% {}", pct, s.vs_prev),
            None => pull.target.chars().take(22).collect(),
        };

        ui.columns(4, |cols| {
            kpi_card(
                &mut cols[0],
                s.kpi_duration,
                &format!("{:.1}s", pull.duration_s),
                &pull.short_time(),
                COLOR_ACCENT,
            );
            kpi_card(
                &mut cols[1],
                s.kpi_dps,
                &format_int(pull.dps.round() as i64),
                &dps_sub,
                COLOR_GREEN,
            );
            let cpm_color = match simc_cpm {
                Some(sc) if real_cpm + 2.0 < sc => COLOR_AMBER,
                Some(_) => COLOR_GREEN,
                None => Color32::WHITE,
            };
            kpi_card(
                &mut cols[2],
                s.kpi_cpm,
                &format!("{:.1}", real_cpm),
                &cpm_sub,
                cpm_color,
            );
            let gap_color = if gaps_count == 0 {
                COLOR_GREEN
            } else if gaps_count <= 2 {
                COLOR_AMBER
            } else {
                COLOR_RED
            };
            kpi_card(
                &mut cols[3],
                s.kpi_gaps,
                &format!("{gaps_count}"),
                &format!("max {:.2}s", max_gap_s),
                gap_color,
            );
        });
    }

    fn render_coach_card(&self, ui: &mut egui::Ui) {
        let s = strings(self.lang);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(s.coach_card)
                        .strong()
                        .size(13.5)
                        .color(COLOR_ACCENT),
                );
                if let Some(llm) = self
                    .snapshot
                    .gemini
                    .as_ref()
                    .and_then(|g| g.llm.as_ref())
                {
                    if !llm.model.is_empty() {
                        ui.label(
                            RichText::new(format!("({})", llm.model))
                                .small()
                                .color(COLOR_MUTED),
                        );
                    }
                }
            });
            ui.add_space(4.0);

            if let Some(llm) = self
                .snapshot
                .gemini
                .as_ref()
                .and_then(|g| g.llm.as_ref())
            {
                if llm.status == "ok" {
                    let (diag, critique, action) = llm.structured_advice();
                    advice_row(ui, s.diag, &diag, COLOR_ACCENT);
                    advice_row(ui, s.critical, &critique, COLOR_AMBER);
                    advice_row(ui, s.next_action, &action, COLOR_GREEN);
                } else {
                    ui.label(
                        RichText::new(format!("Erreur LLM : {}", llm.error)).color(COLOR_RED),
                    );
                }
            } else {
                ui.label(
                    RichText::new(s.no_ai_advice)
                        .color(COLOR_MUTED),
                );
            }
        });
    }

    fn render_spells_table(
        &mut self,
        ui: &mut egui::Ui,
        real_spells: &[SpellEntry],
        simc_actions: &[SpellEntry],
    ) {
        let mut rows = build_spell_rows(real_spells, simc_actions);
        rows.sort_by(|a, b| {
            let ord = match self.sort_col {
                SortColumn::Name => a.name.to_lowercase().cmp(&b.name.to_lowercase()),
                SortColumn::RealCpm => a
                    .real_cpm
                    .partial_cmp(&b.real_cpm)
                    .unwrap_or(std::cmp::Ordering::Equal),
                SortColumn::SimcCpm => a
                    .simc_cpm
                    .unwrap_or(-1.0)
                    .partial_cmp(&b.simc_cpm.unwrap_or(-1.0))
                    .unwrap_or(std::cmp::Ordering::Equal),
                SortColumn::Delta => a
                    .delta_cpm
                    .unwrap_or(f64::NEG_INFINITY)
                    .partial_cmp(&b.delta_cpm.unwrap_or(f64::NEG_INFINITY))
                    .unwrap_or(std::cmp::Ordering::Equal),
            };
            if self.sort_desc {
                ord.reverse()
            } else {
                ord
            }
        });

        let s = strings(self.lang);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new(s.spells_title).strong().size(13.0));
            ui.add_space(4.0);

            egui::Grid::new("spells_grid")
                .striped(true)
                .num_columns(4)
                .spacing([12.0, 4.0])
                .min_col_width(58.0)
                .show(ui, |ui| {
                    self.sort_header(ui, s.col_spell, SortColumn::Name);
                    self.sort_header(ui, s.col_real, SortColumn::RealCpm);
                    self.sort_header(ui, s.col_simc, SortColumn::SimcCpm);
                    self.sort_header(ui, s.col_delta, SortColumn::Delta);
                    ui.end_row();

                    for row in rows.iter().take(12) {
                        ui.label(RichText::new(&row.name).size(12.5).color(COLOR_TEXT));
                        ui.label(
                            RichText::new(format!("{:.2}", row.real_cpm))
                                .size(12.5)
                                .monospace()
                                .color(COLOR_TEXT),
                        );
                        match row.simc_cpm {
                            Some(s) => ui.label(
                                RichText::new(format!("{s:.2}"))
                                    .size(12.5)
                                    .monospace()
                                    .color(COLOR_MUTED),
                            ),
                            None => ui.label(RichText::new("—").size(12.5).color(COLOR_MUTED)),
                        };
                        match row.delta_cpm {
                            Some(d) => {
                                let color = if d > 0.5 {
                                    COLOR_GREEN
                                } else if d < -0.5 {
                                    COLOR_RED
                                } else {
                                    COLOR_MUTED
                                };
                                ui.label(
                                    RichText::new(format!("{d:+.2}"))
                                        .size(12.5)
                                        .strong()
                                        .monospace()
                                        .color(color),
                                );
                            }
                            None => {
                                ui.label(RichText::new("—").size(12.5).color(COLOR_MUTED));
                            }
                        }
                        ui.end_row();
                    }
                });
        });
    }

    fn sort_header(&mut self, ui: &mut egui::Ui, label: &str, col: SortColumn) {
        let arrow = if self.sort_col == col {
            if self.sort_desc { " [v]" } else { " [^]" }
        } else {
            ""
        };
        let color = if self.sort_col == col {
            COLOR_TEXT
        } else {
            COLOR_MUTED
        };
        if ui
            .selectable_label(
                self.sort_col == col,
                RichText::new(format!("{label}{arrow}"))
                    .strong()
                    .size(12.5)
                    .color(color),
            )
            .clicked()
        {
            if self.sort_col == col {
                self.sort_desc = !self.sort_desc;
            } else {
                self.sort_col = col;
                self.sort_desc = col != SortColumn::Name;
            }
        }
    }

    fn render_top_gaps(&self, ui: &mut egui::Ui, gaps: &[GapEvent]) {
        let s = strings(self.lang);
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.label(RichText::new(s.top_gaps_title).strong().size(13.0));
            ui.add_space(4.0);
            if gaps.is_empty() {
                ui.label(
                    RichText::new(s.no_gaps)
                        .small()
                        .color(COLOR_GREEN),
                );
                return;
            }

            for gap in gaps.iter().take(5) {
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new(format!("t={:.1}s", gap.at_s))
                            .small()
                            .monospace()
                            .color(COLOR_MUTED),
                    );
                    ui.label(
                        RichText::new(format!("{:.2}s", gap.gap_s))
                            .small()
                            .strong()
                            .monospace()
                            .color(if gap.gap_s >= 2.5 { COLOR_RED } else { COLOR_AMBER }),
                    );
                    let from = if gap.from.is_empty() { "?" } else { &gap.from };
                    let to = if gap.to.is_empty() { "?" } else { &gap.to };
                    ui.label(RichText::new(format!("{from} → {to}")).small());
                });
            }
        });
    }
}

impl eframe::App for PilouCoachApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.poll_background();
        ctx.request_repaint_after(Duration::from_millis(500));

        egui::TopBottomPanel::top("top_bar")
            .frame(
                egui::Frame::none()
                    .fill(COLOR_CARD)
                    .inner_margin(egui::Margin::symmetric(10.0, 6.0))
                    .stroke(Stroke::new(1.0_f32, COLOR_BORDER)),
            )
            .show(ctx, |ui| {
                self.render_top_bar(ui);
            });

        egui::SidePanel::left("history_panel")
            .resizable(true)
            .default_width(210.0)
            .min_width(170.0)
            .frame(
                egui::Frame::none()
                    .fill(COLOR_CARD)
                    .inner_margin(egui::Margin::same(8.0))
                    .stroke(Stroke::new(1.0_f32, COLOR_BORDER)),
            )
            .show(ctx, |ui| {
                self.render_history_panel(ui);
            });

        self.render_config_window(ctx);

        let s = strings(self.lang);
        egui::TopBottomPanel::bottom("activity_panel")
            .resizable(true)
            .default_height(if self.show_logs { 135.0 } else { 28.0 })
            .min_height(28.0)
            .frame(
                egui::Frame::none()
                    .fill(COLOR_CARD)
                    .inner_margin(egui::Margin::symmetric(10.0, 5.0))
                    .stroke(Stroke::new(1.0_f32, COLOR_BORDER)),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    let dot_color = if self.daemon_child.is_some() {
                        COLOR_GREEN
                    } else {
                        COLOR_RED
                    };
                    ui.label(RichText::new("●").color(dot_color).size(12.0));
                    ui.label(
                        RichText::new(&self.activity_text)
                            .small()
                            .color(COLOR_TEXT),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let toggle = if self.show_logs {
                            s.hide_log
                        } else {
                            s.show_log
                        };
                        if ui.small_button(toggle).clicked() {
                            self.show_logs = !self.show_logs;
                        }
                    });
                });

                if self.show_logs {
                    ui.separator();
                    egui::ScrollArea::vertical()
                        .stick_to_bottom(true)
                        .show(ui, |ui| {
                            for line in &self.logs {
                                let color = if line.contains("[Err]") {
                                    COLOR_RED
                                } else if line.contains("[Daemon]") {
                                    Color32::from_rgb(196, 212, 232)
                                } else {
                                    COLOR_MUTED
                                };
                                ui.label(
                                    RichText::new(line)
                                        .size(11.5)
                                        .monospace()
                                        .color(color),
                                );
                            }
                        });
                }
            });

        egui::CentralPanel::default()
            .frame(
                egui::Frame::none()
                    .fill(COLOR_BG)
                    .inner_margin(egui::Margin::same(10.0)),
            )
            .show(ctx, |ui| {
                let Some(pull) = self.active_pull().cloned() else {
                    ui.label(RichText::new(s.waiting_pull).color(COLOR_MUTED));
                    return;
                };

                let simc_ref = self
                    .snapshot
                    .gemini
                    .as_ref()
                    .and_then(|g| g.compact_payload.as_ref())
                    .and_then(|c| c.reference.as_ref());
                let simc_cpm = simc_ref.map(|r| r.casts_per_min);
                let simc_actions: Vec<SpellEntry> = simc_ref
                    .map(|r| r.top_actions.clone())
                    .unwrap_or_default();

                let is_latest = self
                    .selected_pull_idx
                    .map(|i| i + 1 == self.snapshot.pulls.len())
                    .unwrap_or(true);
                let gaps: Vec<GapEvent> = if is_latest {
                    self.snapshot
                        .gemini
                        .as_ref()
                        .and_then(|g| g.compact_payload.as_ref())
                        .and_then(|c| c.gap_distribution.as_ref())
                        .map(|d| d.largest.clone())
                        .or_else(|| pull.gap_distribution.as_ref().map(|d| d.largest.clone()))
                        .unwrap_or_default()
                } else {
                    pull.gap_distribution
                        .as_ref()
                        .map(|d| d.largest.clone())
                        .unwrap_or_default()
                };

                egui::ScrollArea::vertical().show(ui, |ui| {
                    self.render_kpis(ui, &pull, simc_cpm);
                    ui.add_space(8.0);
                    self.render_coach_card(ui);
                    ui.add_space(8.0);
                    self.render_spells_table(ui, &pull.spell_summary, &simc_actions);
                    ui.add_space(8.0);
                    self.render_top_gaps(ui, &gaps);
                });
            });
    }
}

fn short_now_hms() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    // Display UTC+1 / local-like compact HH:MM:SS without extra chrono dep.
    let h = ((secs / 3600) + 1) % 24;
    let m = (secs / 60) % 60;
    let s = secs % 60;
    format!("{h:02}:{m:02}:{s:02}")
}

impl Drop for PilouCoachApp {
    fn drop(&mut self) {
        self.stop_daemon();
    }
}

fn config_row(ui: &mut egui::Ui, label: &str, value: &mut String) {
    ui.label(RichText::new(label).small().color(COLOR_MUTED));
    ui.add(egui::TextEdit::singleline(value).desired_width(390.0));
    ui.end_row();
}

fn card_frame() -> egui::Frame {
    egui::Frame::none()
        .fill(COLOR_CARD)
        .rounding(Rounding::same(6.0))
        .stroke(Stroke::new(1.0_f32, COLOR_BORDER))
        .inner_margin(egui::Margin::same(10.0))
}

fn kpi_card(ui: &mut egui::Ui, title: &str, value: &str, subtitle: &str, color: Color32) {
    card_frame().show(ui, |ui| {
        ui.set_width(ui.available_width());
        ui.label(RichText::new(title).small().color(COLOR_MUTED));
        ui.label(RichText::new(value).size(20.0).strong().color(color));
        ui.label(RichText::new(subtitle).small().color(COLOR_MUTED));
    });
}

fn advice_row(ui: &mut egui::Ui, label: &str, text: &str, color: Color32) {
    ui.horizontal_wrapped(|ui| {
        ui.label(RichText::new(format!("{label} :")).small().strong().color(color));
        ui.label(
            RichText::new(if text.is_empty() { "—" } else { text })
                .small()
                .color(Color32::from_rgb(226, 232, 240)),
        );
    });
    ui.add_space(2.0);
}

fn format_int(n: i64) -> String {
    let s = n.abs().to_string();
    let mut out = String::new();
    for (i, ch) in s.chars().rev().enumerate() {
        if i > 0 && i % 3 == 0 {
            out.push(' ');
        }
        out.push(ch);
    }
    if n < 0 {
        out.push('-');
    }
    out.chars().rev().collect()
}

fn apply_dark_theme(ctx: &egui::Context) {
    ctx.set_theme(egui::Theme::Dark);
    let mut visuals = egui::Visuals::dark();
    visuals.override_text_color = Some(COLOR_TEXT);
    visuals.panel_fill = COLOR_BG;
    visuals.window_fill = COLOR_CARD;
    visuals.extreme_bg_color = Color32::from_rgb(12, 15, 22);
    visuals.faint_bg_color = COLOR_ROW_ALT;

    visuals.widgets.noninteractive.bg_fill = COLOR_CARD;
    visuals.widgets.noninteractive.fg_stroke = Stroke::new(1.0_f32, COLOR_TEXT);
    visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0_f32, COLOR_BORDER);

    visuals.widgets.inactive.bg_fill = Color32::from_rgb(38, 46, 62);
    visuals.widgets.inactive.weak_bg_fill = Color32::from_rgb(32, 39, 53);
    visuals.widgets.inactive.fg_stroke = Stroke::new(1.0_f32, COLOR_TEXT);
    visuals.widgets.inactive.bg_stroke = Stroke::new(1.0_f32, COLOR_BORDER);

    visuals.widgets.hovered.bg_fill = Color32::from_rgb(52, 63, 84);
    visuals.widgets.hovered.weak_bg_fill = Color32::from_rgb(44, 54, 73);
    visuals.widgets.hovered.fg_stroke = Stroke::new(1.0_f32, Color32::WHITE);
    visuals.widgets.hovered.bg_stroke = Stroke::new(1.0_f32, COLOR_ACCENT);

    visuals.widgets.active.bg_fill = COLOR_SELECT_BG;
    visuals.widgets.active.fg_stroke = Stroke::new(1.0_f32, Color32::WHITE);

    visuals.selection.bg_fill = COLOR_SELECT_BG;
    visuals.selection.stroke = Stroke::new(1.0_f32, COLOR_ACCENT);
    ctx.set_visuals(visuals);

    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = Vec2::new(8.0, 6.0);
    ctx.set_style(style);
}
