N1cePDF — Rust edition

Run n1cepdf.exe. Keep the whole folder together, including runtime/ and licenses/.
Python is not required. The default build includes PDFium and offline OCR with
English, Russian and Romanian language packs.

This beta uses the original N1cePDF installer identity. The portable copy can be run without installing.
Save an editable project as .n1pdf; export a PDF for sharing. Keep the original
PDF while checking imported content and review any import warnings.

Diagnostics (PowerShell, from this folder):
  $p = Start-Process .\n1cepdf.exe -ArgumentList '--self-test', '.\self-test' -Wait -PassThru
  $p.ExitCode
  Get-Content .\self-test\self-test.json

The self-test uses synthetic documents in the selected output directory and
does not open a desktop window or change existing PDF documents.

Source and issue reports: https://github.com/Cr1sN1ce/N1cePDF
