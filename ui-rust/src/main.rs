#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod app;
mod loader;
mod models;

use app::PilouCoachApp;
use eframe::egui;

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([460.0, 380.0])
            .with_min_inner_size([400.0, 260.0])
            .with_title("PilouCoach — Contrôle"),
        ..Default::default()
    };

    eframe::run_native(
        "PilouCoach",
        options,
        Box::new(|cc| Ok(Box::new(PilouCoachApp::new(cc)))),
    )
}
