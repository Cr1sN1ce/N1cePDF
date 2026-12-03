from pathlib import Path
import shutil
import sys
import pytest

from n1cepdf import runtime
from n1cepdf.core.ocr import Tesseract


def test_bundled_engine_uses_own_models_without_path(tmp_path, monkeypatch):
    bundle = tmp_path / 'bundle with spaces'
    executable = bundle / 'tesseract' / 'tesseract.exe'
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(runtime, 'resource_path', lambda relative: bundle / relative)
    monkeypatch.delenv('N1CEPDF_TESSERACT', raising=False)
    monkeypatch.setenv('PATH', '')
    monkeypatch.setenv('TESSDATA_PREFIX', 'wrong external models')
    engine = Tesseract()
    assert Path(engine.executable) == executable
    assert engine.environment['TESSDATA_PREFIX'] == 'tessdata'
    assert engine.directory == str(executable.parent)


def test_explicit_engine_override_is_preserved(monkeypatch):
    monkeypatch.setenv('TESSDATA_PREFIX', 'custom models')
    engine = Tesseract('custom-tesseract.exe')
    assert engine.executable == 'custom-tesseract.exe'
    assert engine.environment['TESSDATA_PREFIX'] == 'custom models'


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows bundled OCR regression')
def test_real_bundled_ocr_from_unicode_install_directory(tmp_path, monkeypatch):
    from n1cepdf.selftest import Report, run_ocr_check
    source = Path(__file__).resolve().parents[2] / 'vendor/tesseract'
    if not (source / 'tesseract.exe').is_file():
        pytest.skip('Bundled OCR files not prepared')
    bundle = tmp_path / '\u0442\u0435\u0441\u0442 \u021aar\u0103 (OCR)'
    shutil.copytree(source, bundle / 'tesseract')
    monkeypatch.setattr(runtime, 'resource_path', lambda relative: bundle / relative)
    monkeypatch.delenv('N1CEPDF_TESSERACT', raising=False)
    monkeypatch.setenv('TESSDATA_PREFIX', 'invalid external models')
    report = Report()
    run_ocr_check(report)
    assert report.ok, report.steps
