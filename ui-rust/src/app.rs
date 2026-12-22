use crate::loader::{load_snapshot, AllStamps, CheckItem, CoachPaths, ConfigForm, HealthChecks};
use crate::models::CoachSnapshot;
use eframe::egui::{self, Color32, RichText, Rounding, Stroke, Vec2};
use std::collections::VecDeque;
use std::env;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{SocketAddr, TcpStream};
#[cfg(windows)]
use std::os::windows::process::CommandExt;
use std::process::{Child, Command, Stdio};
use std::sync::mpsc::{self, Receiver};
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const POLL_INTERVAL: Duration = Duration::from_secs(2);
const MAX_LOG_LINES: usize = 120;
const LOCAL_WEB_URL: &str = "http://127.0.0.1:3000";
const LOCAL_WEB_ADDR: &str = "127.0.0.1:3000";
const WEB_HEALTH_TIMEOUT: Duration = Duration::from_secs(5);
const WEB_HEALTH_POLL: Duration = Duration::from_millis(200);
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

const COLOR_BG: Color32 = Color32::from_rgb(15, 18, 25);
const COLOR_CARD: Color32 = Color32::from_rgb(24, 29, 40);
const COLOR_ROW_ALT: Color32 = Color32::from_rgb(30, 36, 49);
const COLOR_BORDER: Color32 = Color32::from_rgb(56, 66, 86);
const COLOR_TEXT: Color32 = Color32::from_rgb(232, 238, 248);
const COLOR_MUTED: Color32 = Color32::from_rgb(156, 170, 190);
const COLOR_ACCENT: Color32 = Color32::from_rgb(96, 165, 250);
const COLOR_GREEN: Color32 = Color32::from_rgb(74, 222, 128);
const COLOR_RED: Color32 = Color32::from_rgb(248, 113, 113);
const COLOR_AMBER: Color32 = Color32::from_rgb(251, 191, 36);
const COLOR_GRAY: Color32 = Color32::from_rgb(148, 163, 184);
const COLOR_SELECT_BG: Color32 = Color32::from_rgb(30, 64, 115);

enum TaskMsg {
    Done(Result<String, String>),
}

enum LogMsg {
    Line(String),
    Exited,
}

pub struct PilouCoachApp {
    paths: CoachPaths,
    config_form: ConfigForm,
    checks: HealthChecks,
    stamps: AllStamps,
    snapshot: CoachSnapshot,
    last_poll: Instant,
    task_rx: Option<Receiver<TaskMsg>>,
    task_status: Option<(String, bool)>,
    daemon_child: Option<Child>,
    daemon_rx: Option<Receiver<LogMsg>>,
    daemon_pid: Option<u32>,
    web_child: Option<Child>,
    web_rx: Option<Receiver<LogMsg>>,
    web_pid: Option<u32>,
    web_task_rx: Option<Receiver<Result<String, String>>>,
    logs: VecDeque<String>,
    show_logs: bool,
    web_alive: bool,
}

impl PilouCoachApp {
    pub fn new(cc: &eframe::CreationContext<'_>) -> Self {
        apply_dark_theme(&cc.egui_ctx);
        let paths = CoachPaths::auto_detect();
        let config_form = ConfigForm::load(&paths);
        let checks = HealthChecks::run(&paths, &config_form);
        let stamps = AllStamps::capture(&paths);
        let snapshot = load_snapshot(&paths);
        let web_alive = probe_web_health(LOCAL_WEB_ADDR);

        let mut app = Self {
            paths,
            config_form,
            checks,
            stamps,
            snapshot,
            last_poll: Instant::now(),
            task_rx: None,
            task_status: None,
            daemon_child: None,
            daemon_rx: None,
            daemon_pid: None,
            web_child: None,
            web_rx: None,
            web_pid: None,
            web_task_rx: None,
            logs: VecDeque::with_capacity(MAX_LOG_LINES),
            show_logs: false,
            web_alive,
        };
        app.push_log(format!("[UI] Racine projet : {}", app.paths.root.display()));
        for w in &app.snapshot.warnings.clone() {
            app.push_log(format!("[Err] {w}"));
        }
        app.start_daemon();
        app
    }

    fn push_log(&mut self, line: String) {
        let ts = short_now_hms();
        if self.logs.len() >= MAX_LOG_LINES {
            self.logs.pop_front();
        }
        self.logs.push_back(format!("[{ts}] {line}"));
    }

    fn start_daemon(&mut self) {
        if self.daemon_child.is_some() {
            return;
        }
        let mut cmd = Command::new("python");
        cmd.arg("-u")
            .arg(&self.paths.watch_coach_py)
            .arg("--coach")
            .current_dir(&self.paths.root)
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
                        let _ = tx_out.send(LogMsg::Exited);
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
                self.push_log(format!("[UI] Daemon démarré (PID {pid}) : watch_coach.py --coach"));
            }
            Err(e) => {
                self.task_status = Some((format!("Erreur lancement daemon : {e}"), false));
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
            self.push_log(format!(
                "[UI] Daemon arrêté{}",
                pid.map(|p| format!(" (PID {p})")).unwrap_or_default()
            ));
        }
    }

    fn stop_web_server(&mut self) {
        if let Some(mut child) = self.web_child.take() {
            let pid = self.web_pid.take();
            let _ = child.kill();
            let _ = child.wait();
            self.web_rx = None;
            self.web_task_rx = None;
            self.push_log(format!(
                "[Web] Serveur arrêté{}",
                pid.map(|p| format!(" (PID {p})")).unwrap_or_default()
            ));
        }
    }

    fn spawn_web_server(&mut self) -> Result<(), String> {
        if self.web_child.is_some() {
            return Ok(());
        }
        let web_dir = self.paths.resolved_web_dir(&self.config_form);
        let server_ts = web_dir.join("server.ts");
        if !server_ts.is_file() {
            return Err(format!("server.ts introuvable dans {}", web_dir.display()));
        }
        if !web_dir.join("node_modules").is_dir() {
            return Err(format!(
                "node_modules absent dans {} — lancez \"npm install\"",
                web_dir.display()
            ));
        }

        let mut cmd = Command::new("node");
        cmd.arg("server.ts")
            .current_dir(&web_dir)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        if let Ok(key) = env::var("GEMINI_API_KEY") {
            if !key.trim().is_empty() {
                cmd.env("GEMINI_API_KEY", key.trim());
            }
        } else if !self.config_form.llm_api_key.trim().is_empty() {
            cmd.env("GEMINI_API_KEY", self.config_form.llm_api_key.trim());
        }

        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Impossible de lancer node server.ts : {e}"))?;
        let pid = child.id();
        let (tx, rx) = mpsc::channel();
        if let Some(stdout) = child.stdout.take() {
            let tx_out = tx.clone();
            thread::spawn(move || {
                let reader = BufReader::new(stdout);
                for line in reader.lines().map_while(Result::ok) {
                    let trimmed = line.trim();
                    if !trimmed.is_empty() {
                        let _ = tx_out.send(LogMsg::Line(format!("[Web] {trimmed}")));
                    }
                }
                let _ = tx_out.send(LogMsg::Exited);
            });
        }
        if let Some(stderr) = child.stderr.take() {
            let tx_err = tx;
            thread::spawn(move || {
                let reader = BufReader::new(stderr);
                for line in reader.lines().map_while(Result::ok) {
                    let trimmed = line.trim();
                    if !trimmed.is_empty() {
                        let _ = tx_err.send(LogMsg::Line(format!("[Web] {trimmed}")));
                    }
                }
            });
        }

        self.web_child = Some(child);
        self.web_rx = Some(rx);
        self.web_pid = Some(pid);
        self.push_log(format!(
            "[Web] Serveur démarré (PID {pid}) dans {}",
            web_dir.display()
        ));
        Ok(())
    }

    fn reload_if_changed(&mut self, force: bool) {
        let new_stamps = AllStamps::capture(&self.paths);
        if force || new_stamps != self.stamps {
            self.snapshot = load_snapshot(&self.paths);
            self.stamps = new_stamps;
            self.push_log("[UI] Statut rafraîchi".to_string());
        }
    }

    fn trigger_update_dashweb(&mut self) {
        if self.task_rx.is_some() || self.web_task_rx.is_some() {
            return;
        }
        let web_dir = self.paths.resolved_web_dir(&self.config_form);
        if !web_dir.join(".git").exists() {
            let msg = format!("Dépôt git introuvable dans {}", web_dir.display());
            self.task_status = Some((msg.clone(), false));
            self.push_log(format!("[Err] {msg}"));
            return;
        }
        if self.web_child.is_some() {
            self.push_log("[Web] Arrêt temporaire avant mise à jour...".to_string());
            self.stop_web_server();
        }
        let (tx, rx) = mpsc::channel();
        self.task_rx = Some(rx);
        self.task_status = Some(("Mise à jour DashWeb...".to_string(), true));
        self.push_log(format!(
            "[UI] Lancement : git pull --ff-only dans {}",
            web_dir.display()
        ));

        thread::spawn(move || {
            let run_git = |args: &[&str]| {
                let mut cmd = Command::new("git");
                cmd.args(args).current_dir(&web_dir);
                #[cfg(windows)]
                cmd.creation_flags(CREATE_NO_WINDOW);
                cmd.output()
            };

            let before_sha = run_git(&["rev-parse", "HEAD"])
                .ok()
                .filter(|o| o.status.success())
                .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
                .unwrap_or_default();

            let pull_out = match run_git(&["pull", "--ff-only"]) {
                Ok(out) => out,
                Err(e) => {
                    let _ = tx.send(TaskMsg::Done(Err(format!(
                        "Lancement git impossible : {e}"
                    ))));
                    return;
                }
            };

            if !pull_out.status.success() {
                let err = String::from_utf8_lossy(&pull_out.stderr).trim().to_string();
                let out_s = String::from_utf8_lossy(&pull_out.stdout).trim().to_string();
                let detail = if !err.is_empty() {
                    err.lines().last().unwrap_or("Erreur git").to_string()
                } else if !out_s.is_empty() {
                    out_s.lines().last().unwrap_or("Erreur git").to_string()
                } else {
                    format!("Code {}", pull_out.status)
                };
                let _ = tx.send(TaskMsg::Done(Err(format!("MàJ DashWeb : {detail}"))));
                return;
            }

            let stdout_str = String::from_utf8_lossy(&pull_out.stdout).to_string();
            let after_sha = run_git(&["rev-parse", "HEAD"])
                .ok()
                .filter(|o| o.status.success())
                .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
                .unwrap_or_default();

            if !before_sha.is_empty() && before_sha == after_sha {
                let short = after_sha.get(..7).unwrap_or(&after_sha);
                let _ = tx.send(TaskMsg::Done(Ok(format!(
                    "DashWeb déjà à jour ({short})"
                ))));
                return;
            }

            let pkg_changed = if !before_sha.is_empty() && !after_sha.is_empty() {
                let range = format!("{before_sha}..{after_sha}");
                run_git(&["diff", "--name-only", &range])
                    .ok()
                    .filter(|o| o.status.success())
                    .map(|o| {
                        String::from_utf8_lossy(&o.stdout)
                            .lines()
                            .any(|l| l.trim() == "package.json" || l.trim() == "package-lock.json")
                    })
                    .unwrap_or(false)
            } else {
                stdout_str.contains("package.json")
            };

            let short = after_sha.get(..7).unwrap_or(&after_sha);
            if pkg_changed {
                #[cfg(windows)]
                let mut npm_cmd = {
                    let mut c = Command::new("cmd");
                    c.args(["/C", "npm", "install", "--no-audit", "--no-fund"])
                        .current_dir(&web_dir)
                        .creation_flags(CREATE_NO_WINDOW);
                    c
                };
                #[cfg(not(windows))]
                let mut npm_cmd = {
                    let mut c = Command::new("npm");
                    c.args(["install", "--no-audit", "--no-fund"])
                        .current_dir(&web_dir);
                    c
                };

                match npm_cmd.output() {
                    Ok(out) if out.status.success() => {
                        let _ = tx.send(TaskMsg::Done(Ok(format!(
                            "DashWeb mis à jour ({short}) + npm install"
                        ))));
                    }
                    Ok(out) => {
                        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                        let tail = err.lines().last().unwrap_or("erreur npm install");
                        let _ = tx.send(TaskMsg::Done(Err(format!(
                            "DashWeb pull ({short}) OK mais npm install : {tail}"
                        ))));
                    }
                    Err(e) => {
                        let _ = tx.send(TaskMsg::Done(Err(format!(
                            "DashWeb pull ({short}) OK mais npm introuvable : {e}"
                        ))));
                    }
                }
            } else {
                let _ = tx.send(TaskMsg::Done(Ok(format!(
                    "DashWeb mis à jour ({short})"
                ))));
            }
        });
    }

    fn trigger_simc_build(&mut self) {
        if self.task_rx.is_some() {
            return;
        }
        let script = self.paths.watch_coach_py.clone();
        let root = self.paths.root.clone();
        let (tx, rx) = mpsc::channel();
        self.task_rx = Some(rx);
        self.task_status = Some(("SimC build (ST/AoE) en cours...".to_string(), true));
        self.push_log("[UI] Lancement : watch_coach.py --simc-build --scenario both".to_string());

        thread::spawn(move || {
            let mut cmd = Command::new("python");
            cmd.arg("-u")
                .arg(&script)
                .args(["--simc-build", "--scenario", "both"])
                .current_dir(&root)
                .env("PYTHONUTF8", "1")
                .env("PYTHONIOENCODING", "utf-8");
            #[cfg(windows)]
            cmd.creation_flags(CREATE_NO_WINDOW);
            let output = cmd.output();

            let msg = match output {
                Ok(out) if out.status.success() => Ok("SimC build terminé".to_string()),
                Ok(out) => {
                    let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                    Err(if err.is_empty() {
                        format!("Code {}", out.status)
                    } else {
                        err.lines().last().unwrap_or("Erreur").to_string()
                    })
                }
                Err(e) => Err(format!("Lancement python impossible : {e}")),
            };
            let _ = tx.send(TaskMsg::Done(msg));
        });
    }

    fn trigger_reanalyze_latest(&mut self) {
        if self.task_rx.is_some() {
            return;
        }
        let script = self.paths.watch_coach_py.clone();
        let root = self.paths.root.clone();
        let (tx, rx) = mpsc::channel();
        self.task_rx = Some(rx);
        self.task_status = Some(("Réanalyse en cours...".to_string(), true));
        self.push_log("[UI] Lancement : watch_coach.py --analyze-pulls --coach".to_string());

        thread::spawn(move || {
            let mut cmd = Command::new("python");
            cmd.arg("-u")
                .arg(&script)
                .args(["--analyze-pulls", "--coach"])
                .current_dir(&root)
                .env("PYTHONUTF8", "1")
                .env("PYTHONIOENCODING", "utf-8");
            #[cfg(windows)]
            cmd.creation_flags(CREATE_NO_WINDOW);
            let output = cmd.output();

            let msg = match output {
                Ok(out) if out.status.success() => Ok("Réanalyse terminée".to_string()),
                Ok(out) => {
                    let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
                    Err(if err.is_empty() {
                        format!("Code {}", out.status)
                    } else {
                        err.lines().last().unwrap_or("Erreur").to_string()
                    })
                }
                Err(e) => Err(format!("Lancement python impossible : {e}")),
            };
            let _ = tx.send(TaskMsg::Done(msg));
        });
    }

    fn open_url_in_browser(&mut self, url: &str) {
        #[cfg(windows)]
        let res = {
            let mut cmd = Command::new("cmd");
            cmd.args(["/C", "start", "", url])
                .creation_flags(CREATE_NO_WINDOW);
            cmd.spawn()
        };
        #[cfg(not(windows))]
        let res = Command::new("xdg-open").arg(url).spawn();

        match res {
            Ok(_) => self.push_log(format!("[UI] Ouverture DashWeb : {url}")),
            Err(e) => {
                self.task_status = Some((format!("Erreur navigateur : {e}"), false));
                self.push_log(format!("[Err] Ouverture DashWeb : {e}"));
            }
        }
    }

    fn open_dashweb(&mut self) {
        if self.web_task_rx.is_some() {
            return;
        }
        let raw_url = self.config_form.web_url.trim().to_string();
        if !is_local_web_url(&raw_url) {
            if !raw_url.starts_with("http://") && !raw_url.starts_with("https://") {
                self.task_status =
                    Some(("URL invalide (http:// ou https:// requis)".to_string(), false));
                self.push_log(format!("[Err] URL DashWeb refusée : {raw_url}"));
                return;
            }
            self.open_url_in_browser(&raw_url);
            return;
        }

        if probe_web_health(LOCAL_WEB_ADDR) {
            self.push_log(format!("[Web] Déjà actif sur {LOCAL_WEB_URL}"));
            self.open_url_in_browser(LOCAL_WEB_URL);
            return;
        }

        if let Err(err) = self.spawn_web_server() {
            self.task_status = Some((err.clone(), false));
            self.push_log(format!("[Web] {err}"));
            return;
        }

        let (tx, rx) = mpsc::channel();
        self.web_task_rx = Some(rx);
        self.task_status = Some(("Démarrage DashWeb...".to_string(), true));
        thread::spawn(move || {
            let deadline = Instant::now() + WEB_HEALTH_TIMEOUT;
            loop {
                if probe_web_health(LOCAL_WEB_ADDR) {
                    let _ = tx.send(Ok(LOCAL_WEB_URL.to_string()));
                    return;
                }
                if Instant::now() >= deadline {
                    let _ = tx.send(Err(
                        "DashWeb n'a pas répondu sur le port 3000 (timeout 5s)".to_string(),
                    ));
                    return;
                }
                thread::sleep(WEB_HEALTH_POLL);
            }
        });
    }

    fn open_ai_prompts(&mut self) {
        let dir = self.paths.ai_prompts_dir.clone();
        if let Err(e) = fs::create_dir_all(&dir) {
            self.push_log(format!("[Err] Création dossier ai_prompts : {e}"));
        }
        #[cfg(windows)]
        let res = Command::new("explorer").arg(&dir).spawn();
        #[cfg(not(windows))]
        let res = Command::new("xdg-open").arg(&dir).spawn();

        match res {
            Ok(_) => self.push_log(format!("[UI] Ouverture dossier : {}", dir.display())),
            Err(e) => {
                self.task_status = Some((format!("Erreur explorateur : {e}"), false));
                self.push_log(format!("[Err] Ouverture ai_prompts : {e}"));
            }
        }
    }

    fn save_config(&mut self, restart_if_running: bool) {
        match self.config_form.save(&self.paths.config_json) {
            Ok(()) => {
                self.checks = HealthChecks::run(&self.paths, &self.config_form);
                self.reload_if_changed(true);
                self.task_status = Some(("Configuration enregistrée".to_string(), true));
                self.push_log("[UI] daemon/config.json enregistré".to_string());
                if restart_if_running && self.daemon_child.is_some() {
                    self.stop_daemon();
                    self.start_daemon();
                }
            }
            Err(e) => {
                self.task_status = Some((format!("Erreur sauvegarde : {e}"), false));
                self.push_log(format!("[Err] Sauvegarde config.json : {e}"));
            }
        }
    }

    fn poll_background(&mut self) {
        let mut pending = Vec::new();
        let mut exited = false;
        if let Some(rx) = &self.daemon_rx {
            while let Ok(msg) = rx.try_recv() {
                match msg {
                    LogMsg::Line(line) => pending.push(line),
                    LogMsg::Exited => exited = true,
                }
            }
        }
        for line in pending {
            self.push_log(line);
        }

        if let Some(child) = self.daemon_child.as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                let pid = self.daemon_pid.take();
                self.daemon_child = None;
                self.daemon_rx = None;
                self.push_log(format!(
                    "[Err] Daemon arrêté ({status}){}",
                    pid.map(|p| format!(" PID {p}")).unwrap_or_default()
                ));
            }
        } else if exited {
            self.daemon_rx = None;
        }

        let mut web_pending = Vec::new();
        let mut web_exited = false;
        if let Some(rx) = &self.web_rx {
            while let Ok(msg) = rx.try_recv() {
                match msg {
                    LogMsg::Line(line) => web_pending.push(line),
                    LogMsg::Exited => web_exited = true,
                }
            }
        }
        for line in web_pending {
            self.push_log(line);
        }

        if let Some(child) = self.web_child.as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                let pid = self.web_pid.take();
                self.web_child = None;
                self.web_rx = None;
                self.push_log(format!(
                    "[Web] Serveur arrêté ({status}){}",
                    pid.map(|p| format!(" PID {p}")).unwrap_or_default()
                ));
                if self.web_task_rx.is_some() {
                    self.web_task_rx = None;
                    self.show_logs = true;
                    self.task_status = Some((
                        format!("Serveur DashWeb arrêté ({status}) — voir Journal"),
                        false,
                    ));
                }
            }
        } else if web_exited {
            self.web_rx = None;
        }

        if let Some(rx) = &self.web_task_rx {
            if let Ok(res) = rx.try_recv() {
                self.web_task_rx = None;
                match res {
                    Ok(url) => {
                        self.task_status = Some(("DashWeb prêt".to_string(), true));
                        self.open_url_in_browser(&url);
                    }
                    Err(err) => {
                        self.task_status = Some((err.clone(), false));
                        self.push_log(format!("[Web] {err}"));
                    }
                }
            }
        }

        if let Some(rx) = &self.task_rx {
            if let Ok(TaskMsg::Done(res)) = rx.try_recv() {
                self.task_rx = None;
                match res {
                    Ok(ok) => {
                        self.task_status = Some((ok.clone(), true));
                        self.push_log(format!("[UI] {ok}"));
                    }
                    Err(err) => {
                        self.task_status = Some((err.clone(), false));
                        self.push_log(format!("[Err] Réanalyse : {err}"));
                    }
                }
                self.reload_if_changed(true);
            }
        }

        if self.last_poll.elapsed() >= POLL_INTERVAL {
            self.last_poll = Instant::now();
            self.web_alive = probe_web_health(LOCAL_WEB_ADDR);
            self.reload_if_changed(false);
        }
    }

    fn render_header(&mut self, ui: &mut egui::Ui) {
        let running = self.daemon_child.is_some();
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                let dot_color = if running { COLOR_GREEN } else { COLOR_GRAY };
                let status_text = if running {
                    "Service actif"
                } else {
                    "Arrêté"
                };
                draw_status_dot(ui, dot_color, 5.0);
                ui.vertical(|ui| {
                    ui.spacing_mut().item_spacing.y = 0.0;
                    ui.label(RichText::new(status_text).strong().size(15.0).color(COLOR_TEXT));
                    let sub = match self.daemon_pid {
                        Some(pid) => format!("watch_coach.py --coach  (PID {pid})"),
                        None => "watch_coach.py --coach".to_string(),
                    };
                    ui.label(RichText::new(sub).small().color(COLOR_MUTED));
                });

                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let btn_text = if running { "Stop" } else { "Start" };
                    let btn_color = if running { COLOR_RED } else { COLOR_GREEN };
                    if ui
                        .add_sized(
                            [74.0, 28.0],
                            egui::Button::new(RichText::new(btn_text).strong().color(btn_color)),
                        )
                        .clicked()
                    {
                        if running {
                            self.stop_daemon();
                        } else {
                            self.start_daemon();
                        }
                    }
                });
            });
        });
    }

    fn render_summary(&self, ui: &mut egui::Ui) {
        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                let (time_str, dps_str) = match &self.snapshot.last_pull {
                    Some(pull) => (
                        pull.short_time(),
                        format!("{} DPS", format_int(pull.dps.round() as i64)),
                    ),
                    None => ("—".to_string(), "aucun pull".to_string()),
                };
                ui.label(RichText::new("Dernier pull :").small().color(COLOR_MUTED));
                ui.label(RichText::new(time_str).small().strong().color(COLOR_TEXT));
                ui.label(RichText::new("·").color(COLOR_MUTED));
                ui.label(RichText::new(dps_str).small().strong().color(COLOR_GREEN));

                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let mode = &self.snapshot.data_lua.mode;
                    let mode_color = if mode == "simc" {
                        COLOR_GREEN
                    } else {
                        COLOR_AMBER
                    };
                    ui.label(RichText::new(mode).small().strong().color(mode_color));
                    ui.label(RichText::new("SimC :").small().color(COLOR_MUTED));
                });
            });
            ui.horizontal(|ui| {
                let char_spec = match &self.snapshot.last_pull {
                    Some(pull) => pull.display_char_spec(),
                    None => "—".to_string(),
                };
                ui.label(RichText::new("Perso / spec :").small().color(COLOR_MUTED));
                ui.label(RichText::new(char_spec).small().strong().color(COLOR_ACCENT));
            });
        });
    }

    fn render_actions(&mut self, ctx: &egui::Context, ui: &mut egui::Ui) {
        let busy = self.task_rx.is_some();
        let web_busy = self.web_task_rx.is_some();

        ui.horizontal_wrapped(|ui| {
            let web_label = if web_busy {
                "Démarrage..."
            } else {
                "Ouvrir DashWeb"
            };
            if ui
                .add_enabled(!web_busy, egui::Button::new(web_label))
                .clicked()
            {
                self.open_dashweb();
            }

            let update_label = if busy {
                "MàJ..."
            } else {
                "MàJ DashWeb"
            };
            if ui
                .add_enabled(!busy && !web_busy, egui::Button::new(update_label))
                .clicked()
            {
                self.trigger_update_dashweb();
            }

            if ui.button("Ouvrir ai_prompts").clicked() {
                self.open_ai_prompts();
            }

            let re_label = if busy {
                "Analyse..."
            } else {
                "Réanalyser dernier pull"
            };
            if ui.add_enabled(!busy, egui::Button::new(re_label)).clicked() {
                self.trigger_reanalyze_latest();
            }

            let simc_label = if busy {
                "SimC..."
            } else {
                "SimC build"
            };
            if ui.add_enabled(!busy, egui::Button::new(simc_label)).clicked() {
                self.trigger_simc_build();
            }

            let log_btn = if self.show_logs {
                "Journal v"
            } else {
                "Journal >"
            };
            if ui.button(log_btn).clicked() {
                self.show_logs = !self.show_logs;
            }

            if ui
                .button(RichText::new("Quitter").color(COLOR_RED))
                .clicked()
            {
                self.stop_web_server();
                self.stop_daemon();
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            }
        });

        if busy || web_busy {
            let label = if web_busy {
                "Démarrage DashWeb..."
            } else {
                self.task_status
                    .as_ref()
                    .map(|(m, _)| m.as_str())
                    .unwrap_or("Opération en cours...")
            };
            ui.horizontal(|ui| {
                ui.spinner();
                ui.label(RichText::new(label).small().color(COLOR_MUTED));
            });
        } else if let Some((msg, ok)) = &self.task_status {
            let color = if *ok { COLOR_GREEN } else { COLOR_RED };
            ui.label(RichText::new(msg).small().color(color));
        }
    }

    fn render_service_lights(&mut self, ui: &mut egui::Ui) {
        let daemon_ok = self.daemon_child.is_some();

        let (addon_color, addon_detail) = match &self.snapshot.last_pull {
            Some(p) if !p.build_hash.trim().is_empty() && !p.talent_spell_ids.is_empty() => {
                let is_demo = p.build_hash.to_ascii_lowercase().starts_with("demo-");
                let has_implosion = p.talent_spell_ids.contains(&196277);
                let impl_tag = if has_implosion { " · Implosion OK" } else { "" };
                let color = if is_demo { COLOR_AMBER } else { COLOR_GREEN };
                (
                    color,
                    format!(
                        "{} · {} talents{impl_tag}",
                        p.build_hash.trim(),
                        p.talent_spell_ids.len()
                    ),
                )
            }
            Some(p) if !p.build_hash.trim().is_empty() => {
                (COLOR_AMBER, format!("{} · talents absents", p.build_hash.trim()))
            }
            _ => (COLOR_RED, "build_hash absent".to_string()),
        };

        let (pull_color, pull_detail) = match &self.snapshot.last_pull {
            Some(p) if p.duration_s > 0.0 => {
                let scen = if p.scenario_hint.trim().is_empty() {
                    "?".to_string()
                } else {
                    p.scenario_hint.trim().to_ascii_uppercase()
                };
                let color = if scen == "?" { COLOR_AMBER } else { COLOR_GREEN };
                (
                    color,
                    format!("{scen} · {:.1}s · {}", p.duration_s, p.buff_sig()),
                )
            }
            _ => (COLOR_RED, "aucun pull".to_string()),
        };

        let simc_color = if self.snapshot.simc_ref.matched {
            COLOR_GREEN
        } else if self.snapshot.simc_ref.partial {
            COLOR_AMBER
        } else {
            COLOR_RED
        };
        let simc_detail = self.snapshot.simc_ref.detail.clone();

        let (web_color, web_detail) = if self.web_alive {
            (COLOR_GREEN, format!("actif ({LOCAL_WEB_URL})"))
        } else {
            (COLOR_GRAY, "arrêté (cliquer Ouvrir DashWeb)".to_string())
        };

        let all_core_green = daemon_ok
            && addon_color == COLOR_GREEN
            && pull_color == COLOR_GREEN
            && simc_color == COLOR_GREEN
            && !self.checks.any_missing();
        let any_core_red = addon_color == COLOR_RED
            || pull_color == COLOR_RED
            || simc_color == COLOR_RED
            || self.checks.any_missing();

        let (overall_text, overall_color) = if all_core_green {
            ("Feu vert", COLOR_GREEN)
        } else if any_core_red {
            ("Incomplet", COLOR_RED)
        } else {
            ("À vérifier", COLOR_AMBER)
        };

        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("État des services")
                        .small()
                        .strong()
                        .color(COLOR_ACCENT),
                );
                ui.add_space(4.0);
                draw_status_dot(ui, overall_color, 4.5);
                ui.label(
                    RichText::new(overall_text)
                        .small()
                        .strong()
                        .color(overall_color),
                );
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    if ui.small_button("Revérifier").clicked() {
                        self.checks = HealthChecks::run(&self.paths, &self.config_form);
                        self.web_alive = probe_web_health(LOCAL_WEB_ADDR);
                        self.reload_if_changed(true);
                    }
                });
            });
            ui.add_space(2.0);
            service_row(
                ui,
                "Daemon local",
                if daemon_ok { COLOR_GREEN } else { COLOR_RED },
                if daemon_ok { "actif (0 appel IA auto)" } else { "arrêté" },
            );
            service_row(ui, "Addon / Build", addon_color, &addon_detail);
            service_row(ui, "Pull / Fenêtre", pull_color, &pull_detail);
            service_row(ui, "SimC build", simc_color, &simc_detail);
            service_row(ui, "DashWeb", web_color, &web_detail);
            service_row(
                ui,
                "Prompt IA tiers",
                COLOR_GREEN,
                "export manuel via DashWeb",
            );
        });
    }

    fn render_checks(&mut self, ui: &mut egui::Ui) {
        let any_missing = self.checks.any_missing();
        let mut save_requested = false;

        card_frame().show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new("Auto-détection")
                        .small()
                        .strong()
                        .color(COLOR_ACCENT),
                );
            });
            ui.add_space(2.0);

            check_row(ui, "Logs WoW", &self.checks.wow_logs);
            check_row(ui, "SavedVariables", &self.checks.saved_vars);
            check_row(ui, "simc.exe", &self.checks.simc_exe);
            check_row(ui, "Profil pilou.simc", &self.checks.simc_profile);
            check_row_optional(ui, "Clé / endpoint LLM", &self.checks.llm);

            if any_missing {
                ui.separator();
                ui.label(
                    RichText::new("Éléments manquants — complétez ci-dessous :")
                        .small()
                        .color(COLOR_AMBER),
                );
                egui::Grid::new("missing_grid")
                    .num_columns(2)
                    .spacing([8.0, 4.0])
                    .show(ui, |ui| {
                        if !self.checks.wow_logs.ok {
                            inline_input(ui, "combat_log / dossier", &mut self.config_form.combat_log);
                        }
                        if !self.checks.saved_vars.ok {
                            inline_input(ui, "saved_vars", &mut self.config_form.saved_vars);
                        }
                        if !self.checks.simc_exe.ok {
                            inline_input(ui, "simc_exe", &mut self.config_form.simc_exe);
                        }
                        if !self.checks.simc_profile.ok {
                            inline_input(ui, "profile (.simc)", &mut self.config_form.profile);
                        }
                    });
                if ui
                    .button(RichText::new("Enregistrer").small().strong().color(COLOR_GREEN))
                    .clicked()
                {
                    save_requested = true;
                }
            }
        });

        if save_requested {
            self.save_config(true);
        }
    }

    fn render_advanced(&mut self, ui: &mut egui::Ui) {
        let mut save_requested = false;
        egui::CollapsingHeader::new(RichText::new("Options avancées").small().color(COLOR_MUTED))
            .default_open(false)
            .show(ui, |ui| {
                ui.label(
                    RichText::new(format!("Racine : {}", self.paths.root.display()))
                        .small()
                        .color(COLOR_MUTED),
                );
                ui.add_space(4.0);
                egui::Grid::new("adv_grid")
                    .num_columns(2)
                    .spacing([8.0, 4.0])
                    .show(ui, |ui| {
                        inline_input(ui, "web_url (DashWeb)", &mut self.config_form.web_url);
                        inline_input(ui, "web_dir (PilouCoachWeb)", &mut self.config_form.web_dir);
                        inline_input(ui, "wow_dir", &mut self.config_form.wow_dir);
                        inline_input(ui, "combat_log", &mut self.config_form.combat_log);
                        inline_input(ui, "saved_vars", &mut self.config_form.saved_vars);
                        inline_input(ui, "simc_exe", &mut self.config_form.simc_exe);
                        inline_input(ui, "profile (.simc)", &mut self.config_form.profile);
                        inline_input(ui, "llm_endpoint", &mut self.config_form.llm_endpoint);
                        inline_input(ui, "llm_model", &mut self.config_form.llm_model);
                        ui.label(RichText::new("llm_api_key").small().color(COLOR_MUTED));
                        ui.add(
                            egui::TextEdit::singleline(&mut self.config_form.llm_api_key)
                                .password(true)
                                .desired_width(250.0),
                        );
                        ui.end_row();
                    });
                ui.add_space(4.0);
                if ui
                    .button(RichText::new("Enregistrer").small().strong().color(COLOR_GREEN))
                    .clicked()
                {
                    save_requested = true;
                }
            });

        if save_requested {
            self.save_config(true);
        }
    }

    fn render_logs_panel(&mut self, ctx: &egui::Context) {
        if !self.show_logs {
            return;
        }
        egui::TopBottomPanel::bottom("log_panel")
            .resizable(true)
            .default_height(120.0)
            .min_height(70.0)
            .frame(
                egui::Frame::none()
                    .fill(COLOR_CARD)
                    .inner_margin(egui::Margin::symmetric(8.0, 6.0))
                    .stroke(Stroke::new(1.0_f32, COLOR_BORDER)),
            )
            .show(ctx, |ui| {
                egui::ScrollArea::vertical()
                    .stick_to_bottom(true)
                    .show(ui, |ui| {
                        for line in &self.logs {
                            let color = if line.contains("[Err]") {
                                COLOR_RED
                            } else if line.contains("[Web]") {
                                Color32::from_rgb(125, 211, 252)
                            } else if line.contains("[Daemon]") {
                                Color32::from_rgb(196, 212, 232)
                            } else {
                                COLOR_MUTED
                            };
                            ui.label(
                                RichText::new(line)
                                    .size(11.0)
                                    .monospace()
                                    .color(color),
                            );
                        }
                    });
            });
    }
}

impl eframe::App for PilouCoachApp {
    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.poll_background();
        ctx.request_repaint_after(Duration::from_millis(500));

        self.render_logs_panel(ctx);

        egui::CentralPanel::default()
            .frame(
                egui::Frame::none()
                    .fill(COLOR_BG)
                    .inner_margin(egui::Margin::same(10.0)),
            )
            .show(ctx, |ui| {
                egui::ScrollArea::vertical().show(ui, |ui| {
                    self.render_header(ui);
                    ui.add_space(6.0);
                    self.render_summary(ui);
                    ui.add_space(8.0);
                    self.render_actions(ctx, ui);
                    ui.add_space(8.0);
                    self.render_service_lights(ui);
                    ui.add_space(6.0);
                    self.render_checks(ui);
                    ui.add_space(6.0);
                    self.render_advanced(ui);
                });
            });
    }
}

impl Drop for PilouCoachApp {
    fn drop(&mut self) {
        self.stop_web_server();
        self.stop_daemon();
    }
}

fn is_local_web_url(raw: &str) -> bool {
    let trimmed = raw.trim().trim_end_matches('/').to_ascii_lowercase();
    trimmed.is_empty()
        || trimmed == "http://127.0.0.1:3000"
        || trimmed == "http://localhost:3000"
        || trimmed.starts_with("http://127.0.0.1:3000/")
        || trimmed.starts_with("http://localhost:3000/")
}

fn probe_web_health(addr: &str) -> bool {
    let Ok(socket_addr) = addr.parse::<SocketAddr>() else {
        return false;
    };
    let Ok(mut stream) = TcpStream::connect_timeout(&socket_addr, Duration::from_millis(350)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(400)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
    let req = "GET /api/health HTTP/1.1\r\nHost: 127.0.0.1:3000\r\nConnection: close\r\n\r\n";
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 64];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.") && (head.contains(" 200 ") || head.contains(" 204 "))
        }
        _ => false,
    }
}

fn draw_status_dot(ui: &mut egui::Ui, color: Color32, radius: f32) {
    let size = Vec2::splat(radius * 2.0 + 4.0);
    let (rect, _resp) = ui.allocate_exact_size(size, egui::Sense::hover());
    ui.painter().circle_filled(rect.center(), radius, color);
}

fn service_row(ui: &mut egui::Ui, label: &str, color: Color32, detail: &str) {
    ui.horizontal(|ui| {
        draw_status_dot(ui, color, 4.0);
        ui.label(RichText::new(label).small().strong().color(COLOR_TEXT));
        ui.label(RichText::new(detail).small().color(COLOR_MUTED));
    });
}

fn check_row(ui: &mut egui::Ui, label: &str, item: &CheckItem) {
    let color = if item.ok { COLOR_GREEN } else { COLOR_RED };
    service_row(ui, label, color, &item.detail);
}

fn check_row_optional(ui: &mut egui::Ui, label: &str, item: &CheckItem) {
    let color = if item.ok { COLOR_GREEN } else { COLOR_GRAY };
    service_row(ui, label, color, &item.detail);
}

fn inline_input(ui: &mut egui::Ui, label: &str, value: &mut String) {
    ui.label(RichText::new(label).small().color(COLOR_MUTED));
    ui.add(egui::TextEdit::singleline(value).desired_width(250.0));
    ui.end_row();
}

fn card_frame() -> egui::Frame {
    egui::Frame::none()
        .fill(COLOR_CARD)
        .rounding(Rounding::same(6.0))
        .stroke(Stroke::new(1.0_f32, COLOR_BORDER))
        .inner_margin(egui::Margin::same(10.0))
}

fn short_now_hms() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let h = ((secs / 3600) + 1) % 24;
    let m = (secs / 60) % 60;
    let s = secs % 60;
    format!("{h:02}:{m:02}:{s:02}")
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
