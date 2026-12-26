from __future__ import annotations

import asyncio
import sys
from math import ceil, floor

from pydantic import BaseModel, ConfigDict
from thebridge_core.contracts import Frame, Rect
from thebridge_core.plugins import PluginContext, PluginSpec

from thebridge.vision import TextBox


class MacosVisionOcr:
    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise RuntimeError("macOS Vision requires macOS")
        try:
            import objc
            import Quartz
            import Vision
            from Foundation import NSData
        except ImportError as exc:
            raise RuntimeError("install macOS Vision with: uv sync --extra macos-vision") from exc

        self._data = NSData
        self._quartz = Quartz
        self._vision = Vision
        self._autorelease_pool = objc.autorelease_pool
        self._color_space = Quartz.CGColorSpaceCreateDeviceRGB()
        self._frame: Frame | None = None
        self._boxes: tuple[TextBox, ...] = ()

    async def read(self, frame: Frame) -> tuple[TextBox, ...]:
        if self._frame is frame:
            return self._boxes
        for attempt in range(5):
            try:
                boxes = await asyncio.to_thread(self._read, frame)
                break
            except RuntimeError as exc:
                if attempt == 4 or "e5rtError" not in str(exc):
                    raise
                await asyncio.sleep(0.25 * (2**attempt))
        self._frame, self._boxes = frame, boxes
        return boxes

    def _read(self, frame: Frame) -> tuple[TextBox, ...]:
        with self._autorelease_pool():
            # Pass raw 24-bit RGB directly into CoreGraphics to avoid per-frame PNG encoding.
            raw_rgb = frame.image[:, :, ::-1].tobytes()
            data = self._data.dataWithBytes_length_(raw_rgb, len(raw_rgb))
            provider = self._quartz.CGDataProviderCreateWithCFData(data)
            cg_image = self._quartz.CGImageCreate(
                frame.width,
                frame.height,
                8,
                24,
                frame.width * 3,
                self._color_space,
                self._quartz.kCGBitmapByteOrderDefault | self._quartz.kCGImageAlphaNone,
                provider,
                None,
                False,
                self._quartz.kCGRenderingIntentDefault,
            )
            if cg_image is None:
                raise RuntimeError("failed to create CGImage from frame")

            request = self._vision.VNRecognizeTextRequest.alloc().init()
            # Revision 3 misorients upright text beside the game's rotated border lettering.
            request.setRevision_(self._vision.VNRecognizeTextRequestRevision2)
            request.setRecognitionLanguages_(["zh-Hans", "en-US"])
            request.setRecognitionLevel_(self._vision.VNRequestTextRecognitionLevelAccurate)
            request.setUsesLanguageCorrection_(False)
            handler = self._vision.VNImageRequestHandler.alloc().initWithCGImage_options_(
                cg_image, None
            )
            succeeded, error = handler.performRequests_error_([request], None)
            if not succeeded:
                raise RuntimeError(f"macOS Vision text recognition failed: {error}")

            boxes: list[TextBox] = []
            for observation in request.results() or ():
                candidates = observation.topCandidates_(1)
                if not candidates:
                    continue
                candidate = candidates[0]
                bounds = observation.boundingBox()
                left = max(0, floor(bounds.origin.x * frame.width))
                right = min(frame.width, ceil((bounds.origin.x + bounds.size.width) * frame.width))
                # Vision's normalized origin is at the bottom left.
                top = max(0, floor((1 - bounds.origin.y - bounds.size.height) * frame.height))
                bottom = min(frame.height, ceil((1 - bounds.origin.y) * frame.height))
                if right > left and bottom > top:
                    boxes.append(
                        TextBox(
                            str(candidate.string()),
                            Rect(left, top, right, bottom),
                            float(candidate.confidence()),
                        )
                    )
            return tuple(boxes)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MacosVisionPlugin:
    spec = PluginSpec(
        id="builtin.macos-vision",
        version="0.1.0",
        provides=("vision.text@1",),
    )
    config_model = Config

    async def activate(self, context: PluginContext, config: Config) -> None:
        context.provide("vision.text@1", MacosVisionOcr())

    async def deactivate(self) -> None:
        return None


def create_plugin() -> MacosVisionPlugin:
    return MacosVisionPlugin()


if __name__ == "__main__":
    import argparse

    import numpy as np
    from PIL import Image

    parser = argparse.ArgumentParser(description="Check macOS Vision OCR against a screenshot")
    parser.add_argument("image")
    args = parser.parse_args()

    async def check() -> None:
        with Image.open(args.image) as image:
            pixels = np.asarray(image.convert("RGB"), dtype=np.uint8)
        frame = Frame(1, np.ascontiguousarray(pixels[:, :, ::-1]))
        ocr = MacosVisionOcr()
        boxes = await ocr.read(frame)
        assert boxes and all(item.box.fits(frame) for item in boxes)
        assert await ocr.read(frame) is boxes
        assert await ocr.read(Frame(1, np.zeros_like(frame.image))) == ()
        for item in boxes:
            print(f"{item.text}\t{item.box}\t{item.confidence:.3f}")

    asyncio.run(check())
