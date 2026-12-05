mod app;
mod canvas;
mod dialogs;
mod icons;
pub mod model;
pub mod settings;
pub mod smoke;

#[cfg(test)]
mod preview;
#[cfg(test)]
mod tests;

pub use app::N1ceApp;

mod workspace;
pub use workspace::{Workspace, verify_workspace};
mod navigation;
mod physical_pages;
mod thumbnails;
