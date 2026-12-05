# N1cePDF 2 architecture

## Why the document model changed

The previous application combined local PDF object edits, OCR pixel replacement
and a separate rich-text dialog. Some own outputs could not re-enter the same
editor, and a tagged link could reject otherwise valid paragraph edits.

The Rust application uses one logical document and one command history. PDF import
creates that document. Layout is derived state. Saving a project preserves the
model, and the PDF exporter uses the same measured layout as the editor.

## Model and commands

`Document` stores paragraph IDs, text runs, image atoms, assets, page/section
settings and source provenance. Styles belong to ranges, not to editing sessions.
Images have independent instance IDs and logical positions within paragraphs.
Text positions count characters; byte slicing is centralized and checked.

`Editor` applies commands to a candidate document and validates it before commit.
Undo snapshots share immutable image/source bytes through `Arc`; a text edit does
not clone the original PDF and every image. Grouped typing and rich clipboard
insertion remain single undo steps.

## Layout and interaction

The native GUI uses eframe/egui and one `egui_richedit::RichEdit`. Each model
paragraph is presented as a galley whose rows can span multiple pages. Offset maps
retain correspondence between drawn atoms and model positions, so selection and
typing can cross both paragraph and page boundaries.

Windows uses WGPU with DirectX 12, allowing hardware adapters or the system WARP
software adapter. Other platforms retain Glow. The Windows native-window test
is required in addition to headless checks: a passing editor self-test does not
establish that a graphics context can be created on a Windows desktop.

`n1ce-layout` calculates line widths around active image exclusion rectangles,
paragraph settings, page boundaries, rotated image extents and page sections.
It returns editable galleys, positioned image instances and measured text runs.
These also form the export plan. Paragraphs are reflowed from current content;
deleting text removes unnecessary continuation pages.

Bundled DejaVu Sans/Serif/Mono and their real bold/italic faces are registered in
egui and embedded by the PDF writer. Source font families are deterministically
substituted. Full font fallback and complex-script acceptance remain separate
work; displaying a Unicode string is not itself a language-support guarantee.

## PDF and OCR

PDFium traverses every page and provides full page text independently of the page
object editing API. Image extraction traverses Form XObjects recursively. Tagged
links do not make an entire page uneditable. The original PDF is retained for
source comparison and an explicit import report describes coverage and limits.

PDFium-generated spaces inherit neighboring formatting instead of their sentinel
1-point metadata. Visible glyphs without usable Unicode mappings are retained as
small image atoms, with their count reported. OCR invokes local Tesseract and
returns text into the same model. No cloud conversion service is required.

Arbitrary vector tables, diagrams and form behavior are not reconstructed as
editable logical tables/controls in this preview. Source view preserves access to
the original representation; an export review surfaces the consequence before a
flowing PDF is written. The source/export page counts may differ.

## Persistence

`.n1pdf` is a versioned ZIP with JSON model metadata, individual assets and the
optional original PDF. Decoding validates schema, sizes, IDs and references;
writing uses a temporary file and atomic replacement.

PDF export uses krilla, contains independently searchable text and image objects,
and is validated through PDFium before replacing a destination. An editable
attachment stores a sanitized current model and only referenced image assets.
It excludes original source bytes, removed assets and history. Its association
with visible content is verified with a fingerprint covering page rendering,
text, dimensions and links. External edits cause native reimport instead of
silently loading stale state.

## Delivery

Rust and dependency versions are pinned. The Windows build stages a native app,
PDFium, offline OCR and license notices, verifies runtime discovery from the
package, and produces a portable ZIP and a separate per-user preview installer.
CI checks the installed self-test and actual native window startup. Publishing
an installer artifact does not merge the rewrite or create a stable release.
