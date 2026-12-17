"""Point-based schematic of editable Word blocks with per-page formatting."""
from html import escape
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (QComboBox, QDoubleSpinBox, QGraphicsScene,
                               QGraphicsView, QHBoxLayout, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from app.exporters.word_layout import blocks, placement
from app.ui.widgets import form_layout


class WordPreview(QWidget):
    def __init__(self, translate):
        super().__init__()
        self.t = t = translate
        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.choices = QComboBox()
        self.choices.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.choices.setMinimumContentsLength(14)
        self.choices.currentIndexChanged.connect(self.select)
        self.fields = {}
        form = form_layout()
        form.addRow(t("Khối nội dung", "Content block"), self.choices)
        self.order = QSpinBox()
        form.addRow(t("Thứ tự đọc", "Reading order"), self.order)
        inputs = QHBoxLayout()
        for key, prefix, maximum, name in (
            ("x", "X", 3000, t("Tọa độ ngang (pt)", "Horizontal position (pt)")),
            ("y", "Y", 3000, t("Tọa độ dọc (pt)", "Vertical position (pt)")),
            ("size", "", 72, t("Cỡ chữ (pt)", "Font size (pt)")),
        ):
            spin = QDoubleSpinBox()
            spin.setRange(5 if key == "size" else 0, maximum)
            if prefix:
                spin.setPrefix(prefix + " ")
            else:
                spin.setSuffix(" pt")
            spin.setAccessibleName(name)
            spin.setToolTip(name)
            self.fields[key] = spin
            inputs.addWidget(spin)
        form.addRow(inputs)
        self.align = QComboBox()
        self.align.addItems([t("Trái","Left"),t("Giữa","Center"),t("Phải","Right"),t("Đều","Justify")])
        form.addRow(t("Căn đoạn","Alignment"), self.align)
        buttons = QHBoxLayout()
        self.flags = {}
        for key, text, name in (("bold", "B", t("Chữ đậm", "Bold")), ("italic", "I", t("Chữ nghiêng", "Italic")),
                                ("underline", "U", t("Gạch chân", "Underline"))):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setObjectName("mode")
            btn.setToolTip(name)
            btn.setAccessibleName(name)
            self.flags[key] = btn
            buttons.addWidget(btn)
        buttons.addStretch()
        apply = QPushButton(t("Áp dụng vào Word", "Apply to Word"))
        apply.setAutoDefault(False)
        apply.clicked.connect(self.apply)
        buttons.addWidget(apply)
        layout=QVBoxLayout(self)
        layout.addLayout(form)
        layout.addLayout(buttons)
        layout.addWidget(self.view)

    def load(self,page):
        self.page=page
        self.entries=blocks(page)
        self.order.setRange(1,max(1,len(self.entries)))
        self.choices.blockSignals(True)
        self.choices.clear()
        labels={"line":self.t("Đoạn","Paragraph"),"table":self.t("Bảng","Table"),"picture":self.t("Hình","Image")}
        for kind,i,value,_ in self.entries:
            self.choices.addItem(f"{labels[kind]} {i+1}  "+(value[:45] if kind=="line" else ""))
        self.choices.blockSignals(False)
        self.draw()
        self.select(0)

    def draw(self):
        self.scene.clear()
        self.scene.setSceneRect(0,0,*self.page.size)
        self.scene.setBackgroundBrush(Qt.GlobalColor.white)
        for kind,i,value,box in self.entries:
            x,y,w,h,edit=placement(self.page,kind,i,box)
            if kind=="picture":
                pix=QPixmap()
                pix.loadFromData(value[1])
                item=self.scene.addPixmap(pix.scaled(max(1,int(w)),max(1,int(h))))
            elif kind=="table":
                for (r,c),cell in value.cells.items():
                    sx=w/max(1,value.box[2]-value.box[0])
                    sy=h/max(1,value.box[3]-value.box[1])
                    left=x+(cell[0]-value.box[0])*sx
                    top=y+(cell[1]-value.box[1])*sy
                    self.scene.addRect(left,top,(cell[2]-cell[0])*sx,(cell[3]-cell[1])*sy)
                    from app.core.quality import cell_issues
                    source_style=value.word_styles.get((r,c),("",8,0,0))
                    style={"bold":bool(source_style[2]&16),"italic":bool(source_style[2]&2),"align":source_style[3],**edit}
                    if (r,c) not in value.verified and cell_issues(value,r,c):
                        style["warning"]=True
                    self.label(value.rows[r][c],left,top,(cell[2]-cell[0])*sx,style,source_style[1])
                continue
            else:
                size=self.page.line_styles[i][0].size if i<len(self.page.line_styles) and self.page.line_styles[i] else min(11,max(6,h*.84))
                hint=self.page.line_styles[i][0] if i<len(self.page.line_styles) and self.page.line_styles[i] else None
                style={"bold":bool(hint and hint.flags&16),"italic":bool(hint and hint.flags&2),
                       "underline":bool(hint and hint.underline),"warning":box in self.page.alternatives,**edit}
                self.label(value,x,y,w+5,style,size)
                continue
            item.setPos(x,y)
        self.view.fitInView(self.scene.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

    def label(self,text,x,y,w,edit,size):
        item=self.scene.addText("")
        item.document().setDocumentMargin(0)
        font=QFont("Times New Roman")
        font.setPixelSize(max(5,round(edit.get("size",size))))
        font.setBold(edit.get("bold",False))
        font.setItalic(edit.get("italic",False))
        font.setUnderline(edit.get("underline",False))
        item.setFont(font)
        if edit.get("warning"):
            item.setDefaultTextColor(Qt.GlobalColor.darkRed)
        item.setTextWidth(max(1,w))
        align=("left","center","right","justify")[edit.get("align",0)]
        item.setHtml(f'<div align="{align}">{escape(text)}</div>')
        item.setPos(x,y)

    def select(self,index):
        if not hasattr(self,"entries") or not 0<=index<len(self.entries):
            return
        kind,i,value,box=self.entries[index]
        self.order.setValue(index+1)
        x,y,w,h,edit=placement(self.page,kind,i,box)
        hint=self.page.line_styles[i][0] if kind=="line" and i<len(self.page.line_styles) and self.page.line_styles[i] else None
        for key,val in (("x",x),("y",y),("size",edit.get("size",hint.size if hint else 10))):
            self.fields[key].setValue(val)
        self.align.setCurrentIndex(edit.get("align",0))
        for key,btn in self.flags.items():
            original=bool(hint and (hint.underline if key=="underline" else hint.flags & (16 if key=="bold" else 2)))
            btn.setChecked(edit.get(key, original))
        self.initial = {key: spin.value() for key,spin in self.fields.items()}
        self.initial.update({key: btn.isChecked() for key,btn in self.flags.items()})
        self.initial["align"] = self.align.currentIndex()

    def apply(self):
        index=self.choices.currentIndex()
        if index<0:
            return
        kind,i,value,box=self.entries[index]
        settings={key: spin.value() for key,spin in self.fields.items()}
        for dim,key in enumerate(("x","y")):
            settings[key]=min(settings[key],max(0,self.page.size[dim]-placement(self.page,kind,i,box)[dim+2]))
        settings.update({key: btn.isChecked() for key,btn in self.flags.items()})
        settings["align"]=self.align.currentIndex()
        selected=f"{kind}-{i}"
        self.page.word_edits.setdefault(selected,{}).update(
            {k:v for k,v in settings.items() if v != self.initial[k]})
        entries=list(self.entries)
        entries.insert(self.order.value()-1,entries.pop(index))
        for position,(k,j,_,_) in enumerate(entries):
            self.page.word_edits.setdefault(f"{k}-{j}",{})["order"]=position
        self.load(self.page)
        self.choices.setCurrentIndex(next(n for n,(k,j,_,_) in enumerate(self.entries) if f"{k}-{j}"==selected))

    def resizeEvent(self,event):
        super().resizeEvent(event)
        self.view.fitInView(self.scene.sceneRect(),Qt.AspectRatioMode.KeepAspectRatio)

