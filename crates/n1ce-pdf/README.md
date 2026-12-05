# n1ce-pdf

Rust-only application backend for PDF import, preview, OCR and searchable export. The native PDFium library and optional Tesseract executable are runtime dependencies; no Python process is used.

## Contracts

- Every source page is visited. Native characters are read through the page text API, independently of top-level object structure, hyperlinks or tags.
- PDFium's generated word-gap spaces inherit adjacent text typography; placeholder font metadata must not collapse them into nearly invisible gaps.
- Images are visited recursively through Form XObjects. Multiple placements of one resource become independently editable image instances.
- Source page dimensions and section changes survive import. Original page breaks are preserved by default and can be changed through the logical document.
- A page report distinguishes imported Unicode, preserved visual glyphs, OCR text and image counts. Visible characters without a usable Unicode mapping become inline images with an explicit warning; they are not advertised as recognized/searchable text.
- Unsupported graphics, complex tables and annotations are recorded in the import report. The untouched PDF is retained in the `.n1pdf` project for Source preview. This version does not reconstruct arbitrary vector tables as editable tables.
- Text and image output use the same layout plan as the desktop editor. Export checks that every image is represented exactly once and independently extracts all searchable PDF text before atomically replacing a destination file.
- Editable PDF state is bound to a fingerprint of page images, searchable text, page dimensions and link targets. Changed external PDFs are imported from their current visible content instead of restoring stale state.
- A shared PDF contains current model data and referenced assets only. Original PDFs, deleted assets and undo history are not hidden in its editable attachment. Source preview after reopening shows the current exported PDF.
- OCR invokes a local Tesseract process with bounded page time. Language packs are discovered, not hardcoded to three choices. Full-page scan conversion and mixed image/text recognition require review; arbitrary source layout is not promised.

## Runtime lookup

`N1CEPDF_PDFIUM` accepts an explicit library file or directory. Packaged runtime locations beside the executable and `runtime/pdfium/lib` are checked, followed by a system library. `N1CEPDF_TESSERACT` accepts the Tesseract executable; the adjacent `tessdata` directory is discovered. Import options also allow explicit runtime, language and password settings.

## Validation

```bash
cargo test -p n1ce-pdf
cargo run -p n1ce-pdf --example audit_pdf -- /absolute/path/to/document.pdf
cargo run -p n1ce-pdf --example exercise_document -- --output /outside/repository/checks /absolute/path/to/document.pdf
cargo clippy -p n1ce-pdf --all-targets -- -D warnings
```

The audit helper prints aggregate counts and roundtrip results; it does not print document text or write copies of user files. It runs native extraction, shared layout, independently verified searchable export and reopening of editable content.

The exercise helper keeps input PDFs read-only and writes edited projects/PDFs to the explicitly supplied directory. It inserts a generated PNG at a text caret, checks inline and both wrapping modes, inserts text before its anchor, moves the image, formats across paragraphs, checks undo/redo, and performs two export/reopen/edit cycles. It verifies actual PDF text and image objects independently of embedded editor state and prints aggregate timings only. Use a private output directory for private documents.

`tests/fixtures` contains generated synthetic documents only: plain text, ordinary/tagged links, images, nested text/images, landscape pages, generated word-gap spaces, and deliberately invalid Unicode mappings. User documents are not stored in the repository.
