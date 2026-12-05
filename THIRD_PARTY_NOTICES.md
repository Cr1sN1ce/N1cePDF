# Third-party components

The Rust preview uses eframe/egui, egui_richedit, pdfium-render, krilla and the dependencies pinned in Cargo.lock. The runtime package also includes PDFium and Tesseract; these native libraries are not rewritten in Rust.

Bundled DejaVu font license: assets/fonts/LICENSE-DejaVu.txt.

The Windows build copies license files for locked Rust crates, Rust standard-library notices and native runtimes into the package. Runtime versions, sources and verification are documented in [packaging/rust/THIRD_PARTY_NOTICES.md](packaging/rust/THIRD_PARTY_NOTICES.md).

No Python interpreter or Qt libraries are shipped by the Rust build. The project's root LICENSE remains a maintainer-selected licensing placeholder from the prior repository; this rewrite does not silently change the project's licensing decision.
