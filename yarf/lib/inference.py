"""
Selection and loading of the engine that runs YARF's ONNX models.

YARF runs its ONNX models with OpenVINO by default. ONNX Runtime is an
optional alternative, installed with the `yarf[onnxruntime]` extra and
selected by setting the `YARF_INFERENCE_ENGINE` environment variable to
`onnxruntime`.
"""

import os
from enum import StrEnum
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

INFERENCE_ENGINE_ENV = "YARF_INFERENCE_ENGINE"


class InferenceEngine(StrEnum):
    """
    Engines YARF can run its ONNX models with.

    Attributes:
        OPENVINO: Intel OpenVINO, installed with YARF.
        ONNXRUNTIME: ONNX Runtime, installed with `yarf[onnxruntime]`.
    """

    OPENVINO = "openvino"
    ONNXRUNTIME = "onnxruntime"


DEFAULT_INFERENCE_ENGINE = InferenceEngine.OPENVINO


def get_inference_engine(name: str | None = None) -> InferenceEngine:
    """
    Resolve the inference engine to use.

    Args:
        name: Engine name. If empty, the `YARF_INFERENCE_ENGINE` environment
          variable is used, falling back to OpenVINO.

    Returns:
        The selected inference engine.

    Raises:
        ValueError: If the name is not a supported engine.
    """
    if not name:
        name = os.environ.get(INFERENCE_ENGINE_ENV) or DEFAULT_INFERENCE_ENGINE
    try:
        return InferenceEngine(name.strip().lower())
    except ValueError:
        supported = ", ".join(engine.value for engine in InferenceEngine)
        raise ValueError(
            f"Unknown inference engine '{name}'. "
            f"Supported engines: {supported}."
        ) from None


def import_onnxruntime() -> ModuleType:
    """
    Import ONNX Runtime with its telemetry disabled.

    Returns:
        The `onnxruntime` module.

    Raises:
        ImportError: If ONNX Runtime is not installed.
    """
    try:
        import onnxruntime as ort
    except ImportError as ex:
        raise ImportError(
            "ONNX Runtime is not installed. Install yarf[onnxruntime] or set "
            f"{INFERENCE_ENGINE_ENV}={InferenceEngine.OPENVINO}."
        ) from ex

    # Covers the legacy Windows telemetry provider. The 1DS provider is
    # disabled through ORT_DISABLE_TELEMETRY by yarf.__init__.
    ort.disable_telemetry_events()
    return ort


class OnnxModel:
    """
    An ONNX model with a single input, loaded on an inference engine.

    Its `input_shape` lists the model input dimensions, with None for each
    dynamic dimension.

    Args:
        path: Path to the ONNX model file.
        engine: Engine to run the model on.
    """

    def __init__(self, path: Path, engine: InferenceEngine) -> None:
        self.engine = engine
        self.input_shape: list[int | None]
        self._model: Any
        if engine is InferenceEngine.ONNXRUNTIME:
            self._model = import_onnxruntime().InferenceSession(str(path))
            model_input = self._model.get_inputs()[0]
            self._input_name = model_input.name
            self.input_shape = [
                dim if isinstance(dim, int) else None
                for dim in model_input.shape
            ]
        else:
            import openvino as ov

            self._model = ov.Core().compile_model(str(path), "CPU")
            self.input_shape = [
                dim.get_length() if dim.is_static else None
                for dim in self._model.input(0).get_partial_shape()
            ]

    def run(self, inputs: np.ndarray) -> np.ndarray:
        """
        Run the model and return its first output.

        Args:
            inputs: Value for the model's input.

        Returns:
            The model's first output.
        """
        if self.engine is InferenceEngine.ONNXRUNTIME:
            return self._model.run(None, {self._input_name: inputs})[0]
        return self._model(inputs)[0]
