# Rust preview verification

Verified locally on Linux with the pinned Rust toolchain, PDFium chromium/8193
and Tesseract 5.5.0. This record does not substitute for the separate Windows
build, installer and native-window CI jobs.

## Automated acceptance

`cargo test --workspace --all-targets --locked` passes 45 tests:

| Component | Passing tests |
|---|---:|
| Document commands, storage, settings and history | 18 |
| Actual desktop event processing and lifecycle | 8 |
| Layout, wrapping, pagination and rotation | 8 |
| PDF import/export, searchable text and data preservation | 11 |

The optional offscreen graphics test is deliberately separate from the default
suite. It was run successfully with egui-wgpu and llvmpipe to capture the actual
application widgets, including an image context menu opened by pointer events.
These captures are kept with the private verification artifacts.

The application `--self-test` passes. It checks PDFium and OCR discovery, real
editor input, shared undo/redo, image placement, project reload, independently
extracted Russian/Romanian/English PDF text, PDF rendering and two consecutive
editable PDF save/reopen cycles.

## Synthetic regressions

Generated fixtures cover tagged links without signature fields, nested Form
XObjects, image occurrences, landscape sections, generated word spaces and
unmapped glyphs. Searchable text and actual PDF image objects are checked
independently of the editable attachment. Separate checks verify visible space
advances and the character order of fi/fl ligatures.

## Limits of these results

These checks establish continuous editing and preservation for the exercised
content. They do not establish arbitrary PDF reconstruction fidelity, complete
language coverage, OCR accuracy on every scan or performance superiority over
the old implementation. Source vector tables and diagrams are not editable
table/shape objects in this alpha. Their appearance can be absent from a reflow
export; the import report and export review explain this, and the project retains
the original PDF for comparison. Changed page counts are an expected consequence
of this reconstruction and font substitution.

Windows behavior must be assessed from the workflow for the exact branch head:
it builds and stages the app, tests the installed package and launches a real
native window. The Linux offscreen capture is not a Windows-launch result.
