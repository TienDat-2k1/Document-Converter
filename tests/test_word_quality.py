from PIL import Image, ImageDraw
import numpy as np
from docx import Document

from app.core.models import Page, Table, ExportOptions
from app.engines.word_scan import mask_stamps, word_rules
from app.engines.form_grid import FormGrid
from app.exporters.office import word


def test_seals_leave_black_rules_and_separate_red_text():
    for shape in ("ellipse", "rectangle"):
        im = Image.new("RGB", (700,500), "white")
        draw = ImageDraw.Draw(im)
        getattr(draw,shape)((80,40,180,135), outline=(214,85,90),width=4)
        draw.text((102,80),"SEAL",fill=(210,65,80))
        draw.rectangle((80,38,85,60),fill="white")
        draw.line((50,90,260,90),fill="black",width=2)
        draw.text((400,30),"Approved",fill="red")
        before = np.asarray(im).copy()
        clean, graphics = mask_stamps(im)
        assert len(graphics) == 1
        assert np.array_equal(before,np.asarray(im))
        assert np.array_equal(np.asarray(clean)[:,350:],before[:,350:])
        assert np.array_equal(np.asarray(clean)[90,50:260],before[90,50:260])
        assert np.any(np.asarray(clean) != before)
        manual,_ = mask_stamps(im,(.1,.05,.28,.30))
        assert np.array_equal(np.asarray(manual)[:,350:],before[:,350:])


def test_detached_edge_not_a_column():
    im=Image.new("RGB",(520,400),"white")
    d=ImageDraw.Draw(im)
    xs=[20,80,260,440,485]
    ys=list(range(80,340,32))
    for x in xs:
        d.line((x,ys[0],x,ys[-1]),fill="black",width=2)
    for y in ys:
        d.line((xs[0],y,xs[-2],y),fill="black",width=2)
    grid,*_=word_rules(im,FormGrid(xs,ys))
    assert grid.columns == xs[:-1]


def test_flow_continuation_keeps_one_header_and_empty_cells(tmp_path):
    pages=[]
    for i in (1,2):
        table=Table([["Name","ID"],[str(i),""]],(0,0,200,80),
                    {(r,c):(100*c,40*r,100*(c+1),40*(r+1)) for r in (0,1) for c in (0,1)})
        pages.append(Page(i,(400,600),"",[],[table],coordinate_size=(400,600)))
    dest=tmp_path/"flow.docx"
    word(dest,pages,ExportOptions(page_breaks=False))
    table,=Document(dest).tables
    assert [[c.text for c in row.cells] for row in table.rows]==[["Name","ID"],["1",""],["2",""]]
    assert len(table._tbl.xpath(".//w:tblHeader"))==1
    assert len(table._tbl.xpath(".//w:cantSplit"))==3


def test_positioned_word_merge_geometry_fits_printable_width(tmp_path):
    rows = [["Title","","ID"],["A","B","1"],["","C","2"]]
    cells = {(r,c):(c*100,r*30,(c+1)*100,(r+1)*30) for r in range(3) for c in range(3)}
    table = Table(rows,(0,0,300,90),cells,merges=[(0,0,0,1),(1,0,2,0)])
    page = Page(1,(300,400),"",[],[table],coordinate_size=(300,400))
    path = tmp_path/"merged.docx"
    word(path,[page],ExportOptions(word_mode="hybrid",margin=.5))
    doc = Document(path)
    result, = doc.tables
    assert len(result._tbl.xpath(".//w:gridSpan")) == 1
    assert len(result._tbl.xpath(".//w:vMerge")) == 2
    section = doc.sections[0]
    assert sum(c.width.twips for c in result.columns) <= (
        section.page_width.twips-section.left_margin.twips-section.right_margin.twips)
