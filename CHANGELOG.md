## 2.0.0-beta.1

Integrated the Rust editor into the original application. Added a multi-document workspace, Backstage, original-page scrolling, navigation and licensed Windows font matching. This prerelease is undergoing parity and upgrade testing.

# 2.0.0-alpha.1 — Rust preview

- Replaced the Python/Qt runtime with a native Rust workspace and one canonical document model.
- Added continuous rich-text editing, logical image anchors, measured inline images, wrapping, rotation-aware layout, and shared undo/redo.
- Import all PDF pages and nested text/image objects without rejecting documents for tagged links.
- Preserve unsupported visible glyphs, restore generated-space styling, and validate ligature/searchable-text export.
- Add atomic project storage and sanitized, content-verified editable PDF reopening.
- Add unified image controls and contextual icons, source preview/import review, themes and local profiles.
- Add locked Windows builds, offline native runtimes, portable/preview installers, installed self-test and native-window CI gate.

This is a preview of the new architecture. Arbitrary tables/vector layout and full previous-version feature parity are not claimed. Reflow may change pagination. See README and the import/export review.

---

## Historical Python releases

# Changelog

## 1.2.0

- Restore paginated Square, Tight and Through wrapping, including links and text markup split across continuation pages.

- Restore text, links and annotations from verified continuation pages when repositioning an image with Top and bottom or inline wrapping.

- Reconstruct regularly aligned borderless tables and rectangular merged cells in ruled tables.
- Restore the previous text layout when repositioning an image with a verified same-page wrapping record.

- Reconstruct regular ruled tables as editable cells and insert tables in Document Editing.
- Rewrite supported nested text arrays without changing other invocations of the same Form.
- Remember the image wrapping mode in the saved PDF and reapply it on movement or resizing.

- Add continuous rich-text editing and searchable PDF export for supported text-only layouts.
- Show read-only text from nested PDF objects alongside editable text in the Text sidebar.
- Add region-based OCR for mixed pages, additional image formats and a contextual image-wrapping selector.

## 1.1.9

- Read editable text across all PDF pages and navigate to it from the Text sidebar.
- Change image stacking and text wrapping from the image context menu, including contour wrapping for transparent images.
- Preserve the new text and image layout when saving a PDF.

## 1.1.8

- Insert images from files or the clipboard during inline text editing.
- Keep inserted images editable after saving and reopening a PDF.
- Move tightly spaced lines as a whole and keep them visible during reflow.

## 1.1.7

- Fill text fields, checkboxes and lists on the PDF page.
- Keep a single inline editing tool for existing PDF text.

## 1.1.6

- Reflow across compatible existing pages and keep links and markup attached to unchanged words.
- Keep relocated AcroForm controls fillable after saving.

## 1.1.5

- Move links and annotations with page reflow and display them in the live continuation preview.

## 1.1.4

- Continue overflowing text and page objects on new pages, with a live continuation preview.

## 1.1.3

- Add inline paragraph editing with live page-local reflow and undo.

## 1.1.2

- Add File Home with recent PDF previews, file search, and multi-file opening.

## 1.1.1

- Reconstruct positioned PDF glyphs into editable lines and paragraphs, including text in tables and columns.
- Click to edit a paragraph or Shift-click to edit one line. Saved replacements remain editable PDF text.

## 1.1.0

- Fix page rasterization fallback rejecting consent unless every changed OCR block was flagged.
  Consent now applies to the selected page, is undoable/revocable, and does not dirty OCR text.
- Pass identical page consent to writer and preview, discard obsolete preview denials, and
  report page-specific technical errors. Preserve original files on all failed saves.
- Detect restored legacy merged OCR geometry, propose resegmentation and retain/warn about edits.

- Adaptive OCR word segmentation for separate columns, labels and right-aligned values.
- Retained word coordinates; undoable manual split/merge and legacy OCR resegmentation.
- Local visual font matching, embedded TrueType permission/coverage checks and PDF Tc/Tz retention.
- Device-resolution previews without cached-bitmap fitting; shared raster reconstruction/export.
- Changed OCR baked into source image pixels with local background colour and opt-in inpainting.
- Explicit affected-page raster fallback; original image dimensions and untouched pages preserved.
- Private state is based on reconstructed pixels, excluding committed OCR objects.

- Offline Tesseract OCR for English, Russian and Romanian, including mixed PDFs.
- Current page, explicit page ranges, whole document and textless-page detection.
- Background recognition, progress, process cancellation and atomic result application.
- Recognized line selection through existing edit tools, editable text and geometry,
  undo/redo, invisible searchable text and raster image reconstruction.
- Dependency/language diagnostics and Windows/Linux installation documentation.
- OCR engine, save/edit regression and real Tesseract integration tests.

## 1.0.0

See CHANGES.md for previous implementation history.
