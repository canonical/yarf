"""
Methods for reading text from images using RapidOCR following the structure of
RPA.recognition OCR libraries.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Self

import numpy as np
import rapidfuzz
from PIL import Image
from rapidocr import EngineType, RapidOCR
from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn

from yarf.lib.inference import (
    InferenceEngine,
    get_inference_engine,
    import_onnxruntime,
)
from yarf.rf_libraries.libraries.geometry.quad import Quad
from yarf.vendor.RPA.core.geometry import Region
from yarf.vendor.RPA.recognition.utils import to_image


@dataclass
class OCRResult:
    """
    Container for OCR match data following rapidocr structure.

    Attributes:
        position: Quadrilateral region of the match.
        text: Text found in the match.
        confidence: Estimated probability that the recognized text is correct.
    """

    position: Quad
    text: str
    confidence: float

    def __post_init__(self) -> None:
        if isinstance(self.position, np.ndarray):
            self.position = Quad(self.position.tolist())
        elif isinstance(self.position, list):
            self.position = Quad(self.position)


class RapidOCRReader:
    """
    Class implementing OCR reading using RapidOCR following RPA.recognition.
    There is one instance per inference engine to avoid loading the models
    multiple times.

    Args:
        engine: Inference engine name. If empty, the `YARF_INFERENCE_ENGINE`
          environment variable is used, falling back to OpenVINO.

    Attributes:
        DEFAULT_SIMILARITY_THRESHOLD: Minimum similarity percentage (0-100) for
          text matching. If the similarity between the found text and the target
          text is below this threshold, the match is discarded.
          Set ${OCR_SIMILARITY_THRESHOLD} to override.
        DEFAULT_CONFIDENCE_THRESHOLD: Minimum confidence percentage (0-100) for
          text matching. If the confidence of the found text is below this
          threshold, the match is discarded.
          Set ${OCR_CONFIDENCE_THRESHOLD} to override.
        SIMILARITY_LOG_THRESHOLD: Minimum similarity to log rejected matches.
        instances: Cached instance for each inference engine.
        engine: Inference engine running the OCR models.
    """

    DEFAULT_SIMILARITY_THRESHOLD: float = 80.0
    DEFAULT_CONFIDENCE_THRESHOLD: float = 70.0
    SIMILARITY_LOG_THRESHOLD: float = 80.0
    instances: ClassVar[dict[InferenceEngine, Self]] = {}
    engine: InferenceEngine

    @staticmethod
    def _validate_threshold(name: str, value: float) -> None:
        if not 0 <= value <= 100:
            BuiltIn().fail(f"{name} must be between 0 and 100, got {value}")

    def __new__(cls, engine: str | None = None) -> Self:
        resolved = get_inference_engine(engine)
        if resolved not in cls.instances:
            print(f"Creating RapidOCR instance using {resolved}")
            instance = super().__new__(cls)
            instance.engine = resolved
            cls.instances[resolved] = instance
        print("Returning RapidOCR instance")
        return cls.instances[resolved]

    def __init__(self, engine: str | None = None) -> None:
        if hasattr(self, "reader"):
            return
        if self.engine is InferenceEngine.ONNXRUNTIME:
            import_onnxruntime()
        engine_type = EngineType(self.engine.value)
        self.reader = RapidOCR(
            params={
                "Det.engine_type": engine_type,
                "Cls.engine_type": engine_type,
                "Rec.engine_type": engine_type,
            }
        )

    def read(self, image: Image.Image | Path) -> str:
        """
        Scan image for text and return it as one string.

        Args:
            image: Path to image or Image object.

        Returns:
            Text found in image.
        """
        image = to_image(image)  # type: ignore[assignment]
        result = self.reader(np.array(image))

        if not result.txts:
            return ""
        return "\n".join(result.txts)

    def find(
        self,
        image: Image.Image | Path,
        text: str,
        region: Region | None = None,
        partial: bool = True,
        similarity: float | None = None,
        confidence: float | None = None,
    ) -> list[dict]:
        """
        Scan image for text and return a list of regions that contain it (or
        something close to it).

        Args:
            image: Path to image or Image object.
            text: Text to find in image.
            region: Limit the region of the screen where to look.
            partial: Use partial matching.
            similarity: Minimum similarity percentage (0-100) for a match.
              If None, falls back to ${OCR_SIMILARITY_THRESHOLD} or the
              default threshold.
            confidence: Minimum confidence percentage (0-100) for a match.
              If None, falls back to ${OCR_CONFIDENCE_THRESHOLD} or the
              default threshold.

        Returns:
            List of regions with text found in image.

        Raises:
            ValueError: Empty search string.
        """
        if similarity is not None:
            RapidOCRReader._validate_threshold("similarity", similarity)
        if confidence is not None:
            RapidOCRReader._validate_threshold("confidence", confidence)

        text = text.strip()
        if not text:
            raise ValueError("Empty search string")

        result = self.find_all(image, region=region)
        if not result:
            return []

        return self.get_matches(result, text, partial, similarity, confidence)

    def find_all(
        self,
        image: Image.Image | Path,
        region: Region | None = None,
    ) -> list[OCRResult]:
        """
        Scan image for text and return every detected text item.

        Args:
            image: Path to image or Image object.
            region: Limit the region of the screen where to look.

        Returns:
            The detected items, with positions in the coordinates of the full
            image and confidence as a percentage (0-100).
        """
        image_obj = to_image(image)
        if region is not None:
            image_obj = image_obj.crop(region.as_tuple())  # type: ignore[union-attr]

        ocr_output = self.reader(np.array(image_obj))
        if not ocr_output.txts:
            return []

        offset = (region.left, region.top) if region is not None else (0, 0)
        return [
            OCRResult(
                position=np.asarray(box, dtype=np.float64) + offset,
                text=txt,
                confidence=float(score) * 100,
            )
            for box, txt, score in zip(
                ocr_output.boxes, ocr_output.txts, ocr_output.scores
            )
        ]

    def get_matches(
        self,
        result: list[OCRResult],
        match_text: str,
        partial: bool,
        similarity: float | None = None,
        confidence: float | None = None,
    ) -> list[dict]:
        """
        Get matches from OCR results based on similarity and confidence.

        Args:
            result: List with the OCR results.
            match_text: Text to match.
            partial: Use partial matching.
            similarity: Minimum similarity percentage (0-100) for a match.
              If None, falls back to ${OCR_SIMILARITY_THRESHOLD} or the
              default threshold.
            confidence: Minimum confidence percentage (0-100) for a match.
              If None, falls back to ${OCR_CONFIDENCE_THRESHOLD} or the
              default threshold.

        Returns:
            List of OCR matches containing the text.
        """

        def directional_ratio(q: str, text: str) -> float:
            """
            Return an asymmetric similarity score between two strings.

            Args:
                q: Query string.
                text: text string.

            Returns:
                Similarity score as a float.

            Examples:
            >>> directional_ratio("readme", "project_readme.md")
            100.0
            >>> directional_ratio("project_readme.md", "readme")
            48.0
            """
            if q == text:  # 100% coincidence
                return 100

            # If the query is shorter than the text, we use partial matching
            # to match only a substring of the text.
            if len(q) <= len(text):
                return rapidfuzz.fuzz.partial_ratio(q, text)

            # If the query is longer than the text, we use regular matching, so
            # we don't match against a substring of the query
            return rapidfuzz.fuzz.ratio(q, text)

        if similarity is not None:
            RapidOCRReader._validate_threshold("similarity", similarity)
            similarity_threshold = similarity
        else:
            similarity_threshold = self.DEFAULT_SIMILARITY_THRESHOLD
            similarity_threshold_str = BuiltIn().get_variable_value(
                "${OCR_SIMILARITY_THRESHOLD}"
            )
            if similarity_threshold_str is not None:
                logger.debug(
                    f"OCR similarity threshold set to {similarity_threshold_str}"
                )
                try:
                    similarity_threshold = float(similarity_threshold_str)
                except ValueError:
                    BuiltIn().fail(
                        f"OCR_SIMILARITY_THRESHOLD must be a number, got {similarity_threshold_str}"
                    )

        if confidence is not None:
            RapidOCRReader._validate_threshold("confidence", confidence)
            confidence_threshold = confidence
        else:
            confidence_threshold = self.DEFAULT_CONFIDENCE_THRESHOLD
            confidence_threshold_str = BuiltIn().get_variable_value(
                "${OCR_CONFIDENCE_THRESHOLD}"
            )
            if confidence_threshold_str is not None:
                logger.debug(
                    f"OCR confidence threshold set to {confidence_threshold_str}"
                )
                try:
                    confidence_threshold = float(confidence_threshold_str)
                except ValueError:
                    BuiltIn().fail(
                        f"OCR_CONFIDENCE_THRESHOLD must be a number, got {confidence_threshold_str}"
                    )

        matches = []
        for item in result:
            similarity = (
                directional_ratio(match_text, item.text)
                if partial
                else rapidfuzz.fuzz.ratio(item.text, match_text)
            )
            if (
                similarity >= similarity_threshold
                and item.confidence >= confidence_threshold
            ):
                matches.append(
                    {
                        "text": item.text,
                        "region": item.position.to_region(),
                        "similarity": similarity,
                        "confidence": item.confidence,
                    }
                )
            elif similarity >= self.SIMILARITY_LOG_THRESHOLD:
                logger.debug(
                    f"Rejected match for text '{match_text}' "
                    f"with similarity {similarity} "
                    f"and confidence {item.confidence}: '{item.text}'"
                )
        return sorted(matches, key=lambda x: x["similarity"], reverse=True)
