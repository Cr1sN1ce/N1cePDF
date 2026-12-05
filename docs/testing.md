# Testing

Run the locked workspace test suite with native PDFium available. See
[preview verification](verification.md) for fixture coverage and graphical checks.

Windows baseline: 45 passed, one optional graphical capture ignored. With the
export fix: 46 passed, one optional graphical capture ignored. The new
regression verifies an out-of-range image does not overwrite a saved file.

Use the existing `exercise_document` example for real-file acceptance. Keep
input PDFs, edited copies, logs with filenames and screenshots outside version
control. Verify input checksums before and after the run.

## First real-file exercise

Both input PDFs completed the existing edit, image placement, undo/redo,
project reload and two exports. Searchable text and visible image occurrences
were checked independently. Source SHA-256 values matched after the exercise.
The two inputs had 5 and 7 pages and reflowed to 6 and 11 pages respectively.
This is a backend exercise. It does not certify reconstructed tables, native
window interaction on both files or full feature parity.
