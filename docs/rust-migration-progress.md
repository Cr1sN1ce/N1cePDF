# Rust migration progress

Working branch: `feature/rust-full-migration`, based on `e64c0f7`.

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
