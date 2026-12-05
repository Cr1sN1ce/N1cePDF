# Rust migration matrix

Python reference: `e8e084b`. Rust baseline: `e64c0f7`.

| Feature | Python implementation | Rust implementation and entry | Undo / save / reopen | Automated coverage | Status |
|---|---|---|---|---|---|
| Continuous text | `structured_text`, `document_editor` | `Editor` and a single `RichEdit` on the document canvas | Yes / project and editable PDF / yes | Cross-paragraph input, history, repeat export | Verified |
| Nested PDF text and images | `text_inventory`, `nested_text` | `n1ce-pdf/import`, Open PDF and Import Review | Once imported / yes / yes | Nested Form fixture | Verified |
| PDF export | `writer`, `file_manager` | `n1ce-pdf/export`, Export PDF | Document history / atomic / attachment verification | Content comparison and invalid page regression | Verified |
| Image placement | `flow_image`, `image_anchors` | Image atoms and exclusion ranges, image context menu | Yes / yes / yes | Shared history and layout tests | Partially implemented |
| Links | `flow_annotations` | Imported URI ranges and exported annotations | Range edits / supported URIs / yes | Ordinary and tagged link fixtures | Partially implemented |
| Tables | `structured_text`, tagged table reflow | Ruled-grid import, Insert → Table, shared layout and editable PDF export | Yes / project + PDF / yes | Merged cells and tall row PDF round trip | Partially implemented |
| Forms | Form controller | Source comparison and import review | — | Fixtures detect omitted content | Not implemented |
| OCR | `n1cepdf/ocr` | Local Tesseract via Open PDF import | Editable output / yes / yes | TSV fixture and bundled runtime smoke | Partially implemented |
| Local preferences | `n1cepdf/services` and UI | Core settings and desktop settings dialog | — / persisted / yes | Profile persistence test | Partially implemented |
