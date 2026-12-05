"""Packaged-build smoke test:  ``N1cePDF.exe --self-test [result.json]``.

Runs real work inside the *installed* application — the same bundled Python, PDFium, qpdf, ReportLab,
Pillow and Qt plugins an end user gets — and writes a JSON report. The exit code is 0 only if every
step passed. A windowed build has no console, so the JSON file is the primary output.

Steps: dependency versions · create a PDF in a Unicode + spaces path · open and render it (PDFium) ·
add text/shape/image/comment · undo + redo · save · re-open and verify persisted content (pikepdf + PDFium) ·
(optional) start the real Qt main window, open the file through the GUI and shut down cleanly.
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

UNICODE_TEXT = "Привет мир Țară și România ăâîșț"   # Cyrillic + Romanian diacritics
ASCII_TEXT = "Hello offline world"


class Report:
    def __init__(self) -> None:
        self.steps: list[dict] = []

    def run(self, name: str, fn) -> bool:
        t0 = time.perf_counter()
        try:
            detail = fn()
            self.steps.append({"step": name, "ok": True, "detail": detail or "",
                               "seconds": round(time.perf_counter() - t0, 3)})
            return True
        except Exception as e:  # noqa: BLE001 - the report must carry every failure
            self.steps.append({"step": name, "ok": False, "detail": f"{type(e).__name__}: {e}",
                               "traceback": traceback.format_exc(limit=6),
                               "seconds": round(time.perf_counter() - t0, 3)})
            return False

    @property
    def ok(self) -> bool:
        return bool(self.steps) and all(s["ok"] for s in self.steps)

    def as_dict(self) -> dict:
        from . import __version__
        from .runtime import is_frozen
        return {"app": "N1cePDF", "version": __version__, "frozen": is_frozen(),
                "python": sys.version.split()[0], "platform": sys.platform, "ok": self.ok, "steps": self.steps}


def _png() -> bytes:
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGBA", (30, 30), (0, 0, 255, 128)).save(b, "PNG")
    return b.getvalue()


def _make_source_pdf(path: Path) -> None:
    from reportlab.pdfgen import canvas
    c = canvas.Canvas(str(path))
    for n in range(3):
        c.setFont("Helvetica", 18)
        c.drawString(72, 700, f"smoke page {n + 1}")
        c.showPage()
    c.save()


def run_core_checks(work: Path, rep: Report) -> None:
    """Qt-free checks (also executed by the unit tests)."""
    folder = work / "Тест документ Țară (1)"          # Cyrillic + Romanian + spaces + parentheses
    folder.mkdir(parents=True, exist_ok=True)
    src = folder / "исходный файл №1.pdf"
    out = folder / "сохранено – copie.pdf"
    state: dict = {}

    def versions():
        import pikepdf
        import PIL
        import pypdfium2 as pdfium
        import reportlab
        return {"pikepdf": pikepdf.__version__, "qpdf": pikepdf.__libqpdf_version__,
                "pypdfium2": getattr(pdfium, "PYPDFIUM_INFO", None) and str(pdfium.PYPDFIUM_INFO) or "ok",
                "reportlab": reportlab.Version, "Pillow": PIL.__version__}

    def create():
        _make_source_pdf(src)
        assert src.stat().st_size > 0

    def open_render():
        from .core.document import PdfDocument
        from .core.renderer import PageRenderer
        doc = PdfDocument.open(src)
        state["doc"] = doc
        r = PageRenderer(doc.snapshot_bytes())
        try:
            page = r.render_sync(0, 1.0)
            assert doc.page_count == 3
            assert "smoke page 1" in r.page_text(0)
            return f"{doc.page_count} pages, page 1 rendered, text extracted"
        finally:
            r.close()

    def edit():
        from .edit.objects import Comment, ImageBox, Shape, TextBox
        from .edit.session import EditSession
        doc = state["doc"]
        s = EditSession(doc)
        state["session"] = s
        key = doc.page_key(0)
        face, _warn, _note = s.catalog.resolve("Arial", False, False, UNICODE_TEXT)
        covered = face is not None and not _warn
        state["text"] = UNICODE_TEXT if covered else ASCII_TEXT
        family = face.family if face is not None else "Helvetica"
        s.add_object(TextBox(key, 72, 500, 420, 540, state["text"], family, 14))
        s.add_object(Shape(key, "rect", 200, 300, 300, 400, fill=(0, 1, 0)))
        s.add_object(ImageBox(key, 72, 300, 172, 400, _png()))
        s.add_object(Comment(key, 400, 700, "note"))
        assert len(s.layer.all()) == 4 and doc.modified
        return ("Cyrillic/Romanian text" if covered else "ASCII text (no covering font installed — reported, not hidden)")

    def undo_redo():
        s = state["session"]
        assert s.undo() and len(s.layer.all()) == 3
        assert s.undo() and s.undo() and s.undo() and len(s.layer.all()) == 0
        assert s.redo() and s.redo() and s.redo() and s.redo() and len(s.layer.all()) == 4

    def save():
        from .core.file_manager import save_atomic
        save_atomic(state["doc"], out, session=state["session"])
        assert out.is_file() and out.stat().st_size > 0
        state["session"].mark_saved()
        assert not state["doc"].modified

    def reopen():
        import pikepdf
        import pypdfium2 as pdfium
        from .core.document import PdfDocument
        d2 = PdfDocument.open(out)
        try:
            assert d2.page_count == 3
        finally:
            d2.pdf.close()
        pd = pdfium.PdfDocument(out.read_bytes())
        try:
            text = pd[0].get_textpage().get_text_range()
        finally:
            pd.close()
        assert state["text"] in text and "smoke page 1" in text, "edited and original text must both persist"
        with pikepdf.open(out) as pdf:
            assert len(pdf.pages[0].Annots) == 1
        return f"re-opened {out.name}; text + annotation persisted"

    def release():
        state["doc"].pdf.close()

    for name, fn in (("dependency versions", versions), ("create PDF in unicode path", create),
                     ("open + render with PDFium", open_render), ("add text/shape/image/comment", edit),
                     ("undo and redo", undo_redo), ("save atomically", save),
                     ("re-open and verify persistence", reopen), ("release document", release)):
        if not rep.run(name, fn):
            break
    state["out"] = out


def run_gui_check(work: Path, rep: Report) -> None:
    """Exercise File Home with the platform's Qt plugin and bundled PDFium."""
    def gui():
        from PySide6.QtWidgets import QApplication, QFileDialog
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow, app_icon
        from .ui.theme import apply_theme

        sources = [work / name for name in ("gui smoke.pdf", "second document.pdf")]
        for source in sources:
            _make_source_pdf(source)
        app = QApplication.instance() or QApplication(["N1cePDF"])
        assert not app_icon().isNull(), "bundled assets/n1cepdf.png was not found"
        apply_theme(app, "dark")
        recent = RecentFiles(work / "recent.json")
        for source in sources:
            recent.add(source)
        win = MainWindow(recent=recent)

        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                time.sleep(.02)
            raise AssertionError(message)

        try:
            win.show()
            home = win.welcome
            assert win.stack.currentWidget() is home
            assert home.recent_list.count() == len(sources)
            assert {home.recent_list.item(i).text() for i in range(len(sources))} == {p.name for p in sources}
            placeholder = home._placeholder.cacheKey()
            wait_for(lambda: all(home.recent_list.item(i).icon().cacheKey() != placeholder
                                 for i in range(len(sources))),
                     "recent PDFs did not get page thumbnails")
            picker_calls = []
            original_picker = QFileDialog.getOpenFileNames

            def choose(*args):
                picker_calls.append(args)
                return [str(path) for path in sources], ""

            # Supply the selection the Windows picker would return and use the
            # real button, open action, background workers and document tabs.
            QFileDialog.getOpenFileNames = staticmethod(choose)
            try:
                home.open_button.click()
            finally:
                QFileDialog.getOpenFileNames = original_picker
            assert len(picker_calls) == 1, "the Open PDFs button did not call the multi-file picker"
            wait_for(lambda: win.tabs.count() == len(sources), "selected PDFs did not both open")
            tabs = [win.tabs.widget(i) for i in range(win.tabs.count())]
            assert {tab.doc.path for tab in tabs} == set(sources)
            wait_for(lambda: all(not tab.view._pix[0].pixmap().isNull() for tab in tabs),
                     "both opened PDFs did not render")
            return f"Qt '{app.platformName()}': rendered two recent previews and opened both selected PDFs"
        finally:
            win.force_close_all()
            win.runner.shutdown()
            win.close()
    rep.run("File Home GUI: recent previews and multi-file opening", gui)


def run_reflow_gui_check(work: Path, rep: Report) -> None:
    def reflow():
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication, QLabel
        import pikepdf
        from PIL import Image
        from .edit.objects import Comment
        from .edit.writer import apply_layer
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow

        path = work / "reflow.pdf"
        pdf = Canvas(str(path), pagesize=(360, 480))
        pdf.setFont("Helvetica", 12)
        pdf.drawString(35, 400, "First line of the paragraph")
        pdf.drawString(35, 385, "second line")
        pdf.drawString(35, 330, "Next paragraph")
        pdf.linkURL("https://example.test/reflow", (35, 328, 125, 343))
        pdf.setFillColorRGB(1, 0, 0)
        pdf.rect(50, 260, 60, 8, stroke=0, fill=1)
        with Image.new("RGB", (12, 12), "blue") as image:
            pdf.drawImage(ImageReader(image), 125, 260, 32, 26)
        pdf.showPage()
        pdf.setPageSize((370, 490))
        pdf.drawString(35, 430, "Original second page")
        pdf.save()
        with pikepdf.open(io.BytesIO(path.read_bytes())) as fixture:
            first = fixture.pages[0]
            apply_layer(fixture, {0: [Comment(first.obj.objgen, 184, 300, "Review note", color=(0, 1, 0))]})
            fixture.save(path)
        app = QApplication.instance() or QApplication(["N1cePDF"])
        win = MainWindow(recent=RecentFiles(work / "reflow-recent.json"))
        win.resize(1000, 760)

        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                time.sleep(.02)
            raise AssertionError(message)

        def red_at(flow, y):
            image = flow.preview.pixmap().toImage()
            color = image.pixelColor(round(80 * image.width() / 360), round((480 - y) * image.height() / 480))
            return color.red() > 200 and color.green() < 50 and color.blue() < 50

        try:
            win.show()
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "reflow fixture did not open")
            tab = win.cur()
            tab.view.set_zoom(.75)
            tab.view.go_to_page(0)
            wait_for(lambda: tab.controller.overlay.transform(0) is not None
                     and not tab.view._pix[0].pixmap().isNull(), "reflow fixture did not render")
            win.act["tool_flow_text"].trigger()
            x, y = tab.controller.overlay.transform(0).to_px(61, 403)
            pos = tab.view.mapFromScene(tab.view.page_item(0).mapToScene(QPointF(x, y)))
            viewport = tab.view.viewport()
            button = Qt.MouseButton.LeftButton
            mods = Qt.KeyboardModifier.NoModifier
            assert viewport.rect().contains(pos), "the paragraph click is outside the viewport"
            for kind, buttons in ((QEvent.Type.MouseButtonPress, button),
                                  (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                event = QMouseEvent(kind, QPointF(pos), QPointF(viewport.mapToGlobal(pos)), button, buttons, mods)
                QApplication.sendEvent(viewport, event)
            wait_for(lambda: tab.controller.flow is not None, "click did not open an inline paragraph editor")
            flow = tab.controller.flow
            assert flow.editor.isVisible() and flow.editor.hasFocus()
            assert 0 < flow.editor.textCursor().position() < len(flow.editor.toPlainText())
            wait_for(lambda: not flow.preview.pixmap().isNull(), "initial page preview did not render")
            assert red_at(flow, 264) and not red_at(flow, 249)

            def key(code, text="", modifiers=mods):
                QApplication.sendEvent(flow.editor, QKeyEvent(QEvent.Type.KeyPress, code, modifiers, text))

            key(Qt.Key.Key_End, modifiers=Qt.KeyboardModifier.ControlModifier)
            for line in ("A new line", "Typed on the page"):
                key(Qt.Key.Key_Return, "\r")
                for char in line:
                    key(ord(char.upper()), char)
            assert flow.editor.toPlainText().endswith("A new line\nTyped on the page")
            wait_for(lambda: red_at(flow, 249) and not red_at(flow, 264),
                     "the shape did not move down in the live preview")
            for number in range(26):
                key(Qt.Key.Key_Return, "\r")
                for char in f"Continuation line {number:02d}":
                    key(ord(char.upper()), char)

            observed = []

            def continuation_has_content():
                panel = flow.continuations.widget()
                if not flow.continuations.isVisible() or panel is None:
                    return False
                for label in panel.findChildren(QLabel):
                    if label.pixmap().isNull():
                        continue
                    image = label.pixmap().toImage()
                    red = blue = ink = green = link = False
                    for y in range(image.height()):
                        for x in range(image.width()):
                            c = image.pixelColor(x, y)
                            red |= c.red() > 200 and c.green() < 40 and c.blue() < 40
                            blue |= c.blue() > 200 and c.red() < 40 and c.green() < 40
                            green |= c.green() > 180 and c.red() < 95 and c.blue() < 95
                            link |= 45 < c.green() < 170 and c.blue() > c.green() + 65 and c.blue() > c.red() + 85
                            ink |= max(c.red(), c.green(), c.blue()) < 240
                        if red and blue and ink and green and link:
                            return True
                    observed[:] = [(red, blue, ink, green, link)]
                return False

            try:
                wait_for(continuation_has_content, "text, graphics, link and comment did not appear in the continuation preview")
            except AssertionError as exc:
                raise AssertionError(f"{exc}: {observed}, {win.statusBar().currentMessage()}") from exc
            assert not red_at(flow, 249)
            assert tab.doc.page_count == 2 and not tab.doc.modified, "draft preview must leave the original document intact"
            tab.overwrite_confirmed = True  # this fixture is owned by the smoke test
            win.act["save"].trigger()
            wait_for(lambda: tab.controller.flow is None and not tab.doc.modified
                     and not tab.busy and not tab.reloading, "the reflowed PDF did not save")
            assert win.close_tab(win.tabs.indexOf(tab))
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "the reflowed PDF did not reopen")
            tab = win.cur()
            assert tab.doc.page_count == 3
            for page, kind in ((0, "path"), (0, "image")):
                assert not any(obj.kind == kind for obj in tab.session.inspect_page(page).objects)
            continuation = tab.session.inspect_page(1)
            text = {run.text.strip() for run in continuation.runs}
            assert {"Continuation line 25", "Next paragraph"} <= text
            for kind in ("path", "image"):
                assert sum(obj.kind == kind for obj in continuation.objects) == 1
            assert "Original second page" in {run.text.strip() for run in tab.session.inspect_page(2).runs}
            assert not len(tab.doc.pdf.pages[0].obj.get("/Annots", ()))
            annots = {str(item.Subtype): item for item in tab.doc.pdf.pages[1].obj.Annots}
            assert str(annots["/Link"].A.URI) == "https://example.test/reflow"
            assert str(annots["/Text"].Contents) == "Review note"
            assert all(item.P.objgen == tab.doc.pdf.pages[1].obj.objgen for item in annots.values())
            return "Verified link outline and comment in the live continuation and preserved URI, comment and page ownership after reopening"
        finally:
            win.force_close_all()
            win.runner.shutdown()
            win.close()

    rep.run("Reflow GUI: typing, live page continuation, save and reopen", reflow)


def run_advanced_reflow_check(work: Path, rep: Report) -> None:
    import pikepdf
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtWidgets import QApplication
    from reportlab.pdfbase.pdfmetrics import stringWidth
    from reportlab.pdfgen.canvas import Canvas
    from .edit.objects import Markup
    from .edit.writer import apply_layer
    from .services.recent import RecentFiles
    from .ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["N1cePDF"])

    def wait_for(predicate, message):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            app.processEvents()
            if predicate():
                return
            time.sleep(.02)
        raise AssertionError(message)

    def edit(path, value, check):
        win = MainWindow(recent=RecentFiles(work / "advanced-recent.json"))
        win.resize(1000, 760)
        try:
            win.show()
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "fixture did not open")
            tab = win.cur()
            tab.view.set_zoom(.75)
            tab.view.go_to_page(0)
            wait_for(lambda: not tab.view._pix[0].pixmap().isNull(), "fixture did not render")
            win.act["tool_flow_text"].trigger()
            x, y = tab.controller.overlay.transform(0).to_px(61, 403)
            pos = tab.view.mapFromScene(tab.view.page_item(0).mapToScene(QPointF(x, y)))
            viewport = tab.view.viewport()
            button = Qt.MouseButton.LeftButton
            assert viewport.rect().contains(pos)
            for kind, buttons in ((QEvent.Type.MouseButtonPress, button),
                                  (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                event = QMouseEvent(kind, QPointF(pos), QPointF(viewport.mapToGlobal(pos)), button, buttons,
                                    Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(viewport, event)
            wait_for(lambda: tab.controller.flow is not None, "inline reflow editor did not open")
            tab.controller.flow.editor.setPlainText(value)
            wait_for(lambda: tab.controller.flow.continuations.isVisible(), "continuation did not appear in the preview")
            keys = tab.doc.page_keys()
            tab.overwrite_confirmed = True
            win.act["save"].trigger()
            wait_for(lambda: tab.controller.flow is None and not tab.doc.modified
                     and not tab.busy and not tab.reloading, "advanced reflow did not save")
            current_keys = tab.doc.page_keys()
            assert win.close_tab(win.tabs.indexOf(tab))
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "saved reflow did not reopen")
            return check(win.cur(), keys, current_keys)
        finally:
            win.force_close_all()
            win.runner.shutdown()
            win.close()

    def cascade():
        path = work / "cascade.pdf"
        c = Canvas(str(path), pagesize=(360, 480))
        c.drawString(35, 400, "Paragraph for reflow")
        c.drawString(35, 330, "Below first paragraph")
        c.showPage()
        for n in range(18):
            c.drawString(35, 435 - n * 24, f"Second page row {n:02d}")
        c.showPage()
        c.drawString(35, 430, "Third page remains editable")
        c.save()

        def check(tab, original, saved):
            assert original == saved and tab.doc.page_count == 3
            second = {r.text.strip(): r.baseline[1] for r in tab.session.inspect_page(1).runs}
            third = {r.text.strip(): r.baseline[1] for r in tab.session.inspect_page(2).runs}
            assert second["Inserted line 34"] > second["Second page row 00"]
            assert third["Second page row 17"] > third["Third page remains editable"]
            return "Reused both following pages and reopened the three-page PDF"

        return edit(path, "\n".join(f"Inserted line {n:02d}" for n in range(35)), check)

    def anchors():
        path = work / "anchors.pdf"
        c = Canvas(str(path), pagesize=(360, 480))
        c.drawString(35, 400, "Read this linked phrase now.")
        l = 36 + stringWidth("Read this ", "Helvetica", 12)
        r = l + stringWidth("linked phrase", "Helvetica", 12) - 2
        rect = (l, 398, r, 410)
        c.linkURL("https://example.test/anchor", rect)
        c.save()
        with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
            key = pdf.pages[0].obj.objgen
            apply_layer(pdf, {0: [Markup(key, "highlight", (rect,))]})
            pdf.save(path)

        def check(tab, _original, _saved):
            assert tab.doc.page_count == 2
            for page in tab.doc.pdf.pages:
                annots = {str(a.Subtype): a for a in page.obj.Annots}
                assert set(annots) == {"/Link", "/Highlight"}
                assert str(annots["/Link"].A.URI) == "https://example.test/anchor"
                assert len(annots["/Highlight"].QuadPoints) == 8 and "/AP" in annots["/Highlight"]
            return "The split phrase kept its link and highlight on both pages"

        return edit(path, "Inserted text\n" * 26 + "Read this linked\nphrase now.\nTrailing line", check)

    def controls():
        from pikepdf.form import Form
        path = work / "controls.pdf"
        c = Canvas(str(path), pagesize=(360, 480))
        c.drawString(35, 400, "First line of the paragraph")
        c.drawString(35, 385, "second line")
        c.drawString(35, 330, "Next paragraph")
        c.acroForm.checkbox(name="approved", x=45, y=295, checked=True)
        c.acroForm.choice(name="category", x=85, y=275, options=["One", "Two"], value="Two")
        c.acroForm.textfield(name="shared", x=45, y=220, value="Shared value")
        c.showPage()
        c.drawString(35, 430, "Second page stays")
        c.save()
        with pikepdf.open(io.BytesIO(path.read_bytes())) as pdf:
            first, second = pdf.pages[0], pdf.pages[1]
            widget = first.obj.Annots[-1]
            child = pdf.make_indirect(pikepdf.Dictionary(widget))
            child.P = second.obj
            root = pdf.make_indirect(pikepdf.Dictionary(Kids=[widget, child]))
            for key in ("/FT", "/T", "/V", "/DV", "/DA", "/Ff"):
                if key in widget:
                    root[key] = widget[key]
                    del widget[key]
                    del child[key]
            widget.Parent = child.Parent = root
            pdf.Root.AcroForm.Fields[-1] = root
            second.obj.Annots = pikepdf.Array([child])
            pdf.save(path)

        def check(tab, _original, _saved):
            assert tab.doc.page_count == 3
            filled = work / "filled-after-reflow.pdf"
            with pikepdf.open(path) as pdf:
                form = Form(pdf)
                assert form["approved"].checked and str(form["category"].value) == "Two"
                form["approved"].checked = False
                form["category"].value = "One"
                form["shared"].value = "Both widgets"
                pdf.save(filled)
            with pikepdf.open(filled) as pdf:
                form = Form(pdf)
                assert not form["approved"].checked and str(form["category"].value) == "One"
                assert str(form["shared"].value) == "Both widgets"
                widgets = [a for page in pdf.pages for a in page.obj.get("/Annots", ())
                           if a.get("/Parent") is not None and str(a.Parent.get("/T")) == "shared"]
                assert len(widgets) == 2 and widgets[0].Parent.objgen == widgets[1].Parent.objgen
                assert [a.P.objgen for a in widgets] == [page.obj.objgen for page in pdf.pages[1:]]
            return "Filled the relocated checkbox, list and shared field, then reopened and verified the saved values"

        return edit(path, "Long line\n" * 29, check)

    for name, scenario in (
        ("Reflow GUI: cascade through existing pages", cascade),
        ("Reflow GUI: links and highlights inside an edited paragraph", anchors),
        ("Reflow GUI: fill relocated AcroForm controls after saving", controls),
    ):
        if not rep.run(name, scenario):
            break


def run_form_gui_check(work: Path, rep: Report) -> None:
    def fill():
        from pikepdf.form import Form
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication
        from reportlab.pdfgen.canvas import Canvas
        from .services.recent import RecentFiles
        from .ui.edit_tools import TOOLS
        from .ui.main_window import MainWindow

        path = work / "inline form.pdf"
        pdf = Canvas(str(path), pagesize=(500, 490))
        pdf.drawString(30, 450, "Form")
        pdf.acroForm.textfield(name="name", x=35, y=360, width=240, height=26, value="Original")
        pdf.acroForm.checkbox(name="approved", x=35, y=310, checked=False)
        pdf.acroForm.choice(name="category", x=35, y=230, width=170, height=28,
                            options=["One", "Two"], value="One", fieldFlags="combo")
        pdf.save()
        app = QApplication.instance() or QApplication(["N1cePDF"])
        win = MainWindow(recent=RecentFiles(work / "form-recent.json"))
        win.resize(1000, 760)

        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                time.sleep(.02)
            raise AssertionError(message)

        def click(widget, pos):
            button = Qt.MouseButton.LeftButton
            for kind, buttons in ((QEvent.Type.MouseButtonPress, button),
                                  (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                event = QMouseEvent(kind, QPointF(pos), QPointF(widget.mapToGlobal(pos)), button, buttons,
                                    Qt.KeyboardModifier.NoModifier)
                QApplication.sendEvent(widget, event)

        try:
            win.show()
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "form fixture did not open")
            tab = win.cur()
            tab.view.set_zoom(.75)
            tab.view.go_to_page(0)
            wait_for(lambda: not tab.view._pix[0].pixmap().isNull(), "form did not render")
            actions = win.edit_toolbar.actions()
            expected = win.act["tool_flow_text"]
            icon_key = expected.icon().cacheKey()
            assert [tool.id for tool in TOOLS if tool.icon == "text_edit"] == ["flow_text"]
            assert [action for action in actions if action.icon().cacheKey() == icon_key] == [expected]
            assert win.edit_toolbar.widgetForAction(expected).isVisible()
            assert "tool_edit_text" not in win.act

            def click_field(x, y):
                px, py = tab.controller.overlay.transform(0).to_px(x, y)
                pos = tab.view.mapFromScene(tab.view.page_item(0).mapToScene(QPointF(px, py)))
                viewport = tab.view.viewport()
                assert viewport.rect().contains(pos)
                click(viewport, pos)

            click_field(40, 317)
            wait_for(lambda: not tab.reloading and Form(tab.doc.pdf)["approved"].checked,
                     "checkbox did not toggle")
            click_field(68, 240)
            wait_for(lambda: tab.controller.field_editor is not None, "choice editor did not open")
            combo = tab.controller.field_editor.widget
            wait_for(lambda: combo.view().isVisible(), "choice list did not appear")
            item = combo.model().index(1, 0)
            click(combo.view().viewport(), combo.view().visualRect(item).center())
            wait_for(lambda: not tab.reloading and Form(tab.doc.pdf)["category"].value == "Two",
                     "choice did not update")

            click_field(70, 372)
            wait_for(lambda: tab.controller.field_editor is not None, "inline text field did not open")
            editor = tab.controller.field_editor.widget
            value = "Привет, Țară!"
            QApplication.sendEvent(editor, QKeyEvent(QEvent.Type.KeyPress, 0, Qt.KeyboardModifier.NoModifier, value))
            assert editor.text() == value
            tab.overwrite_confirmed = True
            win.act["save"].trigger()
            wait_for(lambda: tab.controller.field_editor is None and not tab.doc.modified
                     and not tab.busy and not tab.reloading, "form did not save")
            assert win.close_tab(win.tabs.indexOf(tab))
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "filled form did not reopen")
            form = Form(win.cur().doc.pdf)
            assert form["name"].value == value
            assert form["approved"].checked
            assert form["category"].value == "Two"
            return "Filled Unicode text, checkbox and choice on the page, reopened the saved PDF, and verified one text-edit toolbar button"
        finally:
            win.force_close_all()
            win.runner.shutdown()
            win.close()

    rep.run("AcroForm GUI: fill fields, save and reopen, one text-edit button", fill)


def run_image_and_line_gui_check(work: Path, rep: Report) -> None:
    def edit():
        from PySide6.QtCore import QEvent, QMimeData, QPointF, Qt
        from PySide6.QtGui import QImage, QKeyEvent, QMouseEvent
        from PySide6.QtWidgets import QApplication, QFileDialog
        from reportlab.pdfgen.canvas import Canvas
        from .edit.objects import ImageBox
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow

        path = work / "tight lines and images.pdf"
        file_image = work / "insert image.png"
        png = QImage(64, 32, QImage.Format.Format_RGB32)
        png.fill(Qt.GlobalColor.red)
        assert png.save(str(file_image))
        pdf = Canvas(str(path), pagesize=(360, 480))
        pdf.setFont("Helvetica", 12)
        pdf.drawString(35, 400, "Editing glyphs")
        pdf.drawString(35, 392, "NEXT")
        pdf.drawString(70, 392, "line")
        pdf.save()

        app = QApplication.instance() or QApplication(["N1cePDF"])
        win = MainWindow(recent=RecentFiles(work / "image-recent.json"))
        win.resize(1000, 760)
        clipboard = app.clipboard()
        previous = QMimeData()
        mime = clipboard.mimeData()
        if mime is not None:
            for fmt in mime.formats():
                previous.setData(fmt, mime.data(fmt))
        choose_file = QFileDialog.__dict__["getOpenFileName"]

        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                time.sleep(.02)
            raise AssertionError(message)

        def click_page(x, y, modifiers=Qt.KeyboardModifier.NoModifier):
            px, py = tab.controller.overlay.transform(0).to_px(x, y)
            pos = tab.view.mapFromScene(tab.view.page_item(0).mapToScene(QPointF(px, py)))
            widget = tab.view.viewport()
            assert widget.rect().contains(pos)
            button = Qt.MouseButton.LeftButton
            for kind, buttons in ((QEvent.Type.MouseButtonPress, button),
                                  (QEvent.Type.MouseButtonRelease, Qt.MouseButton.NoButton)):
                event = QMouseEvent(kind, QPointF(pos), QPointF(widget.mapToGlobal(pos)),
                                    button, buttons, modifiers)
                QApplication.sendEvent(widget, event)

        try:
            win.show()
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "test PDF did not open")
            tab = win.cur()
            tab.view.set_zoom(.9)
            tab.view.go_to_page(0)
            wait_for(lambda: not tab.view._pix[0].pixmap().isNull(), "test page did not render")

            win.act["tool_flow_text"].trigger()
            click_page(100, 402, Qt.KeyboardModifier.ShiftModifier)
            wait_for(lambda: tab.controller.flow is not None, "inline editor did not open")
            flow = tab.controller.flow
            assert flow.editor.toPlainText() == "Editing glyphs"
            before = flow.preview.pixmap().cacheKey()
            flow.editor.setPlainText("Editing glyphs\nInserted row")
            wait_for(lambda: not flow.preview.pixmap().isNull() and
                     flow.preview.pixmap().cacheKey() != before, "reflow preview did not update")

            pasted = QImage(40, 40, QImage.Format.Format_RGB32)
            pasted.fill(Qt.GlobalColor.blue)
            clipboard.setImage(pasted)
            QApplication.sendEvent(flow.editor, QKeyEvent(QEvent.Type.KeyPress,
                                   Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier))
            wait_for(lambda: tab.controller.flow is None and not tab.busy and not tab.reloading
                     and any(isinstance(o, ImageBox) for o in tab.session.layer.all()), "Ctrl+V did not insert an image")

            QFileDialog.getOpenFileName = staticmethod(lambda *args, **kwargs: (str(file_image), "Images"))
            win.act["tool_add_image"].trigger()
            click_page(170, 300)
            assert sum(isinstance(o, ImageBox) for o in tab.session.layer.all()) == 2

            tab.overwrite_confirmed = True
            win.act["save"].trigger()
            wait_for(lambda: not tab.doc.modified and not tab.busy and not tab.reloading,
                     "PDF with both images and shifted text did not save")
            assert win.close_tab(win.tabs.indexOf(tab))
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "saved PDF did not reopen")
            tab = win.cur()
            content = tab.session.inspect_page(0)
            inserted = next(r for r in content.runs if r.text.strip() == "Inserted row")
            following = next(r for r in content.runs if r.text.strip() == "NEXT line")
            assert following.baseline[1] < 392 and following.bbox[3] < inserted.bbox[1]
            images = [o for o in content.objects if o.kind == "image"]
            assert sorted(round(o.bbox[2] - o.bbox[0]) for o in images) == [30, 48]
            return "File and Ctrl+V images remained editable; following line shifted intact; saved PDF reopened"
        finally:
            QFileDialog.getOpenFileName = choose_file
            if previous.formats():
                clipboard.setMimeData(previous)
            else:
                clipboard.clear()
            win.force_close_all()
            win.runner.shutdown()
            win.close()

    rep.run("Image insertion and tight-line reflow GUI: preview, save and reopen", edit)


def run_document_text_and_wrap_gui_check(work: Path, rep: Report) -> None:
    def edit():
        from PIL import Image, ImageDraw
        from PySide6.QtCore import QPointF
        from PySide6.QtGui import QContextMenuEvent
        from PySide6.QtWidgets import QApplication, QMenu
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow

        path = work / "all pages and image wrap.pdf"
        words = "One two three four five six seven eight nine ten eleven twelve."
        image = Image.new("RGBA", (120, 60))
        paint = ImageDraw.Draw(image)
        paint.rectangle((18, 0, 29, 59), fill="red")
        paint.rectangle((82, 0, 93, 59), fill="red")
        pdf = Canvas(str(path), pagesize=(360, 480))
        pdf.setFont("Helvetica", 12)
        pdf.drawString(35, 400, words)
        pdf.drawImage(ImageReader(image), 35, 345, 240, 65, mask="auto")
        pdf.showPage()
        pdf.drawString(35, 400, "Unique text on page two")
        pdf.showPage()
        pdf.drawString(35, 400, "Unique text on page three")
        pdf.save()

        app = QApplication.instance() or QApplication(["N1cePDF"])
        win = MainWindow(recent=RecentFiles(work / "document-text-recent.json"))
        win.resize(1000, 760)

        def wait_for(predicate, message):
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                app.processEvents()
                if predicate():
                    return
                time.sleep(.02)
            raise AssertionError(message)

        try:
            win.show()
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "three-page PDF did not open")
            tab = win.cur()
            tab.view.set_zoom(.75)
            win.act["document_text"].trigger()
            tree = tab.sidebar.document_text
            wait_for(lambda: tree.topLevelItemCount() == 3, "text index did not read all three pages")
            assert [tree.topLevelItem(page).child(0).text(0) for page in range(3)] == [
                words, "Unique text on page two", "Unique text on page three",
            ]
            tree.itemActivated.emit(tree.topLevelItem(2).child(0), 0)
            wait_for(lambda: tab.controller.flow is not None and tab.controller.flow.page == 2,
                     "third-page editor did not open from the text index")
            tab.controller.flow.editor.setPlainText("Changed text on page three")
            tree.itemActivated.emit(tree.topLevelItem(1).child(0), 0)
            wait_for(lambda: tab.controller.flow is not None and tab.controller.flow.page == 1,
                     "switching between indexed pages did not apply the pending edit")
            tab.controller.cancel_flow()

            tab.view.go_to_page(0)
            wait_for(lambda: not tab.view._pix[0].pixmap().isNull(), "image page did not render")
            px, py = tab.controller.overlay.transform(0).to_px(85, 375)
            position = tab.view.mapFromScene(tab.view.page_item(0).mapToScene(QPointF(px, py)))
            viewport = tab.view.viewport()
            assert viewport.rect().contains(position)
            event = QContextMenuEvent(QContextMenuEvent.Reason.Mouse, position, viewport.mapToGlobal(position))
            QApplication.sendEvent(viewport, event)
            wait_for(lambda: isinstance(QApplication.activePopupWidget(), QMenu), "image context menu did not open")
            menu = QApplication.activePopupWidget()
            before = tab.doc.revision
            next(action for action in menu.actions() if action.text() == "Through").trigger()
            menu.close()
            wait_for(lambda: tab.doc.revision > before and not tab.reloading, "Through wrapping was not applied")

            tab.overwrite_confirmed = True
            win.act["save"].trigger()
            wait_for(lambda: not tab.doc.modified and not tab.busy and not tab.reloading, "wrapped PDF did not save")
            assert win.close_tab(win.tabs.indexOf(tab))
            win.open_path(str(path))
            wait_for(lambda: win.tabs.count() == 1, "saved PDF did not reopen")
            tab = win.cur()
            assert tab.doc.page_count == 3
            content = tab.session.inspect_page(0)
            assert sum(obj.kind == "image" for obj in content.objects) == 1
            rows = sorted(content.runs, key=lambda row: (-row.baseline[1], row.baseline[0]))
            assert " ".join(" ".join(row.text.split()) for row in rows) == words
            first = [row for row in rows if abs(row.baseline[1] - 400) < .01]
            assert len(first) >= 2 and any(95 < row.baseline[0] < 120 for row in first)
            assert tab.session.inspect_page(1).runs[0].text.strip() == "Unique text on page two"
            assert tab.session.inspect_page(2).runs[0].text.strip() == "Changed text on page three"
            return "Indexed all three pages; applied Through from the image menu; reopened with wrapping and edits intact"
        finally:
            win.force_close_all()
            win.runner.shutdown()
            win.close()

    rep.run("Document text and image menu: all pages, Through wrapping, save and reopen", edit)


def run_ocr_check(rep: Report) -> None:
    def ocr():
        import threading
        from PIL import Image, ImageDraw, ImageFont
        from .core.fonts import find_unicode_font
        from .core.ocr import Tesseract
        engine = Tesseract()
        cancel = threading.Event()
        assert {'eng', 'rus', 'ron'} <= engine.languages(cancel)
        font_path = find_unicode_font()
        assert font_path, 'No font covering Cyrillic and Romanian available'
        font = ImageFont.truetype(str(font_path), 64)
        results = {}
        for language, sample, expected in (
                ('eng', 'Hello world', 'Hello'),
                ('rus', '\u041f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440', '\u041f\u0440\u0438\u0432\u0435\u0442'),
                ('ron', 'Rom\u00e2nia \u021bar\u0103', 'Rom\u00e2nia')):
            with Image.new('RGB', (1200, 250), 'white') as image:
                ImageDraw.Draw(image).text((60, 75), sample, font=font, fill='black')
                result = engine.recognize(image, language, cancel)
                assert expected.casefold() in result.casefold(), f'{language}: {result}'
                results[language] = sample
        return results
    rep.run('offline OCR: English, Russian, Romanian', ocr)


def run_rich_document_check(work: Path, rep: Report) -> None:
    def edit():
        import threading
        from PySide6.QtGui import QFont, QTextCursor
        from PySide6.QtWidgets import QApplication
        from reportlab.pdfgen.canvas import Canvas
        from .core.renderer import PageRenderer
        from .ui.document_editor import RichDocumentEditor, export_text_document

        app = QApplication.instance() or QApplication(["N1cePDF"])
        source = work / "rich source.pdf"
        pdf = Canvas(str(source))
        pdf.drawString(35, 740, "First page")
        pdf.showPage()
        pdf.drawString(35, 740, "Second page")
        pdf.save()
        data = source.read_bytes()
        with_renderer = PageRenderer(data)
        try:
            pages = with_renderer.document_text_index(threading.Event())
        finally:
            with_renderer.close()
        editor = RichDocumentEditor(None, source, pages)
        editor.show()
        app.processEvents()
        assert editor.editor.toPlainText() == "First page\nSecond page"
        editor.editor.selectAll()
        editor._format(lambda fmt: fmt.setFontWeight(QFont.Weight.Bold))
        cursor = editor.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText("\n\u021aar\u0103 \u2014 new paragraph")
        output = work / "rich saved.pdf"
        export_text_document(editor.editor.document(), output)
        renderer = PageRenderer(output.read_bytes())
        try:
            recovered = renderer.page_text(0)
            assert all(text in recovered for text in ("First page", "Second page", "\u021aar\u0103"))
            assert source.read_bytes() == data
        finally:
            renderer.close()
        editor.accept()
        return "Edited text across source pages and verified selectable Unicode text in a separate PDF"

    rep.run("Document Editing: continuous rich text and searchable PDF export", edit)


def run_nested_and_adjacent_check(work: Path, rep: Report) -> None:
    def edit():
        import io
        import threading
        from PIL import Image
        from PySide6.QtWidgets import QApplication
        from reportlab.pdfgen.canvas import Canvas
        from .core.document import PdfDocument
        from .core.renderer import PageRenderer
        from .edit.flow_image import plan_image_layout
        from .edit.nested_text import replace_form_text
        from .edit.objects import ImageBox
        from .edit.session import EditSession
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow

        app = QApplication.instance() or QApplication(["N1cePDF"])
        path = work / "forms and paragraphs.pdf"
        pdf = Canvas(str(path), pagesize=(400, 520))
        pdf.beginForm("shared")
        pdf.drawString(0, 0, "Shared words")
        pdf.endForm()
        for y in (480, 455):
            pdf.saveState()
            pdf.translate(35, y)
            pdf.doForm("shared")
            pdf.restoreState()
        pdf.showPage()
        pdf.drawString(35, 430, "First paragraph with a few words.")
        pdf.drawString(35, 380, "Second paragraph with a few words.")
        pdf.save()
        data = path.read_bytes()
        renderer = PageRenderer(data)
        try:
            _, forms, _ = renderer.document_text_index(threading.Event())[0]
        finally:
            renderer.close()
        result = replace_form_text(data, 0, forms[0], "Edited \u021aar\u0103")
        renderer = PageRenderer(result)
        try:
            assert [r.text for r in renderer.document_text_index(threading.Event())[0][1]] == [
                "Edited \u021aar\u0103", "Shared words",
            ]
        finally:
            renderer.close()
        path.write_bytes(result)
        doc = PdfDocument.open(path)
        window = MainWindow(recent=RecentFiles(work / "ribbon-recent.json"))
        try:
            window.show()
            app.processEvents()
            assert [window.ribbon.tabText(i) for i in range(window.ribbon.count())] == [
                "File", "Home", "Insert", "Layout", "Review", "View", "Image Format",
            ]
            session = EditSession(doc)
            key = doc.page_key(1)
            stream = io.BytesIO()
            Image.new("RGB", (24, 12), "blue").save(stream, "PNG")
            image = ImageBox(key, 34, 340, 135, 450, stream.getvalue())
            session.add_object(image)
            session.commit(plan_image_layout(session, 1, key, image, "square"))
            rows = session.inspect_page(1).runs
            for prefix in ("First paragraph", "Second paragraph"):
                assert next(row for row in rows if row.text.startswith(prefix)).baseline[0] >= 143
            assert session.undo() and session.layer.get(image.id) == image
        finally:
            doc.close()
            window.force_close_all()
            window.runner.shutdown()
            window.close()
        return "Shared Form invocation isolated, two adjacent paragraphs wrapped, and all ribbon tabs present"

    rep.run("Nested form editing, adjacent paragraph wrapping and ribbon", edit)


def run_table_and_image_anchor_check(work: Path, rep: Report) -> None:
    def edit():
        import io
        import threading
        import pikepdf
        from PIL import Image
        from PySide6.QtWidgets import QApplication
        from reportlab.pdfgen.canvas import Canvas
        from .core.document import PdfDocument
        from .core.file_manager import save_atomic
        from .core.renderer import PageRenderer
        from .edit.flow_image import plan_image_layout
        from .edit.nested_text import replace_form_text
        from .edit.objects import ImageBox
        from .edit.session import EditSession
        from .ui.document_editor import RichDocumentEditor, export_text_document

        app = QApplication.instance() or QApplication(["N1cePDF"])
        table_path = work / "ledger.pdf"
        pdf = Canvas(str(table_path), pagesize=(400, 520))
        for x in (40, 280):
            pdf.line(x, 300, x, 380)
        pdf.line(160, 300, 160, 340)
        for y in (300, 340, 380):
            pdf.line(40, y, 280, y)
        for x, y, value in ((100, 355, "Item and amount"), (50, 315, "Paper"), (170, 315, "42")):
            pdf.drawString(x, y, value)
        pdf.showPage()
        for y, name, count in ((400, "Product", "Quantity"), (380, "Envelopes", "22"), (360, "Folders", "15")):
            pdf.drawString(40, y, name)
            pdf.drawString(180, y, count)
        pdf.save()
        renderer = PageRenderer(table_path.read_bytes())
        try:
            editor = RichDocumentEditor(None, table_path, renderer.document_text_index(threading.Event()))
            editor.show()
            app.processEvents()
            cell = editor.editor.document().find("42")
            assert cell.currentTable().rows() == 2 and cell.currentTable().columns() == 2
            assert cell.currentTable().cellAt(0, 0).columnSpan() == 2
            other = editor.editor.document().find("Envelopes")
            assert other.currentTable().rows() == 3
            cell.insertText("56")
            table_output = work / "saved ledger.pdf"
            export_text_document(editor.editor.document(), table_output)
        finally:
            renderer.close()
            editor.accept()
        renderer = PageRenderer(table_output.read_bytes())
        try:
            text = " ".join(run.text for i in range(len(renderer)) for run in renderer.page_content(i).runs)
            assert all(value in text for value in ("Item", "amount", "Paper", "56", "Envelopes")), text
            saved_editor = RichDocumentEditor(None, table_output, renderer.document_text_index(threading.Event()))
            assert saved_editor.editor.document().find("56").currentTable().cellAt(0, 0).columnSpan() == 2
            assert saved_editor.editor.document().find("Envelopes").currentTable().columns() == 2
            saved_editor.accept()
        finally:
            renderer.close()

        source = work / "anchors and array.pdf"
        pdf = Canvas(str(source), pagesize=(400, 520))
        pdf.drawString(35, 400, "Paragraph at the new picture position")
        pdf.showPage()
        pdf.beginForm("nested")
        pdf.addLiteral("BT /F1 12 Tf 1 0 0 1 5 20 Tm [(Hel) -10 (lo)] TJ ET")
        pdf.endForm()
        pdf.doForm("nested")
        pdf.save()
        buffer = io.BytesIO()
        with pikepdf.open(source) as installed:
            page = installed.pages[1]
            next(iter(page.Resources.XObject.values())).Resources.Font = page.Resources.Font
            installed.save(buffer)
        data = buffer.getvalue()
        renderer = PageRenderer(data)
        try:
            _, regions, _ = renderer.document_text_index(threading.Event())[1]
            result = replace_form_text(data, 1, regions[0], "World")
        finally:
            renderer.close()
        source.write_bytes(result)
        doc = PdfDocument.open(source)
        try:
            session = EditSession(doc)
            key = doc.page_key(0)
            png = io.BytesIO()
            Image.new("RGB", (24, 12), "red").save(png, "PNG")
            image = ImageBox(key, 35, 200, 105, 250, png.getvalue())
            session.add_object(image)
            session.commit(plan_image_layout(session, 0, key, image, "square"))
            saved = work / "persistent anchors.pdf"
            save_atomic(doc, saved, session=session)
        finally:
            doc.close()
        reopened = PdfDocument.open(saved)
        try:
            session = EditSession(reopened)
            key = reopened.page_key(0)
            info = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
            session.commit(session.plan_image_edit(key, 0, info, (35, 365, 105, 415)))
            assert session.inspect_page(0).runs[0].baseline[0] >= 113
            wrapped_file = work / "wrapped before move.pdf"
            save_atomic(reopened, wrapped_file, session=session)
        finally:
            reopened.close()
        wrapped = PdfDocument.open(wrapped_file)
        try:
            session = EditSession(wrapped)
            key = wrapped.page_key(0)
            info = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
            session.commit(session.plan_image_edit(key, 0, info, (35, 210, 105, 260)))
            restored = session.inspect_page(0).runs[0]
            assert abs(restored.baseline[0] - 35) < .1 and abs(restored.baseline[1] - 400) < .1
            assert restored.text.strip() == "Paragraph at the new picture position"
        finally:
            wrapped.close()
        renderer = PageRenderer(saved.read_bytes())
        try:
            assert "World" in renderer.page_text(1)
        finally:
            renderer.close()
        return "Reopened merged and borderless tables, replaced a nested TJ array, and restored text after moving an image"

    rep.run("Editable table, nested text array and persistent image wrapping", edit)


def run_image_continuation_restore_check(work: Path, rep: Report) -> None:
    def edit():
        import io
        import pikepdf
        from PIL import Image
        from reportlab.pdfgen.canvas import Canvas
        from .core.document import PdfDocument
        from .core.file_manager import save_atomic
        from .edit.flow_image import plan_image_layout
        from .edit.objects import ImageBox
        from .edit.session import EditSession

        source = work / "annotation overflow source.pdf"
        pdf = Canvas(str(source), pagesize=(360, 480))
        pdf.drawString(35, 440, "Heading")
        pdf.drawString(35, 325, "Text by the picture")
        pdf.drawString(35, 30, "Linked text near the bottom")
        pdf.linkURL("https://example.test/restore", (35, 27, 180, 42))
        pdf.textAnnotation("Review", (190, 26, 208, 43))
        pdf.highlightAnnotation("Marked", (35, 27, 180, 42))
        pdf.showPage()
        pdf.drawString(35, 420, "Original successor")
        pdf.save()
        png = io.BytesIO()
        Image.new("RGB", (32, 20), "blue").save(png, "PNG")
        wrapped, output = work / "wrapped annotations.pdf", work / "restored annotations.pdf"

        doc = PdfDocument.open(source)
        try:
            session = EditSession(doc)
            key = doc.page_key(0)
            image = ImageBox(key, 35, 250, 135, 348, png.getvalue())
            session.add_object(image)
            session.commit(plan_image_layout(session, 0, key, image, "block"))
            assert doc.page_count == 3 and len(doc.pdf.pages[1].Annots) == 3
            save_atomic(doc, wrapped, session=session)
        finally:
            doc.close()

        doc = PdfDocument.open(wrapped)
        try:
            session = EditSession(doc)
            key = doc.page_key(0)
            image = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
            session.commit(session.plan_image_edit(key, 0, image, (200, 365, 300, 415)))
            baseline = next(row.baseline for row in session.inspect_page(0).runs if row.text.startswith("Linked text"))
            assert all(abs(a - b) < .1 for a, b in zip(baseline, (35, 30)))
            assert doc.page_count == 2 and "Original successor" in session.inspect_page(1).runs[0].text
            assert session.undo() and doc.page_count == 3
            assert session.redo() and doc.page_count == 2
            save_atomic(doc, output, session=session)
        finally:
            doc.close()

        with pikepdf.open(output) as reopened, pikepdf.open(source) as original:
            assert len(reopened.pages) == 2
            link, note, highlight = reopened.pages[0].Annots
            assert str(link.A.URI) == "https://example.test/restore" and str(note.Contents) == "Review"
            assert list(highlight.QuadPoints) == list(original.pages[0].Annots[2].QuadPoints)
            assert all(list(a.Rect) == list(b.Rect)
                       for a, b in zip(reopened.pages[0].Annots, original.pages[0].Annots, strict=True))
        return "Preserved the restored baseline, hyperlink, note and highlight after save, reopen, undo and redo"

    rep.run("Image continuation restores text, links and annotations", edit)


def run_side_wrap_restore_check(work: Path, rep: Report) -> None:
    def check():
        import io
        import pikepdf
        from PIL import Image
        from reportlab.pdfgen.canvas import Canvas
        from .core.document import PdfDocument
        from .core.file_manager import save_atomic
        from .edit.flow_image import plan_image_layout
        from .edit.objects import ImageBox
        from .edit.session import EditSession

        source = work / "side recovery.pdf"
        original = "One two three four five six seven eight nine ten eleven twelve"
        url = "https://example.test/side-recovery"
        pdf = Canvas(str(source), pagesize=(360, 480))
        pdf.drawString(35, 65, original)
        pdf.linkURL(url, (35, 62, 346, 78))
        pdf.highlightAnnotation("Marked text", (35, 62, 346, 78))
        pdf.textAnnotation("Separate note", (35, 14, 50, 27))
        pdf.showPage()
        pdf.drawString(35, 440, "Existing second page")
        pdf.save()
        with pikepdf.open(source) as pdf:
            original_regions = [list(annot.Rect) for annot in pdf.pages[0].Annots]
            original_quads = list(pdf.pages[0].Annots[1].QuadPoints)
        png = io.BytesIO()
        Image.new("RGB", (20, 20), "blue").save(png, "PNG")
        for mode in ("square", "tight", "through"):
            wrapped, restored = work / f"{mode}-wrapped.pdf", work / f"{mode}-restored.pdf"
            doc = PdfDocument.open(source)
            try:
                session = EditSession(doc)
                key = doc.page_key(0)
                image = ImageBox(key, 30, 15, 258, 90, png.getvalue())
                session.add_object(image)
                session.commit(plan_image_layout(session, 0, key, image, mode))
                assert doc.page_count > 2
                assert any(annot.Subtype == "/Link" for annot in doc.pdf.pages[1].Annots)
                save_atomic(doc, wrapped, session=session)
            finally:
                doc.close()
            doc = PdfDocument.open(wrapped)
            try:
                session = EditSession(doc)
                key = doc.page_key(0)
                image = next(obj for obj in session.inspect_page(0).objects if obj.kind == "image")
                session.commit(session.plan_image_edit(key, 0, image, (110, 220, 338, 295)))
                assert doc.page_count == 2
                run = next(row for row in session.inspect_page(0).runs if row.text.strip() == original)
                assert all(abs(a - b) < .1 for a, b in zip(run.baseline, (35, 65)))
                assert session.undo() and doc.page_count > 2
                assert session.redo() and doc.page_count == 2
                save_atomic(doc, restored, session=session)
            finally:
                doc.close()
            with pikepdf.open(restored) as pdf:
                link, highlight, note = pdf.pages[0].Annots
                assert len(pdf.pages) == 2
                assert [list(annot.Rect) for annot in (link, highlight, note)] == original_regions
                assert str(link.A.URI) == url and str(note.Contents) == "Separate note"
                assert list(highlight.QuadPoints) == original_quads
        return "Square, Tight and Through restored split hyperlinks, highlights and notes after reopen"

    rep.run("Side wrapping restores text and split annotations across pages", check)


def run_continuous_sections_check(work: Path, rep: Report) -> None:
    def check():
        import io
        import threading
        import pikepdf
        from PIL import Image
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QApplication
        from reportlab.lib.utils import ImageReader
        from reportlab.pdfgen.canvas import Canvas
        from .core.renderer import PageRenderer
        from .edit.document_sections import document_editing_sections
        from .ui.document_editor import RichDocumentEditor, export_text_document

        app = QApplication.instance() or QApplication(["N1cePDF"])
        source, output = work / "mixed document.pdf", work / "mixed document saved.pdf"
        image = Image.new("RGB", (18, 14), "blue")
        pdf = Canvas(str(source), pagesize=(400, 500))
        pdf.drawString(30, 430, "Read the website")
        pdf.linkURL("https://example.test/continuous", (30, 425, 125, 444))
        pdf.drawString(30, 390, "Opening paragraph")
        pdf.drawString(30, 360, "Adjacent paragraph")
        pdf.drawImage(ImageReader(image), 30, 230, 70, 55)
        pdf.showPage()
        pdf.drawString(30, 430, "Second page content")
        pdf.textAnnotation("Review this", (220, 419, 236, 435))
        pdf.showPage()
        pdf.circle(130, 250, 60)
        pdf.drawString(30, 420, "Protected illustration")
        pdf.save()
        data = source.read_bytes()
        rendered = PageRenderer(data)
        try:
            spans, protected = document_editing_sections(rendered, data, threading.Event())
        finally:
            rendered.close()
        assert len(spans) == 1 and len(spans[0].pages) == 2 and 2 in protected
        edit = RichDocumentEditor(None, source, section=spans[0])
        edit.show()
        app.processEvents()
        try:
            text = edit.editor.document()
            start = text.find("Opening")
            end = text.find("paragraph", text.find("Adjacent").position())
            cursor = QTextCursor(text)
            cursor.setPosition(start.selectionStart())
            cursor.setPosition(end.selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
            assert "\u2029" in cursor.selectedText()
            cursor.insertText("Rewritten paragraphs\nAdditional paragraph")
            edit.editor.setTextCursor(cursor)
            png = io.BytesIO()
            image.save(png, "PNG")
            edit.editor.add_image(png.getvalue(), 35, 27)
            edit.editor.undo()
            edit.editor.redo()
            cursor = text.find("Additional paragraph")
            cursor.clearSelection()
            cursor.insertText("\n" + "\n".join(f"Expansion line {i:03d}" for i in range(90)))
            export_text_document(text, output, spans[0])
            with pikepdf.open(output) as saved:
                assert len(saved.pages) >= 4
            edit.editor.undo()
            export_text_document(text, output, spans[0])
            with pikepdf.open(output) as saved, pikepdf.open(source) as old:
                assert len(saved.pages) == 2
                assert saved.pages[-1].Contents.read_bytes() == old.pages[-1].Contents.read_bytes()
                assert any(a.Subtype == "/Link" and str(a.A.URI) == "https://example.test/continuous"
                           for a in saved.pages[0].Annots)
                assert any(a.Subtype == "/Text" and str(a.Contents) == "Review this" for a in saved.pages[0].Annots)
            reopened = PageRenderer(output.read_bytes())
            try:
                assert "Rewritten paragraphs" in reopened.page_text(0)
                assert sum(o.kind == "image" for o in reopened.page_content(0).objects) == 2
            finally:
                reopened.close()
            assert source.read_bytes() == data
        finally:
            edit.accept()
        return "Selected across paragraphs, inserted an image, expanded and contracted pages, and retained a link, note and protected page"

    rep.run("Continuous Editing preserves mixed PDF content", check)


def main(argv: list[str]) -> int:
    """argv: the full command line; ``--self-test`` may be followed by a result path."""
    args = argv[1:]
    i = args.index("--self-test")
    result_path = Path(args[i + 1]) if i + 1 < len(args) and not args[i + 1].startswith("-") else None
    with_gui = "--no-gui" not in args
    work = Path(tempfile.mkdtemp(prefix="n1cepdf-selftest-"))
    rep = Report()
    try:
        run_core_checks(work, rep)
        if rep.ok and (getattr(sys, 'frozen', False) or '--ocr' in args):
            run_ocr_check(rep)
        if rep.ok and with_gui:
            run_gui_check(work, rep)
        if rep.ok and with_gui:
            run_reflow_gui_check(work, rep)
        if rep.ok and with_gui:
            run_advanced_reflow_check(work, rep)
        if rep.ok and with_gui:
            run_form_gui_check(work, rep)
        if rep.ok and with_gui:
            run_image_and_line_gui_check(work, rep)
        if rep.ok and with_gui:
            run_document_text_and_wrap_gui_check(work, rep)
        if rep.ok and with_gui:
            run_rich_document_check(work, rep)
        if rep.ok and with_gui:
            run_nested_and_adjacent_check(work, rep)
        if rep.ok and with_gui:
            run_table_and_image_anchor_check(work, rep)
        if rep.ok and with_gui:
            run_image_continuation_restore_check(work, rep)
        if rep.ok and with_gui:
            run_side_wrap_restore_check(work, rep)
        if rep.ok and with_gui:
            run_continuous_sections_check(work, rep)
        if rep.ok and '--tagged-report-test' in args:
            from .tagged_selftest import run_tagged_report_check
            run_tagged_report_check(work, rep, Path(args[args.index('--tagged-report-test') + 1]))
    finally:
        data = json.dumps(rep.as_dict(), indent=2, ensure_ascii=False)
        target = result_path or (work / "selftest-result.json")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(data, encoding="utf-8")
        except OSError:
            pass
        if sys.stdout is not None:
            try:
                print(data)
            except (OSError, UnicodeError):
                pass
        if result_path:                      # keep the work dir only when it holds the default result file
            shutil.rmtree(work, ignore_errors=True)
    return 0 if rep.ok else 1
