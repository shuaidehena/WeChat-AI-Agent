"""Lazy, process-wide RapidOCR engine and in-memory recognition adapters."""

import os
import threading

import numpy as np
from PIL import Image

_shared_ocr = None
_engine_lock = threading.RLock()
_inference_lock = threading.RLock()


def get_shared_ocr():
    """Construct one ONNX engine even when readers start concurrently."""
    global _shared_ocr
    with _engine_lock:
        if _shared_ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            _shared_ocr = RapidOCR()
        return _shared_ocr


class OCRReader:
    def __init__(self):
        self._ocr = None
        self.last_error = None

    @property
    def ocr(self):
        if self._ocr is None:
            self._ocr = get_shared_ocr()
        return self._ocr

    def _recognize(self, source, *, raise_on_error=False):
        self.last_error = None
        try:
            if isinstance(source, Image.Image):
                source = np.asarray(source.convert("RGB"))
            elif isinstance(source, np.ndarray) and source.ndim == 3 and source.shape[2] == 4:
                source = source[:, :, :3]
            # RapidOCR has mutable preprocessing state; serialize engine use too.
            with _inference_lock:
                result, _ = self.ocr(source)
            result = result if result is not None else []
            if os.getenv("WECHAT_VERBOSE_CAPTURE", "0") == "1":
                print(f"OCR: {len(result)} text boxes")
            return result
        except Exception as exc:
            self.last_error = exc
            if raise_on_error:
                raise
            print(f"OCR failed: {exc}")
            return []

    def recognize(self, image_path: str) -> list[str]:
        return self._extract_texts(self._recognize(image_path))

    def recognize_image(self, image: Image.Image, *, raise_on_error: bool = False) -> list[str]:
        return self._extract_texts(self._recognize(image, raise_on_error=raise_on_error))

    def recognize_with_boxes(self, image_path: str) -> list:
        return self._recognize(image_path)

    def recognize_with_boxes_image(self, image: Image.Image) -> list:
        """Accept a PIL image or numpy array without temporary files."""
        return self._recognize(image)

    def _extract_texts(self, ocr_result) -> list[str]:
        valid = [item for item in (ocr_result or []) if item and len(item) >= 2]
        valid.sort(key=lambda item: (round(item[0][0][1] / 14), item[0][0][0]))
        return [str(item[1]).strip() for item in valid if str(item[1]).strip()]
