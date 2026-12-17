"""Editable Word page frames in source coordinates."""
from unicodedata import normalize

from docx.enum.table import WD_ROW_HEIGHT_RULE, WD_CELL_VERTICAL_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from app.core.quality import safe_merges


def xml(tag, **attributes):
    node = OxmlElement("w:" + tag)
    for key, val in attributes.items():
        node.set(qn("w:" + key), str(val))
    return node


def blocks(page):
    items = []
    for i, text in enumerate(page.text.splitlines()):
        box = page.text_boxes[i] if i < len(page.text_boxes) else None
        if text.strip():
            items.append(("line", i, text, box))
    items.extend(("table", i, table, table.box) for i, table in enumerate(page.tables) if table.rows)
    items.extend(("picture", i, picture, picture[0]) for i, picture in enumerate(page.pictures))
    # Preserve the paragraph order already recovered for multi-column text.
    # Insert tables and images before the next paragraph below them.
    lines = [item for item in items if item[0] == "line"]
    objects = sorted((item for item in items if item[0] != "line"), key=lambda item: item[3][1])
    ordered = []
    for line in lines:
        while objects and line[3] and objects[0][3][1] <= line[3][1]:
            ordered.append(objects.pop(0))
        ordered.append(line)
    ordered.extend(objects)
    return [item for _, item in sorted(enumerate(ordered), key=lambda pair:
            page.word_edits.get(f"{pair[1][0]}-{pair[1][1]}", {}).get("order", pair[0]))]


def placement(page, kind, i, box):
    width, height = page.size
    sx, sy = width / page.coordinate_size[0], height / page.coordinate_size[1]
    x,y,u,v = box or (0, 0, page.coordinate_size[0], 16 / sy)
    edit = page.word_edits.get(f"{kind}-{i}", {})
    return edit.get("x", x*sx), edit.get("y", y*sy), (u-x)*sx, (v-y)*sy, edit


def source_margins(section, page):
    """PDF pages expose occupied bounds, rather than Word margin metadata."""
    boxes = [item[3] for item in blocks(page) if item[3]]
    if not boxes:
        return
    width, height = page.size
    sx, sy = width/page.coordinate_size[0], height/page.coordinate_size[1]
    # A short page can end early or contain just one centered object. Avoid
    # inferring very large margins from those empty portions of the page.
    for name, amount, limit in (
        ("left_margin", min(b[0] for b in boxes)*sx, width*.2),
        ("right_margin", width-max(b[2] for b in boxes)*sx, width*.2),
        ("top_margin", min(b[1] for b in boxes)*sy, height*.2),
        ("bottom_margin", height-max(b[3] for b in boxes)*sy, height*.2),
    ):
        setattr(section, name, Pt(max(0,min(amount,limit))))


def frame(paragraph, x, y, width):
    properties = paragraph._p.get_or_add_pPr()
    properties.insert(0, xml("framePr", wrap="none", hAnchor="page", vAnchor="page",
                             x=round(x*20), y=round(y*20), w=max(20,round(width*20))))
    fmt = paragraph.paragraph_format
    fmt.space_before = fmt.space_after = Pt(0)


def output_table(doc, data, x, y, w, h, page, options, edit):
    from app.exporters.office import _font_name, _word_table_widths
    cols = max(map(len,data.rows))
    table = doc.add_table(rows=len(data.rows), cols=cols, style="Table Grid")
    props = table._tbl.tblPr
    props.insert_element_before(xml("tblpPr",vertAnchor="page",horzAnchor="page",tblpX=round(x*20),tblpY=round(y*20)),
                                "w:tblOverlap", "w:tblW", "w:tblLook")
    margins = xml("tblCellMar")
    for edge in ("top","bottom","left","right"):
        margins.append(xml(edge,w=0 if edge in ("top","bottom") else 18,type="dxa"))
    props.insert_element_before(margins, "w:tblLook")
    _word_table_widths(table,data,w)
    for r,(row,values) in enumerate(zip(table.rows,data.rows)):
        properties = row._tr.get_or_add_trPr()
        properties.append(xml("cantSplit"))
        if r == 0 and options.repeat_header:
            from app.core.quality import usable_header
            if usable_header(data):
                properties.append(xml("tblHeader"))
        heights = [b[3]-b[1] for (rr,c),b in data.cells.items() if rr==r]
        rh = min(heights)*page.size[1]/page.coordinate_size[1] if heights else h/len(data.rows)
        row.height = Pt(max(3,rh))
        row.height_rule = WD_ROW_HEIGHT_RULE.AT_LEAST
        for c,(cell,value) in enumerate(zip(row.cells,values)):
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            font,size,flags,align = data.word_styles.get((r,c),(options.font, min(options.font_size,max(6,rh*.49)),16 if r==0 else 0,0))
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = p.paragraph_format.space_after = Pt(0)
            size = edit.get("size",size)
            p.paragraph_format.line_spacing = Pt(size*1.12)
            run = p.add_run(normalize("NFC",value))
            run.font.name, run.font.size = _font_name(font,options.font), Pt(size)
            run.bold, run.italic = edit.get("bold",bool(flags&16)), edit.get("italic",bool(flags&2))
            run.underline = edit.get("underline",False)
            p.alignment = WD_ALIGN_PARAGRAPH(edit.get("align",align))
            if (r,c) in data.word_fills:
                cell._tc.get_or_add_tcPr().insert_element_before(
                    xml("shd",fill=data.word_fills[r,c]), "w:tcMar", "w:textDirection", "w:vAlign")
    for r,c,u,v in safe_merges(data):
        table.cell(r,c).merge(table.cell(u,v))
    from app.exporters.verification import verify_word_grid
    verify_word_grid(table,data)


def positioned_page(doc,page,options,width,height):
    from io import BytesIO
    from app.exporters.office import _font_name
    sx,sy=width/page.size[0],height/page.size[1]
    items=blocks(page)
    for kind,i,value,box in items:
        x,y,w,h,edit = placement(page,kind,i,box)
        x,y,w,h=x*sx,y*sy,w*sx,h*sy
        if kind=="table":
            section = doc.sections[-1]
            left, right = section.left_margin.pt, width-section.right_margin.pt
            w = min(w, right-left)
            x = max(left, min(x, right-w))
            output_table(doc,value,x,y,w,h,page,options,edit)
            continue
        if kind=="picture" and not options.include_images:
            continue
        p=doc.add_paragraph()
        frame(p,x,y,min(width-x,w+max(4,w*.045)))
        if kind=="picture":
            p.add_run().add_picture(BytesIO(value[1]),width=Pt(w),height=Pt(h))
            continue
        styles=page.line_styles[i] if i<len(page.line_styles) else []
        if "".join(s.text for s in styles).strip()!=value.strip():
            styles=[]
        segments=[(s.text,s.font,s.size,s.flags,s.underline) for s in styles] or [
            (value, options.font,min(options.font_size,max(6,h*.84)),16 if value.isupper() else 0,False)]
        for text,font,size,flags,underline in segments:
            run=p.add_run(normalize("NFC",text))
            run.font.name,run.font.size=_font_name(font,options.font),Pt(edit.get("size",size))
            run.bold=edit.get("bold",bool(flags&16))
            run.italic=edit.get("italic",bool(flags&2))
            run.underline=edit.get("underline",underline)
        p.paragraph_format.line_spacing=Pt(max(6,max(r.font.size.pt for r in p.runs)*1.12))
        p.alignment=WD_ALIGN_PARAGRAPH(edit.get("align",0))
    # Word needs an ordinary body paragraph to anchor page-relative frames.
    anchor=doc.add_paragraph()
    anchor.paragraph_format.space_after=Pt(0)
    anchor.paragraph_format.line_spacing=Pt(1)

