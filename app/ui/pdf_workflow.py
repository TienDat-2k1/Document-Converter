"""Coordinate inspection, reversible editing, staged preview and confirmed publication."""
from collections import Counter, defaultdict
from dataclasses import replace
import re

from PySide6.QtCore import QStringListModel
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QListView, QMessageBox, QVBoxLayout

from app.core.models import DocumentError
from app.engines.pdf_inspection import candidates, inspect_source
from app.services.pdf_export import prepare_export
from app.services.pdf_plan import PageRef, page_groups, page_order
from app.services.toolkit import validate_sources
from app.ui.pdf_organizer import PageOrganizer
from app.ui.results import Results
from app.ui.widgets import label


BATCH_TOOLS = {"split", "extract", "delete", "rotate", "reorder", "reverse", "number", "watermark", "image_mark",
               "header", "footer", "resize", "compress", "protect", "unlock", "metadata", "text", "images", "info"}


class PdfWorkflow:
    def __init__(self, window):
        self.window = window
        self.panel = window.pdf_tools
        self.t = window.t
        self.op = self.panel.op
        self.sources = window.sources.paths()
        self.password = window.password.text()
        self.directory = window.last_output
        self.settings = self.panel.options()
        self.region = window.region
        self.selection = window.pages.text().strip()
        if self.op in {"redact", "crop"} and not self.selection and window.region_page:
            self.selection = str(window.region_page)
        self.angle, self.text = self.panel.angle.currentData(), self.panel.label.text()
        self.info = {}

    @property
    def batches(self):
        return [[source] for source in self.sources] if self.op in BATCH_TOOLS else [self.sources]

    def start(self):
        w, t = self.window, self.t
        if self.op == "searchable":
            if len(self.sources) != 1:
                w.error("Select exactly one source PDF.")
                return
            from app.ui.window import NAVIGATION
            w.nav.setCurrentRow(next(i for i, entry in enumerate(NAVIGATION) if entry[0] == "search"))
            w.sources.add_paths(self.sources)
            w.password.setText(self.password)
            return
        try:
            for batch in self.batches:
                validate_sources(self.op, batch, self.settings)
            if self.op == "organize" and len(self.sources) != 1:
                raise DocumentError(t("Chọn một PDF gốc rồi dùng Chèn sau trong lưới trang.",
                                      "Choose a base PDF, then use Insert after in the grid."))
        except DocumentError as error:
            w.error(str(error))
            return
        self.inspect(self.sources, self.choose)

    def inspect(self, sources, done):
        def read(worker):
            info = {}
            for n, path in enumerate(sources, 1):
                stat = path.stat()
                info[path] = inspect_source(path, self.password, allow_locked=self.op == "info")
                info[path]["mtime"] = stat.st_mtime_ns
                worker.update(n, len(sources))
            return info
        def receive(info):
            self.info.update(info)
            done()
        self.window.start(read, receive)

    def choose(self):
        if self.op == "organize":
            self.organize()
        elif self.op in {"blanks", "duplicates"}:
            self.window.start(lambda worker: candidates(self.sources[0], self.password, self.op, worker.stop, worker.update),
                              self.review_candidates)
        else:
            self.prepare()

    def review_candidates(self, found):
        t = self.t
        if not found:
            self.window.status.setText(t("Không tìm thấy trang phù hợp.", "No candidate pages found."))
            return
        self.organize(found)

    def organize(self, found=None):
        w, t = self.window, self.t
        path = self.sources[0]
        ident = path, self.info[path]["mtime"], self.password, self.op
        cached = self.panel.session
        if cached and cached[0] == ident:
            grid = cached[1]
            grid.closed = False
        else:
            if cached:
                cached[1].deleteLater()
            grid = PageOrganizer((PageRef(path, i) for i in range(self.info[path]["pages"])), self.password, t, w)
            self.panel.session = ident, grid
            if found:
                grid.select_rows([n-1 for n, _ in found])
                message = (t("Đã chọn các trang có thể xóa. Kiểm tra rồi nhấn Xóa để áp dụng.",
                             "Candidates are selected. Inspect them, then choose Delete to remove them."))
                pairs = ", ".join(f"{n} ≈ {first}" if first else str(n) for n, first in found[:30])
                grid.layout().insertWidget(0, label(f"{message}   {pairs}", wrap=True))
        if grid.exec() != QDialog.DialogCode.Accepted:
            self.panel.session = None
            grid.deleteLater()
            return
        self.op = "organize"
        self.settings = replace(self.settings, order=grid.pages)
        self.sources = list(dict.fromkeys([path, *(p.source for p in grid.pages if p.source)]))
        additional = self.sources[1:]
        if additional:
            self.inspect(additional, self.prepare)
        else:
            self.prepare()

    def prepare(self):
        w, t = self.window, self.t
        notices = []
        if self.op not in {"images", "text", "info", "compare"} and any(i.get("signed") for i in self.info.values()):
            notices.append(t("PDF có dấu hiệu chứa chữ ký số. Chỉnh sửa có thể làm mất hiệu lực chữ ký trên bản xuất.",
                             "A PDF has a signature indicator. Editing can invalidate signatures in the exported copy."))
        if self.op != "protect" and any(i["encrypted"] for i in self.info.values()):
            notices.append(t("Các tệp xuất được lưu dưới dạng không mã hóa.", "The exported files will be unencrypted."))
        if self.op == "redact":
            notices.append(t("Bản đã che được dựng từ ảnh 200 dpi của tất cả các trang. Lớp chữ, liên kết, biểu mẫu, "
                             "chú thích, bookmark và metadata sẽ bị loại bỏ.",
                             "Redaction renders all pages at 200 dpi. Text layers, links, forms, annotations, bookmarks and metadata are removed."))
        if self.op == "resize":
            notices.append(t("Chú thích trên trang đổi khổ được đưa vào nội dung in. Hãy kiểm tra vị trí liên kết và ô biểu mẫu trong bản xem trước.",
                             "Annotations on resized pages become printed content. Check link and field placement in the preview."))
        if self.op in {"organize", "split", "extract", "merge", "delete", "reorder", "reverse"}:
            notices.append(t("Liên kết hoặc bookmark đến trang bị loại sẽ mất đích. Tệp đính kèm và cấu trúc cấp tài liệu "
                             "của PDF chèn hoặc phần tách có thể không được chuyển.",
                             "Destinations on removed pages are lost. Attachments and document-level structures from inserted or split PDFs may be omitted."))
        if notices and QMessageBox.question(w, t("Kiểm tra bản xuất", "Review export"), "\n\n".join(notices),
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Ok:
            return
        def stage(worker):
            for path, info in self.info.items():
                stat = path.stat()
                if (stat.st_size, stat.st_mtime_ns) != (info["bytes"], info["mtime"]):
                    raise DocumentError(t("Tệp nguồn đã thay đổi. Mở lại bản xem trước.", "Source changed. Reopen the preview."))
            prepared = prepare_export(self.op, self.batches, self.directory, self.selection, self.password,
                                      self.region, self.angle, self.text, self.settings, worker.stop, worker.update)
            try:
                self.preview_summary = self.summary(prepared.sources)
                return prepared
            except BaseException:
                prepared.discard()
                raise
        w.start(stage, self.preview)

    def summary(self, source_by_file):
        t = self.t
        files = list(source_by_file)
        counts = {path: info["pages"] for path, info in self.info.items()}
        summary = [str(self.directory / files[0].name)]
        if len(files) > 1:
            summary.append(t(f"{len(files)} tệp đầu ra", f"{len(files)} output files"))
        if any((self.directory / p.name).exists() for p in files):
            summary.append(t("Trùng tên. Bản xuất sẽ tự thêm số thứ tự.", "Name conflict. Export will add a numeric suffix."))
        self.order = []
        by_source = defaultdict(list)
        for file, path in source_by_file.items():
            by_source[path].append(file)
        total_before = total_added = total_removed = total_changed = 0
        for batch in self.batches if self.op not in {"compare", "images", "text", "info"} else ():
            source = batch[0]
            groups = page_groups(self.op, self.selection, counts[source], self.settings)
            order = page_order(self.op, batch, counts, groups, self.settings)
            outputs = by_source[source]
            if self.op == "split":
                # Match the writer's original split filenames even when multiple input stems collide.
                split_names = {re.sub(r" \(\d+\)$", "", p.stem): p.name for p in outputs}
                for n, group in enumerate(groups, 1):
                    name = (f"{source.stem}-{group[0]+1:04d}" if self.settings.split == "pages"
                            else f"{source.stem}-part-{n:04d}")
                    self.order.extend((split_names[name], j, PageRef(source, i)) for j, i in enumerate(group, 1))
            else:
                self.order.extend((outputs[0].name, i, p) for i, p in enumerate(order, 1))
            before = Counter((path, i) for path in (batch if self.op == "merge" else [source]) for i in range(counts[path]))
            after = Counter((ref.source, ref.index) for ref in order)
            added, removed = sum((after-before).values()), sum((before-after).values())
            changed = 0
            if self.op in {"rotate", "redact", "number", "crop", "header", "footer", "image_mark", "watermark", "resize"}:
                changed = len(groups[0])
            elif self.op in {"organize", "reorder", "reverse"}:
                changed = sum(p.source == source and (p.rotation != 0 or p.index != i) for i, p in enumerate(order))
            total_before += sum(before.values())
            total_added += added
            total_removed += removed
            total_changed += changed
        if self.order:
            summary.append(t(f"{total_before} → {len(self.order)} trang · thêm {total_added}, bỏ {total_removed}, đổi {total_changed}",
                             f"{total_before} → {len(self.order)} pages · {total_added} added, {total_removed} removed, {total_changed} changed"))
        if self.op == "compress":
            a, b = sum(info["bytes"] for info in self.info.values()), sum(p.stat().st_size for p in files)
            summary.append(t(f"{a:,} → {b:,} byte · giảm {100*(1-b/a):.1f}%",
                             f"{a:,} → {b:,} bytes · reduction {100*(1-b/a):.1f}%"))
        return "\n".join(summary)

    def show_order(self):
        t = self.t
        dialog = QDialog(self.window)
        dialog.setWindowTitle(t("Trang kết quả ← trang gốc", "Output page ← source page"))
        view = QListView(dialog)
        rows = [f"{name} · {i}  ←  " + (f"{ref.source.name} · {ref.index+1}" if ref.source else t("Trang trắng", "Blank"))
                for name, i, ref in self.order]
        view.setModel(QStringListModel(rows, view))
        layout = QVBoxLayout(dialog)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.resize(480, 460)
        dialog.exec()

    def preview(self, prepared):
        w = self.window
        output_password = self.settings.user_password if self.op == "protect" else ""
        dialog = Results(list(prepared.sources), self.sources, self.password, prepared.sources, self.preview_summary, self.t, w, preview=True,
                         output_password=output_password, page_summary=self.show_order if self.order else None)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        def finish(worker):
            if accepted:
                return prepared.publish(worker.stop)
        def done(result):
            if accepted:
                w.result_pdf_password = output_password
                w.outputs(result)
            else:
                w.status.setText(self.t("Đã quay lại chỉnh sửa.", "Returned to editing."))
        w.start(finish, done, "pdf" if accepted else None, len(self.sources), sources=self.sources,
                password=self.password, cleanup=prepared.discard)
