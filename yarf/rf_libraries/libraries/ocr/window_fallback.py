"""
Temporary policy for repeating missed OCR searches inside windows.
"""

import os
import time
from collections.abc import Callable
from dataclasses import dataclass

from PIL import Image, ImageDraw
from robot.api import logger
from robot.libraries.BuiltIn import BuiltIn, RobotNotRunningError
from robot.utils import is_truthy

from yarf.rf_libraries.libraries.image.utils import log_image
from yarf.rf_libraries.libraries.image.windows import (
    find_windows as detect_windows,
)
from yarf.rf_libraries.libraries.image.windows import intersection_area
from yarf.vendor.RPA.core.geometry import Region
from yarf.vendor.RPA.Images import to_image

_StopPredicate = Callable[[], bool]
_Search = Callable[[Region | None, _StopPredicate | None], list[dict]]


@dataclass
class WindowSearchState:
    """
    State shared by the window searches of one Match Text call.

    Attributes:
        deadline: Monotonic time after which no more windows are searched.
        logged: Whether the debug image of the windows was already logged.
        polled: Whether a poll already searched the windows.
        window_seconds: Longest time a single window search took.
    """

    deadline: float
    logged: bool = False
    polled: bool = False
    window_seconds: float = 0.0


def window_fallback_enabled() -> bool:
    """
    Return whether the Robot variable enables the window fallback.

    Returns:
        Whether the fallback is enabled.
    """
    try:
        value = BuiltIn().get_variable_value("${OCR_WINDOW_FALLBACK}", True)
    except RobotNotRunningError:
        return True
    return is_truthy(value)


def find_window_regions(
    image: Image.Image,
    region: Region | None = None,
    search_state: WindowSearchState | None = None,
) -> list[Region]:
    """
    Find window candidates, offsetting them when a region was searched.

    Args:
        image: The image to search.
        region: Limit detection and offset candidates to this region.
        search_state: Match Text state used to log windows only once.

    Returns:
        Window candidates in full-image coordinates.
    """
    if region is None:
        windows = detect_windows(image)
    else:
        windows = [
            window.move(region.left, region.top)
            for window in detect_windows(image.crop(region.as_tuple()))
        ]

    # Match Text searches the windows on every poll. Log them once.
    if os.getenv("YARF_LOG_LEVEL") == "DEBUG" and not (
        search_state and search_state.logged
    ):
        if search_state:
            search_state.logged = True
        debug_image = image.copy()
        for window in windows:
            draw = ImageDraw.Draw(debug_image)
            draw.rectangle(
                (window.left, window.top, window.right, window.bottom),
                outline="red",
                width=2,
            )
        log_image(
            debug_image,
            f"Found {len(windows)} window(s) to search for text",
        )
    return windows


def _drop_duplicate_matches(matches: list[dict]) -> list[dict]:
    """
    Keep the best match among matches covering the same text.

    Args:
        matches: Matches from several searches.

    Returns:
        Matches sorted by decreasing similarity, without duplicates.
    """
    kept: list[dict] = []
    for match in sorted(matches, key=lambda m: m["similarity"], reverse=True):
        box = match["region"]
        if all(
            intersection_area(box, other["region"])
            <= 0.5 * min(box.area, other["region"].area)
            for other in kept
        ):
            kept.append(match)
    return kept


def search_windows(
    text: str,
    image: Image.Image,
    region: Region | None,
    search: _Search,
    search_state: WindowSearchState | None = None,
) -> list[dict]:
    """
    Repeat a regional text search in each window until the deadline.

    Args:
        text: Text being searched for, used for logging.
        image: Full image in which to find windows.
        region: Region searched before the fallback, if any.
        search: Regional search callback.
        search_state: Match Text deadline and debug-logging state.

    Returns:
        Deduplicated matches found inside windows.
    """
    if not window_fallback_enabled():
        return []

    image = to_image(image)

    def out_of_time() -> bool:
        # The first poll searches every window, as Find Text does, so a
        # short timeout still gets the fallback. Later polls skip a window
        # that would likely end after the deadline.
        return (
            search_state is not None
            and search_state.polled
            and time.monotonic() + search_state.window_seconds
            >= search_state.deadline
        )

    matched_text_regions: list[dict] = []
    for window in find_window_regions(image, region, search_state):
        if out_of_time():
            logger.info(
                f"Stopped searching windows for '{text}' at the timeout"
            )
            break
        started = time.monotonic()
        matched_text_regions.extend(search(window, out_of_time))
        if search_state is not None:
            search_state.window_seconds = max(
                search_state.window_seconds, time.monotonic() - started
            )
    if search_state is not None:
        search_state.polled = True

    matched_text_regions = _drop_duplicate_matches(matched_text_regions)
    if matched_text_regions:
        logger.info(f"Found '{text}' only after searching inside windows")
    return matched_text_regions
