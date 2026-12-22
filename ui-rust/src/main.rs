#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod app;
mod i18n;
mod loader;
mod models;

use app::PilouCoachApp;
use eframe::egui;

fn main() -> eframe::Result<()> {
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_inner_size([920.0, 720.0])
            .with_min_inner_size([640.0, 460.0])
            .with_title("PilouCoach — Dashboard"),
        ..Default::default()
    };

    eframe::run_native(
        "PilouCoach",
        options,
        Box::new(|cc| Ok(Box::new(PilouCoachApp::new(cc)))),
    )
}
