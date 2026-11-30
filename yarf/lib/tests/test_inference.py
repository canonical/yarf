from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np
import pytest

from yarf.lib.inference import (
    INFERENCE_ENGINE_ENV,
    InferenceEngine,
    OnnxModel,
    get_inference_engine,
    import_onnxruntime,
)

MODEL_PATH = Path("model.onnx")


@pytest.fixture
def mock_ort():
    ort = MagicMock()
    with patch.dict("sys.modules", {"onnxruntime": ort}):
        yield ort


class TestGetInferenceEngine:
    def test_defaults_to_openvino(self, monkeypatch):
        monkeypatch.delenv(INFERENCE_ENGINE_ENV, raising=False)

        assert get_inference_engine() is InferenceEngine.OPENVINO

    def test_reads_environment(self, monkeypatch):
        monkeypatch.setenv(INFERENCE_ENGINE_ENV, "onnxruntime")

        assert get_inference_engine() is InferenceEngine.ONNXRUNTIME

    def test_empty_environment_uses_default(self, monkeypatch):
        monkeypatch.setenv(INFERENCE_ENGINE_ENV, "")

        assert get_inference_engine() is InferenceEngine.OPENVINO

    def test_name_overrides_environment(self, monkeypatch):
        monkeypatch.setenv(INFERENCE_ENGINE_ENV, "onnxruntime")

        assert get_inference_engine(" OpenVINO ") is InferenceEngine.OPENVINO

    def test_rejects_unknown_engine(self):
        with pytest.raises(ValueError, match="Unknown inference engine 'x'"):
            get_inference_engine("x")


class TestImportOnnxruntime:
    def test_disables_telemetry(self, mock_ort):
        assert import_onnxruntime() is mock_ort
        mock_ort.disable_telemetry_events.assert_called_once_with()

    def test_explains_missing_extra(self):
        with patch.dict("sys.modules", {"onnxruntime": None}):
            with pytest.raises(ImportError, match=r"yarf\[onnxruntime\]"):
                import_onnxruntime()


class TestOnnxModel:
    def test_onnxruntime(self, mock_ort):
        session = mock_ort.InferenceSession.return_value
        model_input = MagicMock(shape=[1, 3, "height", 640])
        model_input.name = "images"
        session.get_inputs.return_value = [model_input]
        session.run.return_value = [np.ones(2), np.zeros(2)]
        inputs = np.zeros(3)

        model = OnnxModel(MODEL_PATH, InferenceEngine.ONNXRUNTIME)

        mock_ort.InferenceSession.assert_called_once_with(str(MODEL_PATH))
        assert model.input_shape == [1, 3, None, 640]
        np.testing.assert_array_equal(model.run(inputs), np.ones(2))
        session.run.assert_called_once_with(None, {"images": inputs})

    @patch("openvino.Core")
    def test_openvino(self, mock_core):
        compiled = mock_core.return_value.compile_model.return_value
        static = MagicMock(is_static=True)
        static.get_length.return_value = 640
        dynamic = MagicMock(is_static=False)
        compiled.input.return_value.get_partial_shape.return_value = [
            static,
            dynamic,
        ]
        compiled.return_value = [np.ones(2), np.zeros(2)]
        inputs = np.zeros(3)

        model = OnnxModel(MODEL_PATH, InferenceEngine.OPENVINO)

        mock_core.return_value.compile_model.assert_called_once_with(
            str(MODEL_PATH), "CPU"
        )
        assert model.input_shape == [640, None]
        np.testing.assert_array_equal(model.run(inputs), np.ones(2))
        compiled.assert_called_once_with(inputs)
