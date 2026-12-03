# Third-party notices (1.1.0 — complete before public redistribution)

N1cePDF's Windows build bundles the components below. The build copies the licence files found in each package's
installed metadata to `licenses/<package>/` inside the application folder (`_internal\licenses`). Licence
identifiers are from upstream metadata and should be re-verified at release time.

| Component | Use | Licence (upstream) | Notes |
|---|---|---|---|
| Python runtime | interpreter | PSF License | bundled by PyInstaller |
| PySide6 / Qt for Python (Qt 6, shiboken6) | user interface | LGPL-3.0 (or GPL / commercial) | Dynamically linked; the onedir build keeps Qt as separate replaceable DLLs. Licence texts: `licenses/PySide6*`. |
| pypdfium2 / PDFium | rendering, text, search | Apache-2.0 / BSD-3-Clause and third-party terms | Supplemental texts from the pypdfium2 5.15.2 source archive are included in `licenses/pypdfium2`. |
| pikepdf (+ bundled qpdf) | PDF structure, saving | MPL-2.0 (pikepdf), Apache-2.0 (qpdf) | licence file bundled |
| ReportLab | new text/vector content | BSD-3-Clause | licence file bundled |
| DejaVu Fonts 2.37 | offline Unicode fonts for editing and OCR | Bitstream Vera and DejaVu terms | Sans, Serif and Sans Mono, with licence in `assets/fonts/LICENSE-DejaVu.txt` |
| Pillow | images | HPND | licence file bundled |
| lxml | XMP metadata (pikepdf dependency) | BSD-3-Clause | licence files bundled |
| packaging | pikepdf dependency | Apache-2.0 / BSD-2-Clause | licence files bundled |
| PyInstaller bootloader | build tool output | GPL-2.0 with bootloader exception | the exception allows distributing the built application under its own terms |
| Inno Setup | installer | Inno Setup License | build tool only |

Excluded by design: PyMuPDF/MuPDF (AGPL), Ghostscript (AGPL). OCRmyPDF is not used.

Windows builds include Tesseract 5.5.0.20241111 and its native dependencies from
https://github.com/tesseract-ocr/tesseract/releases/tag/5.5.0, plus English, Russian
and Romanian models from https://github.com/tesseract-ocr/tessdata_fast/tree/4.1.0.
Tesseract and the models use Apache-2.0; their licence texts are in `tesseract/LICENSE`
and `tesseract/tessdata/LICENSE`. Native dependencies retain their upstream terms
(including LGPL libraries); dependency-specific licence/source-offer completeness
must be audited before public redistribution. No separate Tesseract install is required.

Visual font matching and reconstruction use NumPy and opencv-python-headless. Include their
installed distribution licence texts when packaging; PyInstaller licence collection includes both.
