# Architecture

## Continuous Editing (1.2.1)

Each source page is checked independently. Character coverage is compared against the full PDFium inventory before a page is admitted. Supported neighboring pages form one Qt rich-text session. Images stay inline and links and notes use text anchors during PDF export. The resulting pages are grafted into a copy of the original document so protected pages keep their original page objects and content.

Original Layout permits verified tagged annotation references to move. It preserves ParentTree entries and updates the associated OBJR page pointer. A transfer that would orphan marked page content or split a tagged annotation is refused before applying the edit. Unrelated protected fields stay in place.

## Document Editing (1.2.0)

Original Layout keeps using native PDF object operations and the existing undo stack. The Text sidebar compares source references with each PDFium text-page inventory. Form invocation paths distinguish reused occurrences. Editing a supported form text show clones each form along the selected path, updates only that invocation, and verifies the resulting text and neighboring positions before creating an undo command. Unsupported shows remain diagnostic regions.

Original Layout confines reflow to a confirmed column when nearby text establishes a gutter. For individual lines in dense layouts, the context menu offers an edit at the original position. Side wrapping processes identifiable adjacent paragraphs as a single undo transaction. Layouts that cross a page break before a remaining paragraph has been identified need Top and bottom wrapping.

Table reconstruction uses line coverage between cell coordinates to recover rectangular merges and recurring text alignments to identify borderless rows. When wrapping stays on one page without moving annotations, the image stores a recovery record of coordinates, line lengths, and a text hash. A later movement verifies the current text and offsets, restores the previous geometry, then applies the chosen wrapping mode at the new position. The recovery record contains no copy of the previous text.

Inline and Top and bottom wrapping also record continuation identifiers, content hashes and annotation offsets. Restoration imports the existing native operators from those continuations and returns the original annotation objects to their source page in one undoable transaction. Edited or reordered continuations and new destinations that point at a continuation block automatic removal.

Recoverable side wrapping keeps its continuation pages separate from the next existing page. In addition to continuation IDs and offsets, it records the replacement line coordinates and a text hash. Recovery reads the current text from those coordinates and reconstructs the original lines. Split link and markup copies are removed after their original annotation is returned to its original geometry.

Document Editing reconstructs supported text-only pages into a continuous Qt text document with styled spans. PDF export writes a separate file through a temporary PDF and atomic replacement. Files containing graphics, annotations, ambiguous same-line regions or unmapped text stay in Original Layout.

Hybrid OCR renders individual image and form regions on mixed pages at a bounded resolution, excludes native text, and keeps recognition cancellable. The existing automatic scope still recognizes pages without native text.
`n1cepdf/core` is Qt-free (document model, renderer, page ops, atomic save, validation). `n1cepdf/ui` depends on core, never the reverse. pikepdf owns the editable structure; pdfium renders byte snapshots. Workers return plain data tagged with a generation id; only the GUI thread touches widgets.

## v1.1.0 OCR design

`core/ocr.py` runs Tesseract via argument-list subprocess calls, temporary PNG/TSV files and
cancellation-aware polling. PDFium rendering/text extraction use the existing global lock;
Tesseract runs outside it. Recognition uses an immutable PDF snapshot, returns PDF-space lines,
and never mutates the document. All page results commit on the GUI thread as one macro command,
only if the revision still matches. Cancellation or failure discards partial results.

Manual mode filters OCR words overlapping existing text (including nested forms) and edit-layer
bounds; automatic mode skips pages with accessible text. Rendering removes page rotation so
coordinates map to unrotated PDF user space with the existing CropBox transform.

`core/ocr_layout.py` retains word boxes, analyzes adaptive gaps and repeated column boundaries,
and assigns independent field alignment. `ui/ocr_dialog.py` matches fonts per resulting field
using `edit/font_match.py`, then creates normal edit-layer TextBoxes with word geometry and
independent source masks. Manual split/merge is implemented in `edit/ocr_blocks.py` and committed
through ordinary undo macro commands, without another OCR invocation.

`edit/scan_rebuild.py` reconstructs only changed OCR source regions in original source image
coordinates. ReportLab emits replacement glyphs into a temporary PDF, PDFium samples them at
source image density, and the glyph pixels are composited into the original image. Compatible
direct image XObjects are replaced; unsupported placements refuse the operation unless the user
explicitly allows rasterizing that page. Unchanged pages and native text stay structured.

`edit/preview.py` uses the same reconstruction and drawing paths as export, rendering only the
object's crop at display device-pixel scale. `ui/edit_overlay.py` does not fit bitmaps to rounded
bounding-box widths, coalesces in-flight edits, rejects stale results and includes all changed
OCR blocks on the page in reconstruction context. This prevents overlapping blocks from showing
a different combination of pixels than the saved file.

`edit/ocr_state.py` stores versioned, JSON-encoded overlay state; version 1 remains readable and
version 2 retains words/regions/alignment. Changed OCR is baked into base image pixels before
state is stored. Committed OCR objects are excluded, so reopening never restores old image pixels.
Unchanged OCR and other retained overlays restore against this reconstructed base. No pickle or
executable serialization is used. Core imports the restoration helper lazily, as with the writer.

Native PDF inspection reads fonts/styles/colour and unambiguous Tc/Tz states. Font reuse checks
OS/2 fsType and Unicode coverage for embedded TrueType; unavailable fonts use local visual matching.
Replacement text remains vector PDF text. Ambiguous text-state mappings retain conservative defaults.
