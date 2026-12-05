# Architecture

See [Rust architecture](rust-architecture.md) for the four-crate design and
[legacy architecture](legacy-python/architecture.md) for the prior runtime.

The exporter consumes one shared layout plan. Its page indexes must form a
zero-based sequence, and every text run and image occurrence must belong to
one of those pages. Page buckets preserve the original element order and avoid
scanning all elements for every page. Validation precedes PDF generation and
atomic replacement.
