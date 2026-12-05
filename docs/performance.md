# Performance

The initial Windows debug suite ran the eight layout tests in 3.12 seconds and
the eleven PDF tests in 0.41 seconds. With the export fix the same layout tests
ran in 3.13 seconds and twelve PDF tests in 0.40 seconds. These are test-run
observations, unsuitable for a performance comparison with Python.

For release comparisons, use the same input and workload, separate first launch
from warm runs, and record startup, import, layout, save, export and peak
working set. Keep per-file results private.

One Windows debug real-file exercise recorded import times of 136 and 192 ms,
first layout times of 52 and 167 ms, and first exports of 774 and 1,549 ms on
5- and 7-page sources respectively. Export measurements include verification.
The sample is a starting point for repeatable benchmarks and has no matched
Python measurement.
