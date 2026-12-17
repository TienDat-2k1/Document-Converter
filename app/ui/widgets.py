"""Shared labels, controls and styling for the desktop workspace."""
from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QComboBox, QFormLayout, QFrame, QLabel, QMenu, QSizePolicy, QToolButton, QVBoxLayout


FORMATS = {
    "docx": ("Word (.docx)", "Word (.docx)"),
    "xlsx": ("Excel (.xlsx)", "Excel (.xlsx)"),
    "csv": ("Bảng CSV (.csv)", "CSV table (.csv)"),
    "txt": ("Văn bản (.txt)", "Text (.txt)"),
    "json": ("Dữ liệu (.json)", "Data (.json)"),
    "png": ("Ảnh PNG (.png)", "PNG image (.png)"),
    "jpg": ("Ảnh JPEG (.jpg)", "JPEG image (.jpg)"),
    "tiff": ("Ảnh TIFF (.tiff)", "TIFF image (.tiff)"),
    "pdf": ("PDF dạng ảnh (.pdf)", "Image PDF (.pdf)"),
    "searchable": ("PDF có thể tìm kiếm (.pdf)", "Searchable PDF (.pdf)"),
}


class RecognitionLanguage(QComboBox):
    def __init__(self, translate, value):
        super().__init__()
        self.setEditable(True)
        self.setInsertPolicy(self.InsertPolicy.NoInsert)
        self.addItem(translate("Tiếng Việt và tiếng Anh", "Vietnamese and English"), "vie+eng")
        self.addItem(translate("Tiếng Việt", "Vietnamese"), "vie")
        self.addItem(translate("Tiếng Anh", "English"), "eng")
        self.setText(value)
        self.lineEdit().setPlaceholderText(translate("Tiếng Việt và tiếng Anh", "Vietnamese and English"))
        self.setAccessibleName(translate("Ngôn ngữ nhận dạng", "Recognition language"))
        self.setToolTip(translate("Chọn ngôn ngữ trong tài liệu. Có thể nhập mã của các gói nhận dạng đã cài trên máy.",
                                  "Choose the document language. You can also enter codes for installed offline models."))

    def setText(self, value):
        index = self.findData(value)
        self.setCurrentIndex(index)
        if index < 0:
            self.setEditText(value)

    def text(self):
        text = self.currentText().strip()
        index = self.findText(text)
        return self.itemData(index) if index >= 0 else text


def label(text, role="muted", *, wrap=False):
    widget = QLabel(text)
    widget.setObjectName(role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    return widget


def card(title=None):
    panel = QFrame()
    panel.setObjectName("card")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(16, 13, 16, 14)
    layout.setSpacing(9)
    if title:
        layout.addWidget(label(title, "section"))
    return panel, layout


def form_layout():
    form = QFormLayout()
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setHorizontalSpacing(14)
    form.setVerticalSpacing(8)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return form


def menu_button(text, actions):
    button = QToolButton()
    button.setText(text)
    button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    menu = QMenu(button)
    for title, handler in actions:
        menu.addAction(title, handler)
    button.setMenu(menu)
    button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    return button


def localized_error(message, translate):
    known = {
        "Enter the correct PDF password.": "Nhập đúng mật khẩu PDF trong phần Thiết lập nâng cao.",
        "The source is not a PDF with pages.": "Tệp nguồn không có trang PDF hợp lệ.",
        "Select exactly one source PDF.": "Chọn đúng một tệp PDF cho thao tác này.",
        "Select a region on the preview first.": "Hãy chọn vùng xử lý trong cửa sổ xem trước.",
        "The result must have at least one page.": "Kết quả phải giữ lại ít nhất một trang.",
        "Enter watermark text.": "Hãy nhập nội dung đóng dấu.",
        "Choose two PDFs to compare.": "Chọn hai PDF để so sánh.",
        "No pages match the selection.": "Không có trang phù hợp với lựa chọn.",
        "No embedded images found on the selected pages.": "Các trang đã chọn không có ảnh nhúng.",
        "Choose a watermark image.": "Chọn ảnh dùng làm dấu.",
        "Enter text to place on the page.": "Nhập nội dung chữ cần chèn.",
        "Include {n} in the numbering format and choose a positive font size.":
            "Định dạng số trang cần có {n} và cỡ chữ phải lớn hơn 0.",
        "Enter different open and owner passwords.": "Nhập hai mật khẩu khác nhau cho người đọc và chủ sở hữu.",
        "Use passwords of at most 40 UTF-8 bytes.": "Mỗi mật khẩu dài tối đa 40 byte UTF-8.",
        "Supply a valid password for an encrypted PDF.": "Chọn PDF đã mã hóa và nhập mật khẩu hợp lệ trong thiết lập nâng cao.",
        "Select metadata fields to remove.": "Chọn ít nhất một trường metadata cần xóa.",
        "Invalid OCR language code.": "Mã ngôn ngữ nhận dạng không hợp lệ.",
        "No Text, Table or Image regions are selected on the requested pages.":
            "Chưa có vùng Văn bản, Bảng hoặc Hình ảnh trên các trang yêu cầu.",
        "Review supports up to 100 pages per job. Select a page range.":
            "Mỗi lần kiểm tra hỗ trợ tối đa 100 trang. Hãy nhập phạm vi trang cần kiểm tra.",
        "Page exceeds the pixel limit. Choose a lower DPI.": "Trang vượt giới hạn kích thước ảnh. Hãy giảm DPI.",
        "Page exceeds the preview pixel limit.": "Trang vượt giới hạn kích thước ảnh xem trước.",
        "This PDF page has no visible area.": "Trang PDF này không có nội dung hiển thị.",
        "Insufficient free space in the output directory.": "Thư mục lưu kết quả không còn đủ dung lượng.",
        "Unsupported source format.": "Định dạng tệp nguồn chưa được hỗ trợ.",
        "Unsupported output format.": "Định dạng đầu ra chưa được hỗ trợ.",
        "Add at least one extraction field.": "Hãy thêm ít nhất một trường trích xuất.",
        "Invalid extraction page or region JSON.": "Số trang hoặc dữ liệu JSON của vùng trích xuất không hợp lệ.",
    }
    if message.startswith("Invalid page selection."):
        count = message.split(" to ", 1)[-1].split(",", 1)[0]
        return translate(f"Phạm vi trang không hợp lệ. Nhập trang từ 1 đến {count}, ví dụ 1,3-5.", message)
    if message.startswith("Missing offline model:"):
        filename = message.split(": ", 1)[1].split(" in ", 1)[0]
        return translate(f"Thiếu tệp nhận dạng ngoại tuyến {filename} trong thư mục models/tessdata.", message)
    return translate(known.get(message, message), message)


def line_icon(name, color):
    """Draw simple monochrome icons at each desktop scale."""
    icon = QIcon()
    for scale in (1, 2, 3):
        size = 18 * scale
        image = QPixmap(QSize(size, size))
        image.setDevicePixelRatio(scale)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(color), 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                            Qt.PenJoinStyle.RoundJoin))

        def path(*points):
            for first, second in zip(points, points[1:]):
                painter.drawLine(QPointF(*first), QPointF(*second))

        def box(x, y, width, height):
            painter.drawRoundedRect(QRectF(x, y, width, height), 1.4, 1.4)

        if name == "home":
            path((2, 8), (9, 2.2), (16, 8))
            path((4, 7), (4, 15.7), (7, 15.7), (7, 11), (11, 11), (11, 15.7), (14, 15.7), (14, 7))
        elif name in {"word", "excel", "pdf", "search", "templates"}:
            path((11, 2), (14.5, 5.5), (14.5, 15.8), (3.5, 15.8), (3.5, 2), (11, 2), (11, 5.5), (14.5, 5.5))
            if name == "excel":
                box(6, 8, 6, 5)
                path((9, 8), (9, 13))
                path((6, 10.5), (12, 10.5))
            elif name == "search":
                painter.drawEllipse(QRectF(6, 7, 4.5, 4.5))
                path((10, 11), (12, 13))
            elif name == "pdf":
                path((6, 11), (8, 13), (12, 8.5))
            else:
                path((6, 8), (12, 8))
                path((6, 11.3), (11, 11.3))
        elif name == "ocr":
            for x, y, dx, dy in ((2.5, 2.5, 1, 1), (15.5, 2.5, -1, 1), (2.5, 15.5, 1, -1), (15.5, 15.5, -1, -1)):
                path((x + 4 * dx, y), (x, y), (x, y + 4 * dy))
            path((4.5, 9), (13.5, 9))
        elif name == "image":
            box(2.5, 3, 13, 12)
            painter.drawEllipse(QRectF(5, 5.5, 2.2, 2.2))
            path((3, 13), (7, 9.5), (9.5, 12), (12, 8), (15.5, 11.5))
        elif name in {"batch", "folder"}:
            path((2, 14.5), (2, 4), (7, 4), (9, 6), (15.7, 6), (15.7, 14.5), (2, 14.5))
            if name == "batch":
                path((6, 10), (12, 10))
        elif name == "history":
            painter.drawEllipse(QRectF(2.5, 2.5, 13, 13))
            path((9, 5), (9, 9), (12, 10.5))
        elif name == "settings":
            for y, x in ((4, 6), (9, 12), (14, 7)):
                path((2.5, y), (15.5, y))
                path((x, y - 2), (x, y + 2))
        elif name == "plus":
            path((9, 4), (9, 14))
            path((4, 9), (14, 9))
        elif name == "preview":
            path((2, 9), (5.5, 5.5), (9, 4), (12.5, 5.5), (16, 9), (12.5, 12.5), (9, 14), (5.5, 12.5), (2, 9))
            painter.drawEllipse(QRectF(7, 7, 4, 4))
        elif name == "arrow":
            path((4, 9), (14, 9), (10, 5))
            path((14, 9), (10, 13))
        elif name == "disclosed":
            path((5, 7), (9, 11), (13, 7))
        elif name == "disclosure":
            path((7, 5), (11, 9), (7, 13))
        painter.end()
        icon.addPixmap(image)
    return icon


def stylesheet(dark):
    if dark:
        bg, surface, text, muted, line = "#101A25", "#172535", "#F0F5F8", "#B1C1CE", "#3A4D60"
        tint, accent, hover, danger = "#153B37", "#77D3B8", "#146856", "#FFB0B5"
        progress = "#236B60"
    else:
        bg, surface, text, muted, line = "#F2F5F5", "#FFFFFF", "#1C303A", "#526773", "#D5E0E2"
        tint, accent, hover, danger = "#E8F4EF", "#116A58", "#085748", "#AA3542"
        progress = "#91D6C3"
    return f"""
        QWidget {{ color: {text}; font-family: 'Segoe UI'; font-size: 13px; }}
        QMainWindow, QDialog, QScrollArea, QWidget#workspace {{ background: {bg}; }}
        QFrame#card, QFrame#footer {{ background: {surface}; border: 1px solid {line}; border-radius: 12px; }}
        QWidget#sidebar, QListWidget#navigation {{ background: #132831; }}
        QLabel#brand {{ color: #F1FBF9; font-size: 20px; font-weight: 700; }}
        QLabel#railLabel {{ color: #A8C6CA; font-size: 12px; }}
        QLabel#title {{ font-size: 29px; font-weight: 700; }}
        QLabel#section {{ font-size: 15px; font-weight: 650; }}
        QLabel#muted {{ color: {muted}; }}
        QLabel#summary {{ color: {accent}; font-weight: 600; }}
        QListWidget#navigation {{ border: 0; padding: 0; outline: 0; color: #D4E6E8; }}
        QListWidget#navigation::item {{ padding: 6px 9px; border-radius: 7px; }}
        QListWidget#navigation::item:hover {{ background: #203D48; }}
        QListWidget#navigation::item:selected {{ background: #214C48; color: #E6FFF4; font-weight: 650; }}
        QListWidget#navigation::item:focus {{ border: 1px solid #8BD9C8; }}
        QListWidget#navigation QScrollBar:vertical {{ background: #132831; width: 5px; }}
        QListWidget#navigation QScrollBar::handle {{ background: #56757B; }}
        QPushButton, QToolButton, QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit, QTextBrowser,
        QTableWidget, QListWidget, QListView, QTreeWidget#pdfTools, QMenu, QComboBox QAbstractItemView {{
            background: {surface}; border: 1px solid {line}; border-radius: 7px;
            selection-background-color: {tint}; selection-color: {text};
        }}
        QTreeWidget#pdfTools::item {{ background: {surface}; color: {text}; padding: 3px; }}
        QTreeWidget#pdfTools::item:hover {{ background: {bg}; }}
        QTreeWidget#pdfTools::item:selected {{ background: {tint}; color: {accent}; }}
        QTreeWidget#pdfTools:focus {{ border-color: {accent}; }}
        QPushButton, QToolButton, QLineEdit, QComboBox, QAbstractSpinBox {{ min-height: 23px; padding: 3px 9px; }}
        QToolButton {{ padding-right: 21px; }}
        QPushButton:hover, QToolButton:hover, QComboBox:hover, QAbstractSpinBox:hover {{ border-color: {accent}; background: {tint}; }}
        QPushButton:focus, QToolButton:focus, QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus,
        QCheckBox:focus, QListWidget#sources:focus {{ border: 1px solid {accent}; }}
        QPushButton:disabled, QToolButton:disabled, QLineEdit:disabled, QComboBox:disabled, QAbstractSpinBox:disabled {{
            color: {muted}; background: {bg}; }}
        QPushButton#primary {{ background: #116A58; border-color: #116A58; color: #FFFFFF;
                               font-weight: 650; padding: 5px 13px; }}
        QPushButton#primary:hover {{ background: {hover}; }}
        QPushButton#primary:focus {{ border: 2px solid #63C6AA; padding: 4px 12px; }}
        QPushButton#primary:disabled {{ color: {muted}; background: {line}; border-color: {line}; }}
        QPushButton#danger:enabled {{ color: {danger}; }}
        QPushButton#homecard {{ min-height: 50px; text-align: left; font-weight: 600; padding-left: 15px; }}
        QPushButton#disclosure {{ text-align: left; font-weight: 600; }}
        QPushButton#disclosure:checked {{ background: {tint}; border-color: {accent}; }}
        QPushButton#mode:checked {{ background: {tint}; color: {accent}; border-color: {accent}; font-weight: 650; }}
        QCheckBox {{ spacing: 7px; padding: 2px; border: 1px solid transparent; }}
        QCheckBox:disabled {{ color: {muted}; }}
        QListWidget#sources {{ padding: 4px; background: {bg}; }}
        QListWidget#sources[empty="true"] {{ border: 1px dashed {muted}; background: {tint}; }}
        QListWidget#sources::item {{ padding: 7px; border-radius: 5px; }}
        QHeaderView::section {{ background: {bg}; border: 0; padding: 6px; font-weight: 600; }}
        QTableWidget {{ alternate-background-color: {bg}; gridline-color: {line}; }}
        QTabBar::tab {{ padding: 7px 11px; background: {bg}; }}
        QTabBar::tab:selected {{ background: {tint}; color: {accent}; }}
        QSplitter::handle {{ background: {line}; }}
        QProgressBar {{ background: {bg}; border: 1px solid {line}; border-radius: 4px; text-align: center; }}
        QProgressBar::chunk {{ background: {progress}; border-radius: 3px; }}
        QScrollBar:vertical {{ background: {bg}; width: 10px; }}
        QScrollBar:horizontal {{ background: {bg}; height: 10px; }}
        QScrollBar::handle {{ background: {line}; border-radius: 4px; min-height: 25px; min-width: 25px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
        QMenu::item {{ padding: 7px 18px; }}
        QMenu::item:selected {{ background: {tint}; }}
        QToolTip {{ color: {text}; background: {surface}; border: 1px solid {line}; padding: 4px; }}
    """
