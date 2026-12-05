# Windows packaging for the Rust beta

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

For version `2.0.0-beta.1`:

- `release-rust/N1cePDF-2.0.0-beta.1-win-x64-portable.zip`
- `release-rust/N1cePDF-Setup-2.0.0-beta.1-win-x64.exe`
- `release-rust/SHA256SUMS.txt`
- Verification logs and synthetic documents under `build/rust/logs/`.

The portable ZIP contains a single `N1cePDF` folder with `n1cepdf.exe`,
the icon, build metadata, notices, license files, `runtime/pdfium/` and
`runtime/ocr/`. Keep the folder together. There is no Python interpreter.

The installer reuses the original N1cePDF AppId, directory selection, optional PDF association and shortcut identity. Existing preferences and user files remain in place. Verify installation and upgrades only in a disposable Windows account or VM.

## CI acceptance gates

`.github/workflows/rust.yml` builds on `migration/rust-2.0` pushes and relevant pull
requests. It requires:

1. Formatting and locked workspace tests.
2. The staged executable’s `--self-test`, with developer runtime overrides removed.
3. Installation into an isolated temporary folder, another self-test, and uninstall.
4. A real native window opening the synthetic PDF, responsiveness, and normal exit.

The native window test attempts a screenshot but does not fail solely because
screen capture is unavailable. It only closes the process it started.

Installer verification is opt-in locally (`-VerifyInstaller`) and refuses to run
if N1cePDF is already installed for the current account. Use a disposable
test account. The workflow publishes build artifacts and logs, **not a GitHub
release**. Packaging scripts passing syntax checks does not establish that a
Windows build or installer has passed; use the corresponding CI result.

## Verify an upgrade from 1.2.1

In a disposable Windows user account or VM with neither N1cePDF nor its preferences installed, run:

```powershell
.\packaging\rust\test-installer.ps1 -PreviousInstaller .\release\N1cePDF-Setup-1.2.1.exe -Installer .\release-rust\N1cePDF-Setup-2.0.0-beta.1-win-x64.exe -LogDirectory .\build\rust\logs\upgrade
```

The test installs the original package into a unique temporary directory and runs the beta without a directory override. It checks the original uninstall key, previous path, version change, project and preference sentinels, installed executable, and uninstall. The test account can be discarded afterward.
