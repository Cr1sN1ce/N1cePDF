//! Opt-in, actual desktop UI rendering without a display server.
//!
//! N1CEPDF_PREVIEW_OUTPUT=<directory> [N1CEPDF_PREVIEW_INPUT=<pdf-or-project>]
//! cargo test -p n1ce-desktop render_real_desktop_preview -- --ignored --nocapture
use crate::{N1ceApp, app::Tab, model::rich_selection};
use anyhow::{Context, Result};
use eframe::egui::{self, Pos2, Rect};
use egui_wgpu::{Renderer, RendererOptions, ScreenDescriptor, wgpu};
use n1ce_core::{Command, Document, ImagePatch, ImagePlacement, Position, Selection, StylePatch};
use std::{
    path::{Path, PathBuf},
    time::Duration,
};

struct Offscreen {
    device: wgpu::Device,
    queue: wgpu::Queue,
    renderer: Renderer,
    texture: wgpu::Texture,
    width: u32,
    height: u32,
}

impl Offscreen {
    fn new(width: u32, height: u32) -> Result<Self> {
        let instance = wgpu::Instance::new(wgpu::InstanceDescriptor {
            backends: if cfg!(windows) {
                wgpu::Backends::DX12
            } else {
                wgpu::Backends::VULKAN | wgpu::Backends::GL
            },
            ..wgpu::InstanceDescriptor::new_without_display_handle()
        });
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::LowPower,
            force_fallback_adapter: true,
            compatible_surface: None,
            ..Default::default()
        }))
        .context("No software GPU adapter for the real UI preview")?;
        eprintln!("Offscreen adapter: {:?}", adapter.get_info());
        let (device, queue) =
            pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
                label: Some("N1cePDF preview device"),
                ..Default::default()
            }))?;
        let renderer = Renderer::new(
            &device,
            wgpu::TextureFormat::Rgba8Unorm,
            RendererOptions {
                dithering: false,
                predictable_texture_filtering: true,
                ..Default::default()
            },
        );
        let texture = device.create_texture(&wgpu::TextureDescriptor {
            label: Some("N1cePDF desktop preview"),
            size: wgpu::Extent3d {
                width,
                height,
                depth_or_array_layers: 1,
            },
            mip_level_count: 1,
            sample_count: 1,
            dimension: wgpu::TextureDimension::D2,
            format: wgpu::TextureFormat::Rgba8Unorm,
            usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
            view_formats: &[],
        });
        Ok(Self {
            device,
            queue,
            renderer,
            texture,
            width,
            height,
        })
    }

    fn frame(&mut self, ctx: &egui::Context, app: &mut N1ceApp, frame: usize) -> Result<()> {
        self.frame_with_events(ctx, app, frame, Vec::new())
    }

    fn frame_with_events(
        &mut self,
        ctx: &egui::Context,
        app: &mut N1ceApp,
        frame: usize,
        events: Vec<egui::Event>,
    ) -> Result<()> {
        let input = egui::RawInput {
            screen_rect: Some(Rect::from_min_size(
                Pos2::ZERO,
                egui::vec2(self.width as f32, self.height as f32),
            )),
            // Let egui's real fade animations settle between capture frames.
            time: Some(frame as f64 / 10.0),
            focused: true,
            events,
            ..Default::default()
        };
        let mut output = ctx.run_ui(input, |ui| app.show(ui));
        for (id, deltas) in &output.textures_delta.set {
            for delta in deltas {
                self.renderer
                    .update_texture(&self.device, &self.queue, *id, delta);
            }
        }
        let jobs = ctx.tessellate(std::mem::take(&mut output.shapes), output.pixels_per_point);
        let descriptor = ScreenDescriptor {
            size_in_pixels: [self.width, self.height],
            pixels_per_point: output.pixels_per_point,
        };
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                label: Some("desktop preview render"),
            });
        let commands = self.renderer.update_buffers(
            &self.device,
            &self.queue,
            &mut encoder,
            &jobs,
            &descriptor,
        );
        {
            let view = self.texture.create_view(&Default::default());
            let mut pass = encoder
                .begin_render_pass(&wgpu::RenderPassDescriptor {
                    label: Some("real N1ceApp::show"),
                    color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                        view: &view,
                        depth_slice: None,
                        resolve_target: None,
                        ops: wgpu::Operations {
                            load: wgpu::LoadOp::Clear(wgpu::Color::WHITE),
                            store: wgpu::StoreOp::Store,
                        },
                    })],
                    ..Default::default()
                })
                .forget_lifetime();
            self.renderer.render(&mut pass, &jobs, &descriptor);
        }
        self.queue.submit(
            commands
                .into_iter()
                .chain(std::iter::once(encoder.finish())),
        );
        for id in &output.textures_delta.free {
            self.renderer.free_texture(id);
        }
        output.textures_delta.clear();
        Ok(())
    }

    fn save(&self, path: &Path) -> Result<()> {
        let row_bytes = self.width * 4;
        let padded = row_bytes.div_ceil(wgpu::COPY_BYTES_PER_ROW_ALIGNMENT)
            * wgpu::COPY_BYTES_PER_ROW_ALIGNMENT;
        let buffer = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("N1cePDF preview readback"),
            size: u64::from(padded) * u64::from(self.height),
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            mapped_at_creation: false,
        });
        let mut encoder = self.device.create_command_encoder(&Default::default());
        encoder.copy_texture_to_buffer(
            self.texture.as_image_copy(),
            wgpu::TexelCopyBufferInfo {
                buffer: &buffer,
                layout: wgpu::TexelCopyBufferLayout {
                    offset: 0,
                    bytes_per_row: Some(padded),
                    rows_per_image: None,
                },
            },
            self.texture.size(),
        );
        self.queue.submit([encoder.finish()]);
        let (tx, rx) = std::sync::mpsc::channel();
        buffer
            .slice(..)
            .map_async(wgpu::MapMode::Read, move |result| {
                let _ = tx.send(result);
            });
        self.device.poll(wgpu::PollType::Wait {
            submission_index: None,
            timeout: Some(Duration::from_secs(30)),
        })?;
        rx.recv_timeout(Duration::from_secs(30))??;
        let mapped = buffer.slice(..).get_mapped_range()?;
        let pixels: Vec<u8> = mapped
            .chunks_exact(padded as usize)
            .flat_map(|row| row[..row_bytes as usize].iter().copied())
            .collect();
        image::save_buffer(
            path,
            &pixels,
            self.width,
            self.height,
            image::ColorType::Rgba8,
        )?;
        drop(mapped);
        buffer.unmap();
        eprintln!("Real desktop preview: {}", path.display());
        Ok(())
    }
}

#[test]
#[ignore = "requires a software graphics adapter; produces real desktop PNG artifacts"]
fn render_real_desktop_preview() -> Result<()> {
    let output = PathBuf::from(
        std::env::var_os("N1CEPDF_PREVIEW_OUTPUT")
            .context("Set N1CEPDF_PREVIEW_OUTPUT to the artifact directory")?,
    );
    std::fs::create_dir_all(&output)?;
    let ctx = egui::Context::default();
    let mut app = N1ceApp::new(&ctx, None);
    app.settings.theme = n1ce_core::Theme::Light;
    app.settings.zoom = 1.0;
    app.settings.apply_theme(&ctx);
    ctx.set_zoom_factor(1.0);
    app.error = None;
    let imported = if let Some(input) = std::env::var_os("N1CEPDF_PREVIEW_INPUT") {
        let path = PathBuf::from(input);
        let document = if path
            .extension()
            .is_some_and(|extension| extension == "n1pdf")
        {
            n1ce_core::load_project(&path)?
        } else {
            n1ce_pdf::import_pdf(&path, &n1ce_pdf::ImportOptions::default())?
        };
        app.replace_document(document, None);
        true
    } else {
        let mut document = Document::with_text(&format!(
            "Единый документ\nТекст и изображения\n{}\n{}\nРусский текст. România: țară, școală, înger. English text.",
            "Весь документ редактируется одним курсором. Текст свободно переносится между строками и страницами. ".repeat(5),
            "Изображение привязано к тексту. Можно изменить размер, включить обтекание, переместить или удалить его. ".repeat(5)
        ));
        document.title = "Редактирование текста и изображений".into();
        app.replace_document(document, None);
        let first = app.editor.document.paragraphs[0].id;
        app.command(Command::Format {
            range: Selection {
                anchor: Position {
                    paragraph: first,
                    offset: 0,
                },
                focus: Position {
                    paragraph: first,
                    offset: app.editor.document.paragraphs[0].char_len(),
                },
            },
            patch: StylePatch {
                bold: Some(true),
                size: Some(22.0),
                color: Some([29, 65, 105, 255]),
                ..Default::default()
            },
        });
        let body = app.editor.document.paragraphs[2].id;
        app.editor.set_selection(Selection::caret(Position {
            paragraph: body,
            offset: 0,
        }))?;
        app.rich.select(rich_selection(app.editor.selection));
        app.insert_image_bytes(crate::smoke::test_image()?, "Пример изображения.png".into())?;
        let id = app.selected_image.context("No inserted image")?;
        app.command(Command::UpdateImage {
            id,
            patch: ImagePatch {
                width: Some(150.0),
                height: Some(100.0),
                placement: Some(ImagePlacement::WrapRight),
                ..Default::default()
            },
        });
        false
    };
    let mut renderer = Offscreen::new(1360, 940)?;
    app.import_report_open = false;
    for frame in 0..4 {
        renderer.frame(&ctx, &mut app, frame)?;
    }
    renderer.save(&output.join("editor.png"))?;
    if imported {
        app.import_report_open = true;
        for frame in 4..8 {
            renderer.frame(&ctx, &mut app, frame)?;
        }
        renderer.save(&output.join("import-report.png"))?;
        app.import_report_open = false;
        if let Some(source) = &app.editor.document.source_pdf {
            let page = n1ce_pdf::render_source_page(source, 0, 920)?;
            app.source_texture = Some(ctx.load_texture(
                "preview-source",
                egui::ColorImage::from_rgba_unmultiplied(
                    [page.width as usize, page.height as usize],
                    &page.rgba,
                ),
                egui::TextureOptions::LINEAR,
            ));
            app.source_cache
                .push_back((0, app.source_texture.clone().unwrap()));
            app.source_view = true;
            app.tab = Tab::View;
            for frame in 8..12 {
                renderer.frame(&ctx, &mut app, frame)?;
            }
            renderer.save(&output.join("source.png"))?;
        }
    } else {
        let id = app.selected_image.context("Image selection was lost")?;
        let response = ctx
            .read_response(egui::Id::unique(("image", id)))
            .context("No real image response")?;
        let pos = response.rect.center();
        renderer.frame_with_events(
            &ctx,
            &mut app,
            4,
            vec![
                egui::Event::PointerMoved(pos),
                egui::Event::PointerButton {
                    pos,
                    button: egui::PointerButton::Secondary,
                    pressed: true,
                    modifiers: egui::Modifiers::NONE,
                },
            ],
        )?;
        renderer.frame_with_events(
            &ctx,
            &mut app,
            5,
            vec![egui::Event::PointerButton {
                pos,
                button: egui::PointerButton::Secondary,
                pressed: false,
                modifiers: egui::Modifiers::NONE,
            }],
        )?;
        for frame in 6..10 {
            renderer.frame(&ctx, &mut app, frame)?;
        }
        assert!(
            egui::Popup::is_any_open(&ctx),
            "Right click did not open the image menu"
        );
        renderer.save(&output.join("image-context-menu.png"))?;
        egui::Popup::close_all(&ctx);
        app.settings_open = true;
        for frame in 10..14 {
            renderer.frame(&ctx, &mut app, frame)?;
        }
        renderer.save(&output.join("settings.png"))?;
    }
    assert!(app.error.is_none(), "Unexpected app error: {:?}", app.error);
    Ok(())
}
