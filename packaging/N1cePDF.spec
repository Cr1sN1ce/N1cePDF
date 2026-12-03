# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller specification for N1cePDF (onedir, windowed, no console, UPX off).

Build (from the project root, inside the build virtual environment):
    python -m PyInstaller packaging/N1cePDF.spec --noconfirm --clean --distpath dist --workpath build/pyinstaller

Output: dist/N1cePDF/N1cePDF.exe + dist/N1cePDF/_internal/ (bundled Python, Qt, PDFium, qpdf, ...).
onedir (not onefile) is deliberate: faster start-up (no temp extraction), fewer antivirus false positives,
and Qt/LGPL libraries stay separate, replaceable files.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

HERE = Path(SPECPATH).resolve()          # noqa: F821  (SPECPATH is injected by PyInstaller)
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from spec_helpers import license_datas, sibling_libs  # noqa: E402

IS_WIN = sys.platform == "win32"

# --- third-party packages that carry native libraries or data PyInstaller must not miss -------------
datas, binaries, hiddenimports = [], [], []
for pkg in ("pikepdf", "pypdfium2", "pypdfium2_raw", "cv2", "numpy"):          # qpdf / PDFium binaries + version data
    d, b, h = collect_all(pkg, include_py_files=False,
                          filter_submodules=lambda name: '.tests' not in name and '.testing' not in name and name != 'pikepdf.pdfa',
                          exclude_datas=['**/tests/**', '**/testing/**'])
    datas += d
    binaries += b
    hiddenimports += h
datas += collect_data_files("reportlab")                        # ReportLab's own font/data files
hiddenimports += collect_submodules("n1cepdf")                  # includes lazily imported modules
hiddenimports += ["lxml.etree", "lxml._elementpath", "PySide6.QtSvg"]

binaries += sibling_libs(["pikepdf", "Pillow", "numpy", "opencv-python-headless"])                 # pikepdf.libs / pillow.libs next to the package

# --- application resources (read at run time through n1cepdf.runtime.resource_path) -----------------
datas += [(str(ROOT / "assets" / "n1cepdf.png"), "assets"),
          (str(ROOT / "assets" / "n1cepdf.ico"), "assets"),
          (str(ROOT / "assets" / "fonts"), "assets/fonts")]

# Fail closed: Windows releases must work offline in all three supported languages.
if IS_WIN:
    ocr = ROOT / "vendor" / "tesseract"
    for relative in ("tesseract.exe", "tessdata/eng.traineddata",
                     "tessdata/rus.traineddata", "tessdata/ron.traineddata"):
        if not (ocr / relative).is_file():
            raise SystemExit(f"Missing bundled OCR component: {ocr / relative}")
    for file in ocr.rglob("*"):
        if file.is_file():
            destination = str(Path("tesseract") / file.relative_to(ocr).parent)
            if file.suffix.lower() in (".exe", ".dll"):
                binaries.append((str(file), destination))
            else:
                datas.append((str(file), destination))

# --- licence texts of everything we ship (LGPL/MPL/BSD notices travel with the binaries) ------------
lic_datas, lic_problems = license_datas(
    ["PySide6", "PySide6_Essentials", "PySide6_Addons", "shiboken6", "pypdfium2", "pikepdf", "reportlab",
     "Pillow", "lxml", "packaging", "numpy", "opencv-python-headless"])
datas += lic_datas
for msg in lic_problems:
    if not (msg.startswith('pypdfium2 ') and (ROOT / 'vendor/licenses/pypdfium2').is_dir()):
        print(f"N1cePDF.spec WARNING (licences): {msg}")
if (ROOT / 'vendor/licenses').is_dir():
    datas += [(str(ROOT / 'vendor/licenses'), 'licenses')]
python_license = Path(sys.base_prefix) / 'LICENSE.txt'
if python_license.is_file():
    datas += [(str(python_license), 'licenses/Python')]

# Qt modules the application never imports (it uses QtCore/QtGui/QtWidgets/QtSvg only). Excluding them
# keeps their large DLLs out of the installer.
EXCLUDES = ["tkinter", "pytest", "pytestqt", "_pytest", "IPython", "matplotlib"] + [
    "PySide6." + m for m in (
        "QtWebEngineCore", "QtWebEngineWidgets", "QtWebEngineQuick", "QtWebChannel", "QtWebSockets", "QtWebView",
        "Qt3DCore", "Qt3DRender", "Qt3DInput", "Qt3DLogic", "Qt3DAnimation", "Qt3DExtras",
        "QtQuick", "QtQuickWidgets", "QtQuick3D", "QtQuickControls2", "QtQml", "QtMultimedia", "QtMultimediaWidgets",
        "QtCharts", "QtDataVisualization", "QtGraphs", "QtBluetooth", "QtNfc", "QtPositioning", "QtLocation",
        "QtSensors", "QtSerialPort", "QtSerialBus", "QtPdf", "QtPdfWidgets", "QtDesigner", "QtHelp",
        "QtSql", "QtRemoteObjects", "QtScxml", "QtStateMachine", "QtTextToSpeech", "QtSpatialAudio",
        "QtNetworkAuth", "QtHttpServer", "QtTest")]

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe_kwargs = {}
if IS_WIN:                                                       # icon / version resource are Windows-only
    exe_kwargs["icon"] = str(ROOT / "assets" / "n1cepdf.ico")
    exe_kwargs["version"] = str(HERE / "version_info.txt")

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,       # onedir
    name="N1cePDF",
    debug=False,
    strip=False,
    upx=False,                   # UPX corrupts some Qt DLLs and raises antivirus false positives
    console=False,               # GUI subsystem: no terminal window
    disable_windowed_traceback=False,
    **exe_kwargs,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="N1cePDF")
