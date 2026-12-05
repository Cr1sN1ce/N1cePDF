# Windows packaging for the Rust preview

Prerequisites: Windows x64, Rust/rustup with the Visual Studio C++ Build Tools,
7-Zip, and Inno Setup 6.3 or newer. The script installs the pinned Rust 1.100.1
toolchain through rustup, uses `Cargo.lock`, verifies downloaded runtime hashes,
and includes English, Russian and Romanian offline OCR.

From the repository root:

```powershell
.\build-rust-windows.ps1
```

Explicit tool locations and portable-only builds are supported:

```powershell
.\build-rust-windows.ps1 -SevenZip 'C:\Program Files\7-Zip\7z.exe' -Iscc 'C:\Program Files (x86)\Inno Setup 6\ISCC.exe'
.\build-rust-windows.ps1 -SkipInstaller
```

Normal builds run locked workspace tests, compile the release executable, and
run the packaged application’s headless self-test. `-SkipTests` skips workspace
tests only; it does not bypass the packaged self-test. A normal local build
does not launch a desktop window or install the resulting application.

## Outputs

For version `2.0.0-alpha.1`:

- `release-rust/N1cePDF-2Preview-2.0.0-alpha.1-win-x64-portable.zip`
- `release-rust/N1cePDF-2Preview-Setup-2.0.0-alpha.1-win-x64.exe`
- `release-rust/SHA256SUMS.txt`
- Verification logs and synthetic documents under `build/rust/logs/`.

The portable ZIP contains a single `N1cePDF-2Preview` folder with `n1cepdf.exe`,
the icon, build metadata, notices, license files, `runtime/pdfium/` and
`runtime/ocr/`. Keep the folder together. There is no Python interpreter.

The installer uses a unique preview application ID and defaults to
`%LOCALAPPDATA%\Programs\N1cePDF-2Preview`. It requests no elevation, makes no
PDF file association, does not start the app automatically, and does not remove
user documents or preferences during uninstall.

## CI acceptance gates

`.github/workflows/rust.yml` builds on `rewrite/rust-v2` pushes and relevant pull
requests. It requires:

1. Formatting and locked workspace tests.
2. The staged executable’s `--self-test`, with developer runtime overrides removed.
3. Installation into an isolated temporary folder, another self-test, and uninstall.
4. A real native window opening the synthetic PDF, responsiveness, and normal exit.

The native window test attempts a screenshot but does not fail solely because
screen capture is unavailable. It only closes the process it started.

Installer verification is opt-in locally (`-VerifyInstaller`) and refuses to run
if the same preview is already installed for the current account. Use a disposable
test account. The workflow publishes build artifacts and logs, **not a GitHub
release**. Packaging scripts passing syntax checks does not establish that a
Windows build or installer has passed; use the corresponding CI result.
