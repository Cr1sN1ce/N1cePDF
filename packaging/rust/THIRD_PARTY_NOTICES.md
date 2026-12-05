# N1cePDF Rust preview: bundled components

The application runtime does not require Python. Build-time tools are not
included in the portable application or installer.

- **PDFium**, Chromium build 8193: `runtime/pdfium/pdfium.dll`.
  Its main license and upstream third-party notices are retained in
  `runtime/pdfium/LICENSE` and `runtime/pdfium/licenses/`.
- **Tesseract 5.5.0** and its dependent libraries: `runtime/ocr/` when OCR is
  included. Upstream documentation and notices are retained in
  `runtime/ocr/doc/` and `runtime/ocr/LICENSE`.
- **tessdata_fast 4.1.0**, English, Russian and Romanian models:
  `runtime/ocr/tessdata/`, with the upstream license alongside the models.
- **DejaVu fonts** embedded in the application: attribution and license are in
  `licenses/fonts/LICENSE-DejaVu.txt`.
- **Rust dependencies**: the build copies license/notice files supplied by
  packages into `licenses/rust-crates/`; `licenses/rust-dependencies.json`
  records the exact versions, declared licenses and source repositories.

`runtime/runtime-manifest.json` records upstream runtime URLs and verified
SHA-256 checksums. The project repository's `LICENSE` file is distributed
unchanged; this notice does not replace or choose the project's own license.
