#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() -> eframe::Result {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    if arguments.iter().any(|arg| arg == "--version") {
        println!("N1cePDF {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
    if arguments.first().is_some_and(|a| a == "--workspace-test") {
        let Some(output) = arguments.get(1) else {
            std::process::exit(64);
        };
        let paths = arguments[2..]
            .iter()
            .map(std::path::PathBuf::from)
            .collect();
        if let Err(err) = n1ce_desktop::verify_workspace(std::path::Path::new(output), paths) {
            eprintln!("{err:#}");
            std::process::exit(1);
        }
        return Ok(());
    }
    if let Some(index) = arguments.iter().position(|arg| arg == "--table-test") {
        let Some(output) = arguments.get(index + 1) else {
            std::process::exit(64);
        };
        let ok =
            n1ce_desktop::smoke::table_files(std::path::Path::new(output), &arguments[index + 2..]);
        std::process::exit(if ok { 0 } else { 1 });
    }
    if let Some(index) = arguments.iter().position(|arg| arg == "--self-test") {
        let Some(output) = arguments.get(index + 1) else {
            eprintln!("Usage: n1cepdf --self-test <output-directory>");
            std::process::exit(64);
        };
        let ok = n1ce_desktop::smoke::run_and_report(std::path::Path::new(output));
        std::process::exit(if ok { 0 } else { 1 });
    }
    let initial = arguments
        .into_iter()
        .filter(|arg| !arg.to_string_lossy().starts_with('-'))
        .map(std::path::PathBuf::from)
        .collect();
    let options = eframe::NativeOptions {
        viewport: eframe::egui::ViewportBuilder::default()
            .with_title("N1cePDF")
            .with_icon({
                let rgba = image::load_from_memory(include_bytes!("../../../assets/n1cepdf.png"))
                    .expect("The bundled application icon is a valid PNG")
                    .to_rgba8();
                eframe::egui::IconData {
                    width: rgba.width(),
                    height: rgba.height(),
                    rgba: rgba.into_raw(),
                }
            })
            .with_inner_size([1240.0, 850.0])
            .with_min_inner_size([800.0, 560.0]),
        ..Default::default()
    };
    // The Windows system OpenGL driver can expose only 1.1 (including CI/RDP).
    // DX12 can use a compatible hardware adapter or the Windows software adapter.
    #[cfg(windows)]
    let options = {
        let mut options = options;
        options.renderer = eframe::Renderer::Wgpu;
        if let eframe::egui_wgpu::WgpuSetup::CreateNew(setup) = &mut options.wgpu_options.wgpu_setup
        {
            setup.instance_descriptor.backends = eframe::wgpu::Backends::DX12;
        }
        options
    };
    eframe::run_native(
        "N1cePDF",
        options,
        Box::new(move |cc| {
            Ok(Box::new(n1ce_desktop::Workspace::new(
                &cc.egui_ctx,
                initial,
            )))
        }),
    )
}
