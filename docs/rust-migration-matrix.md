# Rust migration matrix

Python reference: local 1.2.1 checkpoint `23c2cee`. Rust engine: `cdf20ae`.

| Feature | Python implementation | Rust implementation and entry | Undo / save / reopen | Automated coverage | Status |
|---|---|---|---|---|---|
| Continuous text | `structured_text`, `document_editor` | `Editor` and a single `RichEdit` on the document canvas | Yes / project and editable PDF / yes | Cross-paragraph input, history, repeat export | Verified |
| Nested PDF text and images | `text_inventory`, `nested_text` | `n1ce-pdf/import`, Open PDF and Import Review | Once imported / yes / yes | Nested Form fixture | Verified |
| PDF export | `writer`, `file_manager` | `n1ce-pdf/export`, Export PDF | Document history / atomic / attachment verification | Content comparison and invalid page regression | Verified |
| Image placement | `flow_image`, `image_anchors` | Image atoms and exclusion ranges, image context menu | Yes / yes / yes | Shared history and layout tests | Partial |
| Links | `flow_annotations` | Imported URI ranges and exported annotations | Range edits / supported URIs / yes | Ordinary and tagged link fixtures | Partial |
| Tables | `structured_text`, tagged table reflow | Ruled-grid import, Insert → Table, shared layout and editable PDF export | Yes / project + PDF / yes | Merged cells and tall row PDF round trip | Partial |
| Forms | Form controller | Pages → Form fields; view and fill checkboxes in a physical PDF | separate copy / incremental / yes | checked/cleared pixels, protected and shared widgets, packaged self-test | Partial |
| OCR | `n1cepdf/ocr` | Local Tesseract via Open PDF import | Editable output / yes / yes | TSV fixture and bundled runtime smoke | Partial |
| Local preferences | `n1cepdf/services` and UI | Core settings and desktop settings dialog | — / persisted / yes | Profile persistence test | Partial |

## Python 1.2.1 desktop action inventory

Source: MainWindow._make_actions, MainWindow._make_menus and edit_tools.TOOLS at the local checkpoint. Each row identifies the original entry and the corresponding user workflow. “Partial” includes different storage semantics or outstanding behavioral comparisons. The separate dialogs and backend inventory below is still under acceptance.

| Python menu / command | Python source and handler | Rust entry / location | Undo / save / reopen | Evidence | Status |
|---|---|---|---|---|---|
| File Home | `n1cepdf/ui/main_window.py` · `self.show_file_home` | Workspace::backstage / tab bar | — | Pending comparison | Implemented |
| Open… | `n1cepdf/ui/main_window.py` · `self.open_dialog` | Workspace::backstage / tab bar | — | Pending comparison | Implemented |
| Save | `n1cepdf/ui/main_window.py` · `self.save` | N1ceApp::save_project / File | document history / n1pdf / yes | project round trip; original PDF overwrite semantics differ | Partial |
| Save As… | `n1cepdf/ui/main_window.py` · `self.save_as` | N1ceApp::save_project / File | document history / n1pdf / yes | project round trip; original PDF overwrite semantics differ | Partial |
| Close Document | `n1cepdf/ui/main_window.py` · `self.close_current` | Workspace::backstage / tab bar | — | Pending comparison | Implemented |
| Exit | `n1cepdf/ui/main_window.py` · `self.close` | Workspace::backstage / tab bar | — | Pending comparison | Implemented |
| Undo | `n1cepdf/ui/main_window.py` · `undo(` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Redo | `n1cepdf/ui/main_window.py` · `redo(` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Copy | `n1cepdf/ui/main_window.py` · `self.copy_text` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Paste | `n1cepdf/ui/main_window.py` · `self.paste` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Delete Selected | `n1cepdf/ui/main_window.py` · `self.delete_selected` | document_canvas, image context and Escape | — | Pending comparison | Partial |
| Cancel Operation | `n1cepdf/ui/main_window.py` · `self.cancel_edit` | document_canvas, image context and Escape | — | Pending comparison | Partial |
| Select All | `n1cepdf/ui/main_window.py` · `self.select_all` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Document Text | `n1cepdf/ui/main_window.py` · `show_document_text(` | N1ceApp::navigation / View | — | Unicode offsets; nested bookmarks, local actions; thumbnail sidebar incomplete | Partial |
| Continuous Editing… | `n1cepdf/ui/main_window.py` · `self.edit_document` | RichEdit / EditorModel / Home | yes / project + PDF / yes | desktop tests + packaged self-test | Partial |
| Properties Panel | `n1cepdf/ui/main_window.py` · `self.toggle_properties` | image_panel / selected image | — | Pending comparison | Partial |
| Zoom In | `n1cepdf/ui/main_window.py` · `view.zoom_by(1.25` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Zoom Out | `n1cepdf/ui/main_window.py` · `view.zoom_by(0.8` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Fit Width | `n1cepdf/ui/main_window.py` · `view.fit_width(` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Fit Page | `n1cepdf/ui/main_window.py` · `view.fit_page(` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Actual Size | `n1cepdf/ui/main_window.py` · `view.actual_size(` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Toggle Sidebar | `n1cepdf/ui/main_window.py` · `self.toggle_sidebar` | N1ceApp::navigation / View | — | Unicode offsets; nested bookmarks, local actions; thumbnail sidebar incomplete | Partial |
| Previous Page | `n1cepdf/ui/main_window.py` · `prev_page(` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Next Page | `n1cepdf/ui/main_window.py` · `next_page(` | source_canvas / Original PDF | — | page rendering and native window; shortcut comparison incomplete | Partial |
| Rotate Page | `n1cepdf/ui/main_window.py` · `rotate_current(90` | physical_pages_toolbar / Pages → edit_physical_page | source retained / atomic PDF copy / opens new tab | physical page order, inheritance, tagged link and reopen tests | Partial |
| Insert Page | `n1cepdf/ui/main_window.py` · `self.insert_page` | physical_pages_toolbar / Pages → edit_physical_page | source retained / atomic PDF copy / opens new tab | physical page order, inheritance, tagged link and reopen tests | Partial |
| Delete Page | `n1cepdf/ui/main_window.py` · `self.delete_page` | physical_pages_toolbar / Pages → edit_physical_page | source retained / atomic PDF copy / opens new tab | physical page order, inheritance, tagged link and reopen tests | Partial |
| Extract Pages… | `n1cepdf/ui/main_window.py` · `self.extract_pages` | physical_pages_toolbar / Pages → edit_physical_page | source retained / atomic PDF copy / opens new tab | physical page order, inheritance, tagged link and reopen tests | Partial |
| Merge PDFs… | `n1cepdf/ui/main_window.py` · `self.merge_pdfs` | physical_pages_toolbar / Pages → edit_physical_page | source retained / atomic PDF copy / opens new tab | physical page order, inheritance, tagged link and reopen tests | Partial |
| Search | `n1cepdf/ui/main_window.py` · `show_search(` | N1ceApp::navigation / View | — | Unicode offsets; nested bookmarks, local actions; thumbnail sidebar incomplete | Partial |
| Document Properties… | `n1cepdf/ui/main_window.py` · `self.show_properties` | Workspace::backstage / Info | — | Pending comparison | Partial |
| Распознать текст (OCR)… | `n1cepdf/ui/main_window.py` · `start_ocr(` | start_open / OCR profile; recognition during import | editable text / project + PDF / yes | TSV test; Tesseract packaged smoke | Partial |
| About N1cePDF | `n1cepdf/ui/main_window.py` · `self.show_about` | Workspace::backstage / tab bar | — | Pending comparison | Implemented |
| Browse / Select Text | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(browse)` | source_canvas / Original PDF; text selection in editor | — | Pending comparison | Partial |
| Select / Move Objects | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(select)` | document_canvas / Insert / image context | yes / project + PDF / yes | packaged image edit + export | Partial |
| Edit Text with Reflow | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(flow_text)` | RichEdit / editable document | yes / project + PDF / yes | cross-paragraph tests | Partial |
| Add Text | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(add_text)` | RichEdit / editable document | yes / project + PDF / yes | cross-paragraph tests | Partial |
| Edit Images | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(edit_images)` | document_canvas / Insert / image context | yes / project + PDF / yes | packaged image edit + export | Partial |
| Add Image | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(add_image)` | document_canvas / Insert / image context | yes / project + PDF / yes | packaged image edit + export | Partial |
| Highlight | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(highlight)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Underline | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(underline)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Strikethrough | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(strike)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Draw | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(draw)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Shapes | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(shapes)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Comment | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(comment)` | PDF annotation creation missing | — | Pending comparison | Missing |
| Erase / Remove Object | `n1cepdf/ui/edit_tools.py` · `MainWindow.set_tool(erase)` | document_canvas / Insert / image context | yes / project + PDF / yes | packaged image edit + export | Partial |

## Other acceptance areas

| Feature | Python reference | Rust command / UI | Undo / save / reopen | Check | Status |
|---|---|---|---|---|---|
| Tabs, duplicate path detection and unsaved close | main_window.MainWindow.open_path, close_tab | Workspace::open, close_tabs / tab bar | independent editor histories / project / session paths | tab_switch_and_file_menu_keep_dirty_document_selection_and_history | Partial |
| Recent files, pins and first-page previews | welcome, services.recent.RecentFiles | Workspace::backstage, Thumbnails::show / File | — / settings / yes | legacy_recent_list_migrates_without_changing_its_file; thumbnail visual comparison pending | Partial |
| Original continuous, single, two-page view | document_view / document_tab | source_canvas / View | — / original retained in project / yes | --workspace-test traverses originals; synthetic native window | Partial |
| Source font names, system matches and licensed embedding | font matching / text inventory | FontResolver, home_toolbar | yes / project + PDF / yes | generated spaces, export reopen; arbitrary embedded/CID reuse pending | Partial |
| Editable merged tables | tagged_editor, structured_text | insert_table, merge_table_cells, split_table_cell / Insert | yes / project + PDF / yes | --table-test: 7 and 8 source grids | Partial |
| Complex AcroForms and signature preservation during reflow | field_editor, flow_annotations, tagged_editor | original PDF view; import warning | source in project only | no native fill-and-reopen acceptance | Missing |
| Tagged reflow, ParentTree and PDF comments | tagged_project, tagged_editor, flow_annotations | source retained / import review | source in project; export reflows | exported tag tree unsupported | Missing |
| OCR language manager, range and cancellation | ocr_dialog | Settings / OCR import | — / recognized text / yes | language discovery only | Partial |
| Themes / restoration / recovery | theme and services/recent | settings dialog and Workspace | — / settings / named file tabs | settings schema + recent migration; crash recovery pending | Partial |
| User profiles, interface languages, performance | application preferences and new requirements | settings dialog | — / profile JSON / yes | English/Romanian interface, custom themes, recovery and shortcut profiles pending | Partial |
| Original installer upgrade | packaging/N1cePDF.iss | same AppId, install scope and Open With registry | existing data retained | upgrade over real 1.x awaits disposable Windows account | Partial |

| Physical copy guards | page_manager, main_window | source page toolbar / edit_physical_page | separate result PDF / input held in tab / reopen | signed-copy rejection, exact original prefix for rotation, logical references and native PDFium rendering | Implemented |
| Outline tree and metadata | sidebar / bookmarks, MainWindow.show_properties | source_info / Navigation → Bookmarks, File → Info | read-only properties of original PDF | nested duplicate outline titles and explicit and action destinations | Implemented |
