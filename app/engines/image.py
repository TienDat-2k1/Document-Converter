"""Raster preprocessing. OCR coordinates refer to the returned image."""
from io import BytesIO

import cv2
import numpy as np
from PIL import Image, ImageOps

from app.core.models import DocumentError, Options

MAX_PIXELS = 60_000_000


def png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def page_image(image: Image.Image) -> Image.Image:
    if image.width * image.height > MAX_PIXELS:
        raise DocumentError("Page exceeds the pixel limit. Lower DPI or resize the input image.")
    image = ImageOps.exif_transpose(image)
    if "A" in image.getbands() or "transparency" in image.info:
        rgba = image.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        return rgb
    return image.convert("RGB")


def deskew(image: Image.Image) -> Image.Image:
    gray = np.array(ImageOps.grayscale(image))
    ratio = min(1, 1600 / max(gray.shape))
    if ratio < 1:
        gray = cv2.resize(gray, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
    binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)[1]
    edges = cv2.Canny(binary, 50, 150)
    lines = cv2.HoughLinesP(edges, 1, np.pi / 1800, 40, minLineLength=max(30, gray.shape[1] // 10), maxLineGap=18)
    if lines is None:
        return image
    angles = [np.degrees(np.arctan2(y1 - y0, x1 - x0)) for x0, y0, x1, y1 in lines[:, 0]]
    horizontal = [angle for angle in angles if abs(angle) < 15]
    if not horizontal:
        return image
    angle = float(np.median(horizontal))
    return image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white") if abs(angle) >= .25 else image


def prepare(image: Image.Image, options: Options) -> Image.Image:
    if options.crop:
        x0, y0, x1, y1 = options.crop
        image = image.crop((int(x0 * image.width), int(y0 * image.height),
                            max(1, round(x1 * image.width)), max(1, round(y1 * image.height))))
    if options.perspective:
        corners = np.float32([(x * image.width, y * image.height) for x, y in options.perspective])
        a, b, c, d = corners
        width = round(max(np.linalg.norm(b - a), np.linalg.norm(c - d)))
        height = round(max(np.linalg.norm(d - a), np.linalg.norm(c - b)))
        if width < 2 or height < 2 or width * height > MAX_PIXELS or not cv2.isContourConvex(corners):
            raise DocumentError("Perspective requires four ordered corners of a convex region.")
        destination = np.float32([(0, 0), (width - 1, 0), (width - 1, height - 1), (0, height - 1)])
        matrix = cv2.getPerspectiveTransform(corners, destination)
        image = Image.fromarray(cv2.warpPerspective(np.array(image), matrix, (width, height), borderValue=(255, 255, 255)))
    if options.deskew:
        image = deskew(image)
    if not any((options.denoise, options.binarize, options.contrast, options.shadow)):
        return image
    gray = np.array(ImageOps.grayscale(image))
    if options.shadow:
        background = cv2.medianBlur(cv2.dilate(gray, np.ones((15, 15), np.uint8)), 21)
        gray = cv2.divide(gray, np.maximum(background, 1), scale=255)
    if options.denoise:
        gray = cv2.medianBlur(gray, 3)
    if options.contrast:
        gray = cv2.createCLAHE(clipLimit=2, tileGridSize=(8, 8)).apply(gray)
    if options.binarize:
        gray = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 13)
    return Image.fromarray(gray).convert("RGB")


def recognition_variant(image: Image.Image, method: str) -> Image.Image:
    """Change tonal contrast without changing the region's coordinates."""
    if method == "original":
        return image
    gray = np.array(ImageOps.grayscale(image))
    background = cv2.GaussianBlur(cv2.dilate(gray, np.ones((15, 15), np.uint8)), (0, 0), 9)
    normalized = cv2.divide(gray, np.maximum(background, 1), scale=255)
    if method == "threshold":
        result = cv2.adaptiveThreshold(normalized, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                       cv2.THRESH_BINARY, 35, 11)
    else:
        contrast = cv2.createCLAHE(clipLimit=1.7, tileGridSize=(8, 8)).apply(normalized)
        result = cv2.addWeighted(contrast, 1.25, cv2.GaussianBlur(contrast, (0, 0), 1), -.25, 0)
    return Image.fromarray(result).convert("RGB")


def text_ink(image: Image.Image) -> int:
    """Count text-sized connected components for the retry and QC heuristics."""
    gray = np.array(ImageOps.grayscale(image))
    if min(gray.shape) < 4:
        return 0
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 11)
    _, _, stats, _ = cv2.connectedComponentsWithStats(ink)
    width = stats[1:, cv2.CC_STAT_WIDTH]
    height = stats[1:, cv2.CC_STAT_HEIGHT]
    area = stats[1:, cv2.CC_STAT_AREA]
    return int(np.count_nonzero((height >= 4) & (width >= 2) & (area >= 9)
                               & (height <= .75 * gray.shape[0]) & (width < .7 * gray.shape[1])
                               & (width <= height * 4) & (height <= width * 12)))
