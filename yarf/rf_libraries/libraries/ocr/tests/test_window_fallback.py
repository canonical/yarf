"""
Tests for the temporary OCR window fallback policy.
"""

import os
from unittest.mock import Mock, call, patch

import pytest

from yarf.rf_libraries.libraries.ocr import window_fallback
from yarf.rf_libraries.libraries.ocr.window_fallback import WindowSearchState
from yarf.vendor.RPA.core.geometry import Region

WINDOW_FALLBACK_ENABLED = window_fallback.window_fallback_enabled


class TestWindowFallback:
    @pytest.mark.parametrize(
        ("variable", "expected"),
        [(None, True), ("False", False), ("true", True)],
    )
    def test_window_fallback_enabled(self, variable, expected):
        with patch(
            "yarf.rf_libraries.libraries.ocr.window_fallback.BuiltIn"
        ) as mock_builtin:
            mock_builtin.return_value.get_variable_value.side_effect = (
                lambda name, default: default if variable is None else variable
            )
            assert WINDOW_FALLBACK_ENABLED() is expected

    def test_window_fallback_enabled_outside_robot(self):
        """
        The fallback stays on when no Robot Framework run is active.
        """
        assert WINDOW_FALLBACK_ENABLED() is True

    def test_find_windows_logs_once_per_match_text(self):
        """
        During a Match Text call, the debug image of the windows is logged on
        the first poll only.
        """
        search_state = WindowSearchState(deadline=5)
        with (
            patch(
                "yarf.rf_libraries.libraries.ocr.window_fallback.detect_windows",
                return_value=[],
            ),
            patch.dict(os.environ, {"YARF_LOG_LEVEL": "DEBUG"}),
            patch(
                "yarf.rf_libraries.libraries.ocr.window_fallback.log_image"
            ) as mock_log_image,
        ):
            window_fallback.find_window_regions(
                Mock(), search_state=search_state
            )
            window_fallback.find_window_regions(
                Mock(), search_state=search_state
            )

        assert search_state.logged
        mock_log_image.assert_called_once()

    @pytest.mark.parametrize("log_level", ["INFO", "DEBUG"])
    def test_find_windows(self, log_level):
        image = Mock()
        with (
            patch(
                "yarf.rf_libraries.libraries.ocr.window_fallback.detect_windows",
                return_value=[Region(10, 20, 110, 220)],
            ) as mock_find_windows,
            patch.dict(os.environ, {"YARF_LOG_LEVEL": log_level}),
            patch(
                "yarf.rf_libraries.libraries.ocr.window_fallback.log_image"
            ) as mock_log_image,
            patch(
                "yarf.rf_libraries.libraries.ocr.window_fallback.ImageDraw.Draw"
            ) as mock_draw,
        ):
            assert window_fallback.find_window_regions(image) == [
                Region(10, 20, 110, 220)
            ]
            assert window_fallback.find_window_regions(
                image, Region(5, 6, 500, 600)
            ) == [Region(15, 26, 115, 226)]

        mock_find_windows.assert_called_with(image.crop.return_value)
        image.crop.assert_called_once_with((5, 6, 500, 600))
        if log_level == "DEBUG":
            assert mock_draw.call_args_list == [
                call(image.copy.return_value),
                call(image.copy.return_value),
            ]
            assert mock_draw.return_value.rectangle.call_args_list == [
                call((10, 20, 110, 220), outline="red", width=2),
                call((15, 26, 115, 226), outline="red", width=2),
            ]
            mock_log_image.assert_called_with(
                image.copy.return_value,
                "Found 1 window(s) to search for text",
            )
            assert mock_log_image.call_count == 2
        else:
            mock_draw.assert_not_called()
            mock_log_image.assert_not_called()
