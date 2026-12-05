# N1cePDF Rust development contract

N1cePDF is an offline Windows document editor. This branch replaces the Python/Qt
runtime with Rust. Do not reintroduce a Python helper service or a second document
editor to work around a missing operation.

## Architecture

- `n1ce-core` owns the only authoritative `Document`, stable IDs, commands,
  transactions, selection, undo/redo, project storage, settings and profiles.
  Keep it independent of GUI and PDF libraries.
- `n1ce-layout` derives rows, pages, image positions and `LayoutPlan` from that
  document. The screen and PDF exporter consume the same plan and font bytes.
- `n1ce-pdf` imports all pages, performs local OCR where appropriate, retains
  source provenance and reports unsupported regions. It verifies searchable
  export before atomically replacing a destination file.
- `n1ce-desktop` owns UI and background job coordination. A single `RichEdit`
  covers all paragraphs; a paragraph boundary must not become an editing-session
  boundary. Do not create one independent TextEdit/undo history per paragraph.

## Text and images

Positions use Unicode character offsets, not byte offsets. Respect grapheme
boundaries for user-facing navigation. One image atom occupies one U+FFFC model
character and has its own instance ID; shared image bytes do not imply shared
placement. Style changes do not split the user's selection into separate editors.

Image wrapping is calculated from logical anchors and exclusion rectangles.
Do not implement it by inserting padding spaces/newlines into document text, by
replaying old PDF snapshots, or by comparing stale text hashes. Inline image atoms
reserve real geometric advances and line heights. Rotation changes their occupied
extent. Reflow must work both forward and backward after insertion and deletion.

Do not silently drop undecodable visible glyphs, vector regions, images or links.
Preserve what can be preserved and display an import review for unsupported
content. An unrelated annotation must not disable editing the entire document.
Generated PDFium whitespace needs the neighboring text's style; its sentinel
font metadata is not a usable text style.

## Saving and jobs

Failed commands preserve document, selection, history and typed drafts. Save
projects atomically after validation. Exported PDFs contain current referenced
assets and editable state, never the original PDF, deleted assets or undo history.
Verify embedded state against visible PDF content before trusting it after reopen.

Do not mark later edits clean when a background export completes. Open/new/close
and worker completion must not replace unsaved user input. Keep PDFium calls behind
the backend's serialization boundary, including test helpers and preview code.

## Verification

Use the pinned toolchain and `Cargo.lock`:

```text
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --all-targets --locked
```

Full PDF tests require PDFium, configured via `N1CEPDF_PDFIUM` or the packaged
runtime layout. Packaged `n1cepdf --self-test <output-directory>` also verifies
Tesseract availability. A missing dependency is not a passing test.

For editing changes, verify the actual UI entry point and a complete journey:
open -> edit across paragraphs -> insert/format/move image -> edit more text ->
undo/redo -> save -> close/reopen -> edit -> export/reopen. Compare independently
extracted text and real image objects, not only the embedded model. Text counts
alone do not detect invisible spaces, ligature ordering or bad layout; include a
visual check of the real widget tree for layout changes.

User PDFs are private test inputs kept outside this repository. Commit generated
fixtures and synthetic test outcomes only. Windows package checks must run against the
staged/installed executable without developer runtime environment variables.
Preview builds have a separate installation identity and never replace the stable
installation as a side effect.

## Reporting

Distinguish implemented behavior, verified behavior and remaining limitations.
Do not describe arbitrary PDF-to-Word fidelity, all-language support, or complete
feature parity with the previous version unless those scenarios were exercised.
Do not weaken assertions or remove a data-preservation guard merely to make a
build green. Fix the underlying contract and add a focused regression case.
