"""Optional packaged regression using a local copy of the tagged report."""
def run_tagged_report_check(work, rep, source):
    def check():
        from threading import Event

        import pikepdf
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QApplication

        from .edit.flow_annotations import _tagged_reference, page_marked_ids
        from .edit.tagged_sections import tagged_sections, write_tagged_section
        from .ui.tagged_editor import TaggedEditor

        data = source.read_bytes()
        cancel = Event()
        section = next(s for s in tagged_sections(data, 0, cancel)
                       if {9, 10} <= {p.marker for p in s.paragraphs})
        app = QApplication.instance() or QApplication([])
        editor = TaggedEditor(None, source, section, None)
        editor.show()
        app.processEvents()
        try:
            document = editor.editor.document()
            first = next(i for i, p in enumerate(section.paragraphs) if p.marker == 9)
            second = document.find(section.paragraphs[first + 1].text.splitlines()[0])
            start = document.find(section.paragraphs[first].text.splitlines()[0])
            cursor = QTextCursor(document)
            cursor.setPosition(start.selectionStart())
            cursor.setPosition(second.selectionEnd(), QTextCursor.MoveMode.KeepAnchor)
            assert chr(0x2029) in cursor.selectedText()
            for index, suffix in ((first + 1, ' Local verification.'),
                                  (first, '\n' + '\n'.join(['Local pagination test.'] * 15))):
                paragraph = section.paragraphs[index]
                cursor = document.find(paragraph.text.splitlines()[-1])
                assert not cursor.isNull()
                cursor.clearSelection()
                editor.editor.setTextCursor(cursor)
                editor.editor.insertPlainText(suffix)
            edited = editor.values()
            editor.editor.undo()
            assert editor.values() != edited
            editor.editor.redo()
            assert editor.values() == edited
            output = work / 'tagged-report-saved.pdf'
            assert write_tagged_section(section, edited, output, cancel)
        finally:
            editor.close()
        with pikepdf.open(source) as old, pikepdf.open(output) as saved:
            assert len(saved.pages) > len(old.pages)
            nums = list(saved.Root.StructTreeRoot.ParentTree.Nums)
            entries = dict(zip(nums[::2], nums[1::2], strict=True))
            for page in saved.pages:
                ids = page_marked_ids(page)
                assert all(entries[page.obj.StructParents][i] is not None for i in ids)
            assert page_marked_ids(saved.pages[1])
            for page in saved.pages:
                for annotation in page.obj.get("/Annots", ()):
                    if "/StructParent" in annotation:
                        assert _tagged_reference(entries, annotation, page.obj) is not None
            assert sum(len(p.obj.get('/Annots', ())) for p in saved.pages) == sum(
                len(p.obj.get('/Annots', ())) for p in old.pages)
        assert source.read_bytes() == data
        return 'Edited adjacent paragraphs, selected across tags, verified undo/redo and reopened with tagged continuation and all annotations'

    rep.run('Continuous editing on tagged report copy', check)

    def check_link_transfer():
        import io

        import pikepdf
        from PIL import Image

        from .core.document import PdfDocument
        from .core.file_manager import save_atomic
        from .edit.flow_annotations import _tagged_reference
        from .edit.flow_image import plan_image_layout
        from .edit.objects import ImageBox
        from .edit.session import EditSession

        data = source.read_bytes()
        png = io.BytesIO()
        Image.new("RGB", (32, 20), "blue").save(png, "PNG")
        output = work / "tagged-report-link-transferred.pdf"
        doc = PdfDocument.open(source)
        try:
            target = next(a for a in doc.pdf.pages[0].Annots if a.Subtype == "/Link")
            uri = str(target.A.URI)
            identifier = target.StructParent
            session = EditSession(doc)
            key = doc.page_key(0)
            image = ImageBox(key, 40, 15, 105, 400, png.getvalue())
            session.add_object(image)
            session.commit(plan_image_layout(session, 0, key, image, "block"))
            assert any(a.get("/StructParent") == identifier for a in doc.pdf.pages[1].Annots)
            assert session.undo()
            assert any(a.get("/StructParent") == identifier for a in doc.pdf.pages[0].Annots)
            assert session.redo()
            save_atomic(doc, output, session=session)
        finally:
            doc.close()
        with pikepdf.open(output) as saved:
            page = saved.pages[1]
            link = next(a for a in page.Annots if a.get("/StructParent") == identifier)
            assert str(link.A.URI) == uri
            nums = list(saved.Root.StructTreeRoot.ParentTree.Nums)
            entries = dict(zip(nums[::2], nums[1::2], strict=True))
            assert _tagged_reference(entries, link, page.obj) is not None
        assert source.read_bytes() == data
        return "Wrapped an image and moved a tagged hyperlink to the continuation, verifying its URI and OBJR after undo, redo and reopen"

    if rep.ok:
        rep.run("Tagged link moves between report pages", check_link_transfer)


    def check_workspace():
        import io
        from threading import Event

        import pikepdf
        from PIL import Image
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent, QTextCursor
        from PySide6.QtWidgets import QApplication

        from .core.renderer import PageRenderer
        from .edit.flow_annotations import _tagged_reference, page_marked_ids
        from .edit.tagged_sections import tagged_document, write_tagged_section
        from .ui.tagged_editor import TaggedEditor

        data = source.read_bytes()
        cancel = Event()
        section = tagged_document(data, 0, cancel)
        assert section is not None
        pages = {p.source.page for p in section.paragraphs}
        assert pages == set(range(5))
        app = QApplication.instance() or QApplication([])
        editor = TaggedEditor(None, source, section, None)
        editor.show()
        app.processEvents()
        output = work / "tagged-report-workspace.pdf"
        try:
            doc = editor.editor.document()
            page_two = next(i for i, p in enumerate(section.paragraphs) if p.source.page == 1)
            cursor = QTextCursor(doc.findBlockByNumber(page_two - 1))
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            editor.editor.setTextCursor(cursor)
            QApplication.sendEvent(editor.editor, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right,
                                                             Qt.KeyboardModifier.NoModifier))
            assert editor.editor.textCursor().blockNumber() == page_two
            assert "Page 2" in editor.page_label.text()
            first = next(i for i, p in enumerate(section.paragraphs) if p.source.page == 0 and p.marker == 7)
            assert section.paragraphs[first + 1].marker == 8
            editor.editor.setTextCursor(QTextCursor(doc.findBlockByNumber(first + 1)))
            QApplication.sendEvent(editor.editor, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace,
                                                             Qt.KeyboardModifier.NoModifier))
            assert editor.edits()[1] == ((first, first + 1),)
            picture_at = next(p for p in section.paragraphs if p.source.page == 0 and p.marker == 12)
            cursor = doc.find(picture_at.text)
            assert not cursor.isNull()
            cursor.clearSelection()
            editor.editor.setTextCursor(cursor)
            image = io.BytesIO()
            Image.new("RGB", (65, 45), "blue").save(image, "PNG")
            editor.add_picture(image.getvalue())
            editor.editor.undo()
            assert not editor.edits()[2]
            editor.editor.redo()
            values, joins, images = editor.edits()
            assert len(images) == 1
            assert write_tagged_section(section, values, output, cancel, joins, images)
        finally:
            editor.close()
        with pikepdf.open(output) as saved:
            assert len(saved.pages) >= len(pages)
            nums = list(saved.Root.StructTreeRoot.ParentTree.Nums)
            entries = dict(zip(nums[::2], nums[1::2], strict=True))
            assert {7, 8} <= page_marked_ids(saved.pages[0])
            assert page_marked_ids(saved.pages[0]) and page_marked_ids(saved.pages[1])
            for page in saved.pages:
                assert all(entries[page.obj.StructParents][i] is not None for i in page_marked_ids(page))
                for a in page.obj.get("/Annots", ()):
                    if "/StructParent" in a:
                        assert _tagged_reference(entries, a, page.obj) is not None
        renderer = PageRenderer(output.read_bytes())
        try:
            assert any(obj.kind == "image" for obj in renderer.page_content(0).objects)
        finally:
            renderer.close()
        assert source.read_bytes() == data
        return "Crossed the original page boundary by keyboard, joined two source MCIDs, inserted a picture, and reopened with all structure references"

    if rep.ok:
        rep.run("Whole-report tagged workspace", check_workspace)

    def check_cross_page_and_cells():
        from threading import Event

        import pikepdf
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent, QTextCursor
        from PySide6.QtWidgets import QApplication

        from .edit.flow_annotations import _parent_tree_entries, _tagged_reference, page_marked_ids
        from .edit.reflow_structure import marked_objects
        from .edit.tagged_sections import tagged_document, write_tagged_section
        from .ui.tagged_editor import TaggedEditor

        data = source.read_bytes()
        section = tagged_document(data, 3, Event())
        assert section is not None
        app = QApplication.instance() or QApplication([])
        ui = TaggedEditor(None, source, section, None)
        ui.show()
        app.processEvents()
        output = work / "tagged-report-cross-page-table.pdf"
        try:
            document = ui.editor.document()
            cell = next(i for i, p in enumerate(section.paragraphs)
                        if p.source.page == 0 and p.marker == 16 and p.cell)
            cursor = QTextCursor(document.findBlockByNumber(cell))
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText("Element verificat")
            body_cell = next(i for i, p in enumerate(section.paragraphs)
                             if p.source.page == 2 and p.marker == 34 and p.cell)
            cursor = QTextCursor(document.findBlockByNumber(body_cell))
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText("Verificat")
            right = next(i for i, p in enumerate(section.paragraphs) if p.source.page == 4)
            assert section.paragraphs[right].marker == 1 and section.paragraphs[right-1].marker == 41
            ui.editor.setTextCursor(QTextCursor(document.findBlockByNumber(right)))
            QApplication.sendEvent(ui.editor, QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Backspace,
                                                         Qt.KeyboardModifier.NoModifier))
            values, joins, images = ui.edits()
            assert joins == ((right-1, right),) and values[cell] == "Element verificat" and not images
            assert values[body_cell] == "Verificat"
            ui.editor.undo()
            assert not ui.edits()[1]
            ui.editor.redo()
            assert ui.edits()[1] == joins
            assert write_tagged_section(section, values, output, Event(), joins)
        finally:
            ui.close()
        result = output.read_bytes()
        with pikepdf.open(source) as previous, pikepdf.open(output) as saved:
            assert len(saved.pages) == len(previous.pages) == 5
            entries = _parent_tree_entries(saved)
            target, donor = saved.pages[3:5]
            added = sorted(page_marked_ids(target) - page_marked_ids(previous.pages[3]))
            assert len(added) == 2
            for donor_mcid, new_mcid in zip((1, 2), added, strict=True):
                structure = entries[donor.obj.StructParents][donor_mcid]
                assert entries[target.obj.StructParents][new_mcid].objgen == structure.objgen
                assert any(k.get("/Type") == "/MCR" and k.Pg.objgen == target.obj.objgen and k.MCID == new_mcid
                           for k in structure.K if isinstance(k, pikepdf.Dictionary))
                assert marked_objects(result, 3)[new_mcid] and not marked_objects(result, 4)[donor_mcid]
            assert page_marked_ids(saved.pages[0]) == page_marked_ids(previous.pages[0])
            for page in saved.pages:
                assert all(entries[page.obj.StructParents][i] is not None for i in page_marked_ids(page))
                for annotation in page.obj.get("/Annots", ()):
                    if "/StructParent" in annotation:
                        assert _tagged_reference(entries, annotation, page.obj)
        from .core.renderer import PageRenderer
        renderer = PageRenderer(result)
        try:
            assert "Element verificat" in renderer.page_text(0)
            assert "Verificat" in renderer.page_text(2)
        finally:
            renderer.close()
        assert source.read_bytes() == data
        return "Joined report pages 4 and 5 by Backspace, edited a tagged table header and body cell, and verified the relocated MCR and annotation references after reopening"

    if rep.ok:
        rep.run("Cross-page Backspace and tagged table cell", check_cross_page_and_cells)

    def check_table_growth(line_count=12):
        import time
        from threading import Event

        import pikepdf
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QApplication

        from .core.renderer import PageRenderer
        from .edit.flow_annotations import _parent_tree_entries, _tagged_reference, page_marked_ids
        from .edit.reflow_structure import marked_objects
        from .edit.tagged_sections import tagged_document, write_tagged_section
        from .ui.tagged_editor import TaggedEditor
        from .ui.tasks import TaskRunner

        data = source.read_bytes()
        cancel = Event()
        section = tagged_document(data, 0, cancel)
        cell = next(i for i, p in enumerate(section.paragraphs)
                    if p.source.page == 0 and p.marker == 26 and p.cell)
        app = QApplication.instance() or QApplication([])
        tasks = TaskRunner()
        editor = TaggedEditor(None, source, section, tasks.submit)
        editor.show()
        app.processEvents()
        output = work / ("tagged-report-tall-row.pdf" if line_count > 12 else "tagged-report-table-growth.pdf")
        try:
            cursor = QTextCursor(editor.editor.document().findBlockByNumber(cell))
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            editor.editor.setTextCursor(cursor)
            additions = [f"Verificare suplimentara {i:03d}." for i in range(line_count)]
            editor.editor.insertPlainText("\n" + "\n".join(additions))
            deadline = time.monotonic() + 20
            while not editor.preview.isVisible() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            assert editor.preview.isVisible(), editor.status.text()
            assert editor.preview.widget().layout().count() == (4 if line_count == 12 else 6)
            values, joins, images = editor.edits()
            assert write_tagged_section(section, values, output, cancel, joins, images)
        finally:
            editor.reject()
            tasks.shutdown()

        result = output.read_bytes()
        with pikepdf.open(source) as prior, pikepdf.open(output) as saved:
            added = 1 if line_count == 12 else 2
            assert len(saved.pages) == len(prior.pages) + added
            assert 26 not in marked_objects(result, 0)
            assert all(marked_objects(result, i)[26] for i in range(1, added + 1))
            assert sum(len(p.obj.get("/Annots", ())) for p in prior.pages) == sum(
                len(p.obj.get("/Annots", ())) for p in saved.pages)
            entries = _parent_tree_entries(saved)
            pages = list(saved.pages)
            owners = [entries[pages[i].obj.StructParents][26].objgen for i in range(1, added + 1)]
            assert len(set(owners)) == 1
            for page in pages:
                assert all(entries[page.obj.StructParents][i] is not None for i in page_marked_ids(page))
                for annotation in page.obj.get("/Annots", ()):
                    if "/StructParent" in annotation:
                        assert _tagged_reference(entries, annotation, page.obj)
        renderer = PageRenderer(result)
        try:
            assert "Referrer-Policy" not in renderer.page_text(0)
            following = renderer.page_text(1)
            assert "Referrer-Policy" in following and "Apsent" in following
            combined = "\n".join(renderer.page_text(i) for i in range(1, added + 1))
            assert all(combined.count(text) == 1 for text in additions)
        finally:
            renderer.close()
        assert source.read_bytes() == data
        return f"Previewed and reopened {line_count} added lines across {added} continuation page(s) with one structure owner, neighboring cell and tagged annotations"

    if rep.ok:
        rep.run("Live tagged table growth and pagination", check_table_growth)


    if rep.ok:
        rep.run("Oversized tagged row spans multiple pages", lambda: check_table_growth(135))

    def check_page_local_mcid():
        from threading import Event
        import pikepdf
        from .edit.flow_annotations import _parent_tree_entries, page_marked_ids
        from .edit.tagged_sections import tagged_document, write_tagged_section

        data = source.read_bytes()
        section = tagged_document(data, 3, Event())
        index = next(i for i, p in enumerate(section.paragraphs)
                     if p.source.page == 3 and p.cell and p.marker == 3)
        values = [p.text for p in section.paragraphs]
        values[index] += "\n" + "\n".join(f"Test {i:03d}" for i in range(135))
        output = work / "report-page-four-mcid.pdf"
        assert write_tagged_section(section, values, output, Event())
        with pikepdf.open(output) as saved:
            entries = _parent_tree_entries(saved)
            assert len(saved.pages) >= 7
            for page in saved.pages:
                assert all(entries[page.obj.StructParents][i] is not None for i in page_marked_ids(page))
        assert source.read_bytes() == data
        return "Expanded a fourth-page cell with repeated page-local MCIDs and reopened its valid structure tree"

    if rep.ok:
        rep.run("Report page 4 uses page-local MCIDs during pagination", check_page_local_mcid)

    def check_project_roundtrip():
        import io
        import time
        from threading import Event

        import pikepdf
        from PIL import Image
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QTextCursor
        from PySide6.QtWidgets import QApplication

        from .edit.tagged_sections import tagged_document, write_tagged_section
        from .services.recent import RecentFiles
        from .ui.main_window import MainWindow
        from .ui.tagged_editor import TaggedEditor

        data = source.read_bytes()
        section = tagged_document(data, 0, Event())
        app = QApplication.instance() or QApplication([])
        window = MainWindow(recent=RecentFiles(work / "project-recent.json"))
        window.show()
        project = work / "roundtrip.n1cepdf"
        output = work / "project-export.pdf"
        editor = TaggedEditor(window, source, section, window.runner.submit)
        editor.project_path = project
        p = next(i for i, p in enumerate(section.paragraphs) if p.source.page == 0 and p.marker == 12)
        cursor = QTextCursor(editor.editor.document().findBlockByNumber(p))
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        editor.editor.setTextCursor(cursor)
        image = io.BytesIO()
        Image.new("RGB", (45, 32), "#274867").save(image, "PNG")
        editor.add_picture(image.getvalue())
        editor.save_project()
        assert project.is_file()
        expected = editor.snapshot_draft()
        editor.close()
        errors, complete = [], []
        timer = QTimer(window)

        def resume():
            active = app.activeModalWidget()
            if not isinstance(active, TaggedEditor):
                return
            timer.stop()
            try:
                assert active.snapshot_draft() == expected
                run = next(i for i, p in enumerate(section.paragraphs) if p.source.page == 2 and p.marker == 3)
                cursor = QTextCursor(active.editor.document().findBlockByNumber(run))
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
                cursor.insertText(" Project round trip.")
                values, joins, images = active.edits()
                assert images and write_tagged_section(active.section, values, output, Event(), joins, images)
                active.save_project()
                complete.append(True)
            except Exception as exc:
                errors.append(exc)
            finally:
                active.reject()

        timer.timeout.connect(resume)
        timer.start(25)
        try:
            window.open_path(project)
            deadline = time.monotonic() + 20
            while not complete and not errors and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(.02)
            if errors:
                raise errors[0]
            assert complete
        finally:
            timer.stop()
            window.close()
        with pikepdf.open(output) as pdf:
            assert "/StructTreeRoot" in pdf.Root
            assert sum(len(p.obj.get("/Annots", ())) for p in pdf.pages) == 8
        assert source.read_bytes() == data
        return "Saved a tagged editing project, reopened from the main window, resumed editing, and exported a fresh tagged PDF"

    if rep.ok:
        rep.run("Editing project reopens and exports tagged report", check_project_roundtrip)
