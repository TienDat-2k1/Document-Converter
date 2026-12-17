"""Colour seal separation and local rule evidence for scanned Word pages."""
import cv2
import numpy as np
from PIL import Image

from app.engines.form_grid import FormGrid, separate_rules
from app.engines.image import png


def mask_stamps(image, manual=None):
    rgb = np.asarray(image.convert("RGB"))
    # Geometry is measured on a bounded raster. Ink is separated at OCR resolution.
    scale = min(1., 1400 / max(image.size))
    small = cv2.resize(rgb, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    def red(pixels):
        hsv = cv2.cvtColor(pixels, cv2.COLOR_RGB2HSV)
        lab = cv2.cvtColor(pixels, cv2.COLOR_RGB2LAB)
        return ((hsv[:,:,0] < 13) | (hsv[:,:,0] > 166)) & (lab[:,:,1] > 134) & (hsv[:,:,1] > 22)
    boxes = []
    outlines = {}
    if manual:
        boxes.append(tuple(round(v * image.size[i%2]) for i,v in enumerate(manual)))
    else:
        ink = red(small).astype("uint8") * 255
        closed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((5,5), np.uint8))
        for contour in cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x,y,w,h = cv2.boundingRect(contour)
            if min(w,h) < .032 * min(small.shape[:2]) or max(w,h) > .47 * max(small.shape[:2]) or not .48 < w/h < 2.8:
                continue
            area = cv2.contourArea(contour)
            hull = cv2.contourArea(cv2.convexHull(contour))
            if hull < .43*w*h:
                continue
            if area < .72*hull:
                # A cut rim can have almost zero contour area. Require ink along
                # most of its convex perimeter before accepting the fragment.
                rim = np.zeros((h,w), np.uint8)
                cv2.polylines(rim, [cv2.convexHull(contour)-np.int32([x,y])], True, 255, 1)
                nearby = cv2.dilate(ink[y:y+h,x:x+w], np.ones((5,5),np.uint8))
                if np.mean(nearby[rim != 0] != 0) < .74:
                    continue
            # Require an extended enclosing outline, including ink on all four sides.
            ys,xs = np.nonzero(ink[y:y+h,x:x+w])
            if not all(np.count_nonzero(part) >= .15 * min(w,h) for part in
                       (xs < .12*w, xs > .88*w, ys < .12*h, ys > .88*h)):
                continue
            if len(xs) > .76*w*h:
                continue
            box = (max(0,int((x-2)/scale)), max(0,int((y-2)/scale)),
                   min(image.width,int((x+w+2)/scale)), min(image.height,int((y+h+2)/scale)))
            outlines[box] = np.rint(cv2.convexHull(contour)/scale).astype(np.int32)
            boxes.append(box)
    if not boxes:
        return image, []
    result = rgb.copy()
    pictures = []
    for x,y,u,v in boxes:
        tile = rgb[y:v,x:u]
        if not tile.size:
            continue
        mask = red(tile)
        outline = outlines.get((x,y,u,v))
        if outline is not None:
            inside = np.zeros(mask.shape, np.uint8)
            cv2.fillConvexPoly(inside, outline - np.int32([x,y]), 1)
            mask &= inside.astype(bool)
        if not mask.any():
            continue
        # Red channel estimates underlying black ink; never whiten achromatic strokes.
        light = np.minimum(255, tile[:,:,0].astype(np.float32)*1.16 + 12).astype(np.uint8)
        result[y:v,x:u][mask] = light[mask,None]
        rgba = np.dstack((tile, mask.astype(np.uint8)*255))
        pictures.append(((x,y,u,v), png(Image.fromarray(rgba))))
    return Image.fromarray(result), pictures


def word_rules(image, grid):
    """Reject detached scan edges and follow slightly curved borders locally."""
    gray = np.asarray(image.convert("L"))
    xs = list(grid.columns)
    def supported(left,right):
        return np.median([np.mean((gray[max(0,y-8):y+9,left+2:right-2] < 200).any(axis=0))
                          for y in grid.rows]) >= .25
    while len(xs)>3 and not supported(xs[-2],xs[-1]):
        xs.pop()
    while len(xs)>3 and not supported(xs[0],xs[1]):
        xs.pop(0)
    grid = FormGrid(xs,grid.rows)
    clean,horizontal,vertical = separate_rules(image,grid)
    for pixels,mask,coords,crossings in ((gray, horizontal, grid.rows, xs),
                                         (gray.T, vertical.T, xs, grid.rows)):
        for coord in coords:
            radius = max(3,min(18,round(np.median(np.diff(coords))*.12)))
            a,b = max(0,coord-radius), min(len(pixels),coord+radius+1)
            for start,end in zip(crossings,crossings[1:]):
                strip = np.uint8(pixels[a:b,start:end] < 190)*255
                strokes=cv2.morphologyEx(strip,cv2.MORPH_OPEN,np.ones((1,max(8,(end-start)//4)),np.uint8))
                if np.mean(strokes.any(axis=0)) > .55:
                    mask[a:b,start:end] |= strokes
    surface = np.asarray(clean).copy()
    surface[(horizontal|vertical)!=0] = 255
    return grid, Image.fromarray(surface), horizontal, vertical


def scan_cell_styles(table, clean, page_height):
    """Estimate printed glyph size and alignment from ink inside each measured cell."""
    pixels = np.asarray(clean)
    scale = page_height / clean.height
    for (r,c), (left,top,right,bottom) in table.cells.items():
        if not table.rows[r][c]:
            continue
        crop = pixels[int(top)+3:int(bottom)-3, int(left)+3:int(right)-3]
        if not crop.size:
            continue
        _, _, stats, _ = cv2.connectedComponentsWithStats(np.uint8(crop < 160))
        glyphs = [s for s in stats[1:] if 3 <= s[3] < .9*crop.shape[0] and
                  2 <= s[2] <= 3*s[3] and s[4] >= 5]
        if len(glyphs) < 2:
            continue
        height = np.percentile([s[3] for s in glyphs], 75)
        size = max(6, min(28, (bottom-top)*scale*.8, height*scale*1.46))
        before = min(s[0] for s in glyphs)
        after = crop.shape[1]-max(s[0]+s[2] for s in glyphs)
        align = 1 if abs(before-after) < max(4,.08*crop.shape[1]) else 2 if before > after*2+4 else 0
        table.word_styles[r,c] = ("", round(size*2)/2, 16 if r == 0 else 0, align)
