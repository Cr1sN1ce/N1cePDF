# Rust migration progress

Working branch: `migration/rust-2.0` in the original Python project.

## Editor Foundation

Established the Windows baseline with Rust 1.100.1, MSVC and the staged PDFium.
The existing four-crate architecture, editor, format and dependency lock remain in place.

Fixed an export data-loss case. The previous validation checked image IDs across
the layout but did not check that every image belonged to an existing page.
An out-of-range image could be skipped by the painter and retained only in the
editable attachment. The exporter rejects invalid page indexes before writing,
and indexes text and images per page without changing their drawing order.

Next: finish real-file acceptance and address the resulting layout gaps before
claiming Editor Foundation acceptance or starting feature parity.

## Layout Engine — tables

Table cells refer to paragraphs in the same editor model. Imported ruled grids
are checked against text geometry. A rectangular merge extends the top-left
cell; splitting keeps its content there. The shared layout keeps rows or groups
connected by a row span together when they fit, and paginates taller groups at
text line boundaries. Table spans are saved in the project and editable PDF
attachment. Borderless and ambiguous source layouts retain their text and source
review. The PDF export does not reproduce the source accessibility tag tree.

## Consolidated beta

Python checkpoint 23c2cee includes the previously uncommitted tagged editor and project fixes. Integration merge 729dd0e connects its history to Rust cdf20ae. Both codebases remain available for comparison. The Windows build entry point stages the native application and retains the original installer identity.

The native shell now owns document tabs, per-tab editors and history, file selection, Backstage, recent and pinned files, session restoration, licensed Windows font matching, original PDF scrolling and a bounded page cache. Use the matrix for the remaining acceptance gaps, particularly tagged export, forms and PDF page operations. The beta is not a stable parity release.

The packaged table journey opens the 5-page report and 7-page assignment locally and detects 7 and 8 ruled tables. A 100-line cell spans two pages in each document. Workspace testing exercises actual PDFium textures for every original page, tab switching, duplicate-open detection, and retained undo. The report resolves Consolas, Georgia and Segoe UI to system files; the assignment's Liberation families currently fall back to DejaVu. No personal PDF is tracked.

After measuring both native windows, the Windows font catalog was changed to retain face metadata and load eligible font bytes on first use. Glyph coverage is checked at layout and export. The synthetic offscreen Windows GUI regression uses the same DX12 backend as the executable. Row and column edits preserve spanning cells, run through Editor transactions and have an undo regression.

## Physical PDF operations and original-document navigation

Pages operates on the physical source PDF. Its result is saved as a separate PDF and opened in a tab. Rotate appends a validated incremental revision. Insert blank, duplicate, move, delete, extract and insert another PDF modify the page tree without reflow. Unaffected page dictionaries keep their IDs. Index-dependent labels, cross-document catalog merging, signed documents, and references to deleted pages have explicit limitations. A full undo stack for a sequence of physical edits in one tab and multi-range split are outstanding.

Both local documents passed a first-page rotation check. Independent parsing compared references, content and stream bytes for 547 other reachable objects in the tagged report and 37 in the assignment. Four and six unchanged pages respectively rendered pixel-identically. This covers physical rotation; tagged paragraph reflow remains a separate open item.

The original navigation panel reads PDFium outlines and File Info shows document metadata. Synthetic coverage includes nested titles, direct destinations and local GoTo actions. The isolated historical Python suite passed 276 tests with 15 skips. No user data or generated private PDF is included here.

## Source form checkboxes

Pages → Form fields reads the original page widgets in a worker. Changing a supported checkbox saves an incremental copy and opens it in a tab. The engine selects the authored appearance names, updates the field value and every sibling widget, and checks the reopened state. Form actions, read-only fields, XFA, calculation order and unsupported widgets are reported locally. Recovery of AcroForms after paragraph reflow, direct text and choice input, and complex field hierarchies remain open. The packaged self-test checks the visible change in PDFium and the saved value. Reference documents and personal profiles remain outside the repository.
