"""
YARF package constants and process-wide configuration.
"""

import os

# ONNX Runtime official builds enable 1DS telemetry by default. Set this before
# ONNX Runtime, the optional inference engine, is imported.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

LABEL_PREFIX = "yarf:"
LABEL_PREFIX_LENGTH = len(LABEL_PREFIX)
