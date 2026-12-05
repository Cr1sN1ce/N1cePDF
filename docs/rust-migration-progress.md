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
