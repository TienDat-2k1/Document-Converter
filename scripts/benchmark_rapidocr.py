"""Optional PP-OCRv5 Latin experiment using manually provisioned local assets."""
import unicodedata
from pathlib import Path

import numpy as np

from app.core.models import Span


class RapidBenchmarkOCR:
    def __init__(self, directory: Path, orientation):
        from rapidocr import EngineType, ModelType, OCRVersion, RapidOCR

        files = {name: directory / name for name in ("det.onnx", "cls.onnx", "rec.onnx", "latin.txt")}
        missing = [name for name, path in files.items() if not path.is_file()]
        if missing:
            raise ValueError(f"Missing manually provisioned model assets: {', '.join(missing)}")
        self.orientation = orientation
        self.engine = RapidOCR(params={
            "Det.engine_type": EngineType.ONNXRUNTIME,
            "Det.ocr_version": OCRVersion.PPOCRV5,
            "Det.model_type": ModelType.MOBILE,
            "Det.model_path": str(files["det.onnx"]),
            "Cls.engine_type": EngineType.ONNXRUNTIME,
            "Cls.model_path": str(files["cls.onnx"]),
            "Rec.engine_type": EngineType.ONNXRUNTIME,
            "Rec.ocr_version": OCRVersion.PPOCRV5,
            "Rec.model_type": ModelType.MOBILE,
            "Rec.lang_type": "latin",
            "Rec.model_path": str(files["rec.onnx"]),
            "Rec.rec_keys_path": str(files["latin.txt"]),
            "EngineConfig.onnxruntime.intra_op_num_threads": 1,
            "EngineConfig.onnxruntime.inter_op_num_threads": 1,
        })

    def orient(self, image, dpi):
        return self.orientation.orient(image, dpi)

    def recognize(self, image, language, dpi, psm):
        candidate = self.engine(np.asarray(image.convert("RGB"))[:, :, ::-1].copy())
        if candidate.boxes is None or candidate.txts is None:
            return []
        return [Span(unicodedata.normalize("NFC", text),
                     (float(points[:, 0].min()), float(points[:, 1].min()),
                      float(points[:, 0].max()), float(points[:, 1].max())),
                     score * 100, (i,))
                for i, (points, text, score) in enumerate(zip(candidate.boxes, candidate.txts, candidate.scores))]
