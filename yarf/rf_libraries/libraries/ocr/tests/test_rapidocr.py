from dataclasses import dataclass
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from rapidocr import EngineType

from yarf.lib.inference import INFERENCE_ENGINE_ENV, InferenceEngine
from yarf.rf_libraries.libraries.geometry.quad import Quad
from yarf.rf_libraries.libraries.ocr.rapidocr import OCRResult, RapidOCRReader
from yarf.vendor.RPA.core.geometry import Region


@dataclass
class MockRapidOCROutput:
    """
    Mock for RapidOCROutput to simulate the new rapidocr v3.x API.
    """

    boxes: np.ndarray | None = None
    txts: tuple[str, ...] | None = None
    scores: tuple[float, ...] | None = None


@pytest.fixture(autouse=True)
def mock_to_image():
    with patch("yarf.rf_libraries.libraries.ocr.rapidocr.to_image") as p:
        yield p


def reset_reader():
    RapidOCRReader.instances.clear()


@pytest.fixture(autouse=True)
def mock_reader():
    reset_reader()
    with patch("yarf.rf_libraries.libraries.ocr.rapidocr.RapidOCR") as p:
        p.SIMILARITY_LOG_THRESHOLD = RapidOCRReader.SIMILARITY_LOG_THRESHOLD
        yield p
    reset_reader()


class TestRapidOCR:
    def test_init(self, mock_reader):
        result = RapidOCRReader()
        assert result.reader == mock_reader()

    def test_init_loads_reader_once(self, mock_reader, monkeypatch):
        monkeypatch.delenv(INFERENCE_ENGINE_ENV, raising=False)
        first = RapidOCRReader()
        second = RapidOCRReader()

        assert first is second
        assert first.engine is InferenceEngine.OPENVINO
        assert first.reader == mock_reader.return_value
        mock_reader.assert_called_once_with(
            params={
                "Det.engine_type": EngineType.OPENVINO,
                "Cls.engine_type": EngineType.OPENVINO,
                "Rec.engine_type": EngineType.OPENVINO,
            }
        )

    @patch("yarf.rf_libraries.libraries.ocr.rapidocr.import_onnxruntime")
    def test_init_with_onnxruntime(self, mock_import, mock_reader):
        reader = RapidOCRReader("onnxruntime")

        assert reader.engine is InferenceEngine.ONNXRUNTIME
        mock_import.assert_called_once_with()
        mock_reader.assert_called_once_with(
            params={
                "Det.engine_type": EngineType.ONNXRUNTIME,
                "Cls.engine_type": EngineType.ONNXRUNTIME,
                "Rec.engine_type": EngineType.ONNXRUNTIME,
            }
        )

    @patch("yarf.rf_libraries.libraries.ocr.rapidocr.import_onnxruntime")
    def test_init_uses_engine_from_environment(
        self, mock_import, mock_reader, monkeypatch
    ):
        monkeypatch.setenv(INFERENCE_ENGINE_ENV, "onnxruntime")

        assert RapidOCRReader().engine is InferenceEngine.ONNXRUNTIME

    @patch("yarf.rf_libraries.libraries.ocr.rapidocr.import_onnxruntime")
    def test_init_keeps_one_instance_per_engine(
        self, mock_import, mock_reader
    ):
        openvino = RapidOCRReader("openvino")
        onnxruntime = RapidOCRReader("onnxruntime")

        assert openvino is not onnxruntime
        assert RapidOCRReader("openvino") is openvino
        assert mock_reader.call_count == 2

    def test_read(self, mock_reader):
        mock_reader.reader.return_value = MockRapidOCROutput(
            boxes=np.array([[[0, 0], [0, 0], [0, 0], [0, 0]]]),
            txts=("Hello", "World"),
            scores=(90, 80),
        )
        result = RapidOCRReader.read(mock_reader, None)

        assert result == "Hello\nWorld"

        mock_reader.reader.return_value = MockRapidOCROutput()
        result = RapidOCRReader.read(mock_reader, None)
        assert result == ""

    def test_find(self, mock_reader):
        ocr_results = [
            OCRResult(
                position=[[0, 0], [1, 0], [1, 1], [0, 1]],
                text="Hello",
                confidence=90,
            )
        ]
        mock_reader.find_all.return_value = ocr_results
        mock_reader.get_matches.return_value = [
            {
                "text": "Hello",
                "region": Region(0, 0, 1, 1),
                "confidence": 90,
                "similarity": 100,
            }
        ]
        result = RapidOCRReader.find(mock_reader, None, "Hello")

        assert result == [
            {
                "text": "Hello",
                "region": Region(0, 0, 1, 1),
                "confidence": 90,
                "similarity": 100,
            }
        ]
        assert mock_reader.get_matches.call_args.args[0] is ocr_results

    def test_find_threshold_override(self, mock_reader):
        mock_reader.find_all.return_value = [
            OCRResult(
                position=[[0, 0], [1, 0], [1, 1], [0, 1]],
                text="Hello",
                confidence=90,
            )
        ]
        mock_reader.get_matches.return_value = []

        result = RapidOCRReader.find(
            mock_reader,
            None,
            "Hello",
            similarity=95,
            confidence=90,
        )

        assert result == []
        assert mock_reader.get_matches.call_args.args[1:] == (
            "Hello",
            True,
            95,
            90,
        )

    def test_find_empty_search_string(self, mock_reader):
        with pytest.raises(ValueError) as e:
            RapidOCRReader.find(mock_reader, None, "")

        assert str(e.value) == "Empty search string"
        mock_reader.find_all.assert_not_called()

    def test_find_no_results(self, mock_reader):
        mock_reader.find_all.return_value = []
        result = RapidOCRReader.find(mock_reader, None, "Hello")

        assert result == []
        mock_reader.get_matches.assert_not_called()

    def test_find_in_region(self, mock_reader):
        mock_reader.find_all.return_value = []
        region = Region(0, 0, 1, 1)
        RapidOCRReader.find(mock_reader, None, "Hello", region=region)

        mock_reader.find_all.assert_called_once_with(None, region=region)

    def test_find_all(self, mock_reader):
        mock_reader.reader.return_value = MockRapidOCROutput(
            boxes=np.array([[[0, 0], [5, 0], [5, 2], [0, 2]]]),
            txts=("Hello",),
            scores=(0.9,),
        )
        result = RapidOCRReader.find_all(mock_reader, None)

        assert len(result) == 1
        assert result[0].text == "Hello"
        assert result[0].confidence == pytest.approx(90.0)
        assert result[0].position.to_region() == Region(0, 0, 5, 2)

    def test_find_all_no_results(self, mock_reader):
        mock_reader.reader.return_value = MockRapidOCROutput()
        assert RapidOCRReader.find_all(mock_reader, None) == []

    def test_find_all_in_region(self, mock_to_image, mock_reader):
        mock_to_image.return_value = MagicMock()
        mock_reader.reader.return_value = MockRapidOCROutput(
            boxes=np.array([[[0, 0], [5, 0], [5, 2], [0, 2]]]),
            txts=("Hello",),
            scores=(0.9,),
        )
        result = RapidOCRReader.find_all(
            mock_reader, None, region=Region(10, 20, 30, 40)
        )

        mock_to_image.return_value.crop.assert_called_once_with(
            (10, 20, 30, 40)
        )
        # Positions are moved back to the coordinates of the full image.
        assert result[0].position.to_region() == Region(10, 20, 15, 22)

    def test_get_matches(self, mock_reader):
        items = [
            OCRResult(
                Quad([[0, 0], [1, 0], [1, 1], [0, 1]]), "Hello World", 90
            ),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Hello World", False
            )

        assert result == [
            {
                "text": "Hello World",
                "region": Region(0, 0, 1, 1),
                "confidence": 90,
                "similarity": 100,
            }
        ]

    def test_get_matches_partial(self, mock_reader):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello World", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Hello", True
            )

        assert result == [
            {
                "text": "Hello World",
                "region": Region(0, 0, 1, 1),
                "confidence": 90,
                "similarity": 100,
            }
        ]

    def test_get_matches_threshold_override(self, mock_reader):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            # Per-call confidence=95 overrides the variable (80), rejecting
            # the 90-confidence item that would otherwise match.
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Hello", False, confidence=95
            )

        assert result == []

    def test_get_matches_similarity_override(self, mock_reader):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello!", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            # A less-than-perfect result matches the variable threshold (80),
            # but not the valid per-call threshold (95).
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Hello", False, similarity=95
            )

        assert result == []

    @pytest.mark.parametrize(
        ("parameter", "value"),
        [
            ("similarity", -1),
            ("similarity", 101),
            ("confidence", -1),
            ("confidence", 101),
        ],
    )
    def test_get_matches_invalid_threshold_override(
        self, mock_reader, parameter, value
    ):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn"
        ) as mock_builtin_cls:
            mock_builtin = mock_builtin_cls.return_value
            mock_builtin.fail.side_effect = AssertionError("fail called")
            with pytest.raises(AssertionError, match="fail called"):
                RapidOCRReader.get_matches(
                    mock_reader,
                    items,
                    "Hello",
                    False,
                    **{parameter: value},
                )

        mock_builtin.fail.assert_called_once_with(
            f"{parameter} must be between 0 and 100, got {value}"
        )

    @pytest.mark.parametrize(
        ("parameter", "ignored_variable", "fallback_variable"),
        [
            (
                "similarity",
                "${OCR_SIMILARITY_THRESHOLD}",
                "${OCR_CONFIDENCE_THRESHOLD}",
            ),
            (
                "confidence",
                "${OCR_CONFIDENCE_THRESHOLD}",
                "${OCR_SIMILARITY_THRESHOLD}",
            ),
        ],
    )
    def test_get_matches_override_precedes_invalid_variable(
        self,
        mock_reader,
        parameter,
        ignored_variable,
        fallback_variable,
    ):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello", 100),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: (
                "not_a_number" if var == ignored_variable else 80
            )
            result = RapidOCRReader.get_matches(
                mock_reader,
                items,
                "Hello",
                False,
                **{parameter: 100},
            )

        assert result
        mock_get_variable_value.assert_called_once_with(fallback_variable)

    def test_get_matches_no_matches(self, mock_reader):
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello World", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 90,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Hello", False
            )

        assert result == []

    @pytest.mark.parametrize(
        "input_text, result_text",
        [
            ("Trash", ["Trash", "Move to Trash"]),
            ("Move", ["Move to Trash", "Move to ..."]),
        ],
    )
    def test_substring_match(self, mock_reader, input_text, result_text):
        "Substrings match 100% to longer results"
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Trash", 90),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Move to Trash", 90),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Move to ...", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, input_text, True
            )
        for text in result_text:
            assert {
                "text": text,
                "region": Region(0, 0, 1, 1),
                "confidence": 90,
                "similarity": 100,
            } in result

    @pytest.mark.parametrize(
        "input_text, result_text",
        [("Move to Trash", "Move to Trash"), ("Move to ..", "Move to ...")],
    )
    def test_asimetric_match(self, mock_reader, input_text, result_text):
        """
        Long queries don't match with shorter results:

        - "Trash"             matches         "Move to Trash".
        - "Move to Trash"  does not match     "Trash"        .
        """
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Trash", 90),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Move to Trash", 90),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Move to ...", 90),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 90,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, input_text, True
            )
        assert len(result) == 1
        assert result == [
            {
                "text": result_text,
                "region": Region(0, 0, 1, 1),
                "similarity": 100,
                "confidence": 90,
            }
        ]

    @pytest.mark.parametrize(
        "variable, value",
        [
            ("${OCR_CONFIDENCE_THRESHOLD}", "not_a_number"),
            ("${OCR_SIMILARITY_THRESHOLD}", "not_a_number"),
        ],
    )
    def test_get_matches_invalid_threshold_string(
        self, mock_reader, variable, value
    ):
        """
        Setting a threshold variable to a non-numeric string must call
        BuiltIn().fail() with an appropriate message.
        """
        items = [
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Hello World", 90),
        ]
        thresholds = {
            "${OCR_CONFIDENCE_THRESHOLD}": 80,
            "${OCR_SIMILARITY_THRESHOLD}": 80,
        }
        thresholds[variable] = value

        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn"
        ) as mock_builtin_cls:
            mock_builtin = mock_builtin_cls.return_value
            mock_builtin.get_variable_value.side_effect = (
                lambda var, *a, **kw: thresholds.get(var)
            )
            mock_builtin.fail.side_effect = AssertionError("fail called")
            with pytest.raises(AssertionError):
                RapidOCRReader.get_matches(
                    mock_reader, items, "Hello World", False
                )

        mock_builtin.fail.assert_called_once()
        call_args = mock_builtin.fail.call_args[0][0]
        assert "must be a number" in call_args
        assert value in call_args

    def test_asimetric_long_match(self, mock_reader):
        items = [
            OCRResult(
                [[0, 0], [1, 0], [1, 1], [0, 1]], "Trash a set of files", 90
            ),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "Move to Trash", 90),
            OCRResult([[0, 0], [1, 0], [1, 1], [0, 1]], "!", 90),
            OCRResult(
                [[0, 0], [1, 0], [1, 1], [0, 1]],
                "Move to Downloads",
                90,
            ),
        ]
        with patch(
            "yarf.rf_libraries.libraries.ocr.rapidocr.BuiltIn.get_variable_value"
        ) as mock_get_variable_value:
            mock_get_variable_value.side_effect = lambda var, *a, **kw: {
                "${OCR_CONFIDENCE_THRESHOLD}": 80,
                "${OCR_SIMILARITY_THRESHOLD}": 80,
            }.get(var)
            result = RapidOCRReader.get_matches(
                mock_reader, items, "Move to Trash!", True
            )

        assert result[0]["text"] == "Move to Trash"
        assert result[0]["region"] == Region(0, 0, 1, 1)
        assert result[0]["confidence"] >= 90

        assert len(result) == 1
