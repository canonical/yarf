"""
Image segmentation utilities for matching text regions by color.
"""

from dataclasses import astuple

import cv2
import numpy as np
from PIL import Image, ImageDraw
from robot.api import logger

from yarf.rf_libraries.libraries.image.utils import log_image
from yarf.vendor.RPA.core.geometry import Region
from yarf.vendor.RPA.Images import RGB

# Below this chroma (saturation * value / 255, i.e. max(RGB) - min(RGB)) a
# color is close to grey or black and its hue is mostly noise, so hue is not
# compared.
_MIN_HUE_CHROMA = 20.0

# Minimum number of regions needed to tell a highlighted one from the rest.
MIN_OUTLIER_REGIONS = 3

# Background sampling groups RGB values into bins of 2**shift levels per
# channel. A color is counted together with its neighbouring bins, so noise
# that splits it across a bin boundary does not split its count.
_BACKGROUND_BIN_SHIFT = 4

# A row of a text line whose most common color covers less than this share
# crosses the glyphs.
_INK_ROW_PURITY = 0.9


class SegmentationTool:
    """
    Class implementing segmentation tools used to match text with colors.
    """

    def is_hsv_color_similar(
        self, color1: tuple[int], color2: tuple[int], tolerance: int
    ):
        """
        Check if two colors are similar in HSV color space.

        Compares two colors and determines if they are within the specified tolerance.

        Args:
            color1: First color in HSV format (h, s, v)
            color2: Second color in HSV format (h, s, v)
            tolerance: Allowed difference in % (default: 20)

        Returns:
            True if colors are similar within tolerance, False otherwise
        """
        for i in (0, 2):  # ignore saturation
            upper_bound = int(color1[i] + (255.0 * tolerance / 100.0))
            lower_bound = int(color1[i] - (255.0 * tolerance / 100.0))
            logger.info(
                "Checking if {}={} is between {} and {}".format(
                    ("H" if i == 0 else "V"),
                    color2[i],
                    lower_bound,
                    upper_bound,
                )
            )
            if lower_bound < color2[i] < upper_bound:
                # in the right scale
                continue
            else:
                return False

        return True

    def crop_image_with_padding(
        self,
        image: Image,
        region: Region,
        pad: int = -2,
    ):
        """
        Crop the image to the specified region with padding.

        Args:
            image: Input image (PIL Image)
            region: Region to crop (Region object)
            pad: Padding to apply (positive to expand, negative to shrink)

        Returns:
            Cropped image as a PIL Image
        """

        # If we can't apply pad, just use the original region
        padded_region = region.resize(pad)

        # Clamp to image bounds
        w, h = image.size

        clamped_region = padded_region.clamp(Region(0, 0, w, h))

        # Crop the original image using the region
        return image.crop(clamped_region.as_tuple())

    def convert_image_to_hsv(self, image: Image) -> np.ndarray:
        """
        Convert a PIL image to an HSV numpy array.

        Args:
            image: Input image (PIL Image, RGB)

        Returns:
            The image as a numpy array in HSV color space
        """
        return cv2.cvtColor(np.array(image), cv2.COLOR_RGB2HSV)

    def get_text_mask(self, image: Image) -> np.ndarray:
        """
        Build a binary mask of the text strokes in an image.

        Only the eroded interior of the text mask is kept, dropping the
        anti-aliased border pixels so the sampled color stays stable across
        small bounding-box changes.

        Args:
            image: input image (PIL Image, RGB)

        Returns:
            Binary mask (uint8 0/255) selecting the text stroke pixels
        """
        hsv_image = self.convert_image_to_hsv(image)

        # Build text mask on inner ROI using color-based segmentation
        roi_bgr_inner = cv2.cvtColor(hsv_image, cv2.COLOR_HSV2BGR)
        text_mask_inner = self.segment_text_mask(roi_bgr_inner)

        # Safety fallback: if mask ended empty, treat darkest 30% as text
        if cv2.countNonZero(text_mask_inner) == 0:
            v_channel = hsv_image[:, :, 2]
            thr = np.percentile(v_channel, 30)
            text_mask_inner = (v_channel <= thr).astype(np.uint8) * 255
            text_mask_inner = self.postprocess_mask(text_mask_inner)

        # Drop the anti-aliased rim: keep only the solid stroke interior.
        # Scale the kernel with the crop size so the same fraction of the
        # rim is removed regardless of resolution.
        mask_h, mask_w = text_mask_inner.shape[:2]
        ksize = max(1, round(min(mask_h, mask_w) * 0.05))
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksize, ksize))
        eroded = cv2.erode(text_mask_inner, kernel, iterations=1)
        if cv2.countNonZero(eroded) > 0:
            text_mask_inner = eroded

        return text_mask_inner

    def get_mean_text_color(
        self,
        image: Image,
        mask: np.ndarray | None = None,
    ):
        """
        Calculate the representative color of text strokes in an image.

        This function analyzes the text in an image and computes a robust
        HSV color for the stroke pixels. Only the eroded interior of the
        text mask is sampled (dropping anti-aliased border pixels) and a
        robust per-channel statistic is used, so the result stays stable
        across small bounding-box changes.

        Args:
            image: input image (PIL Image, RGB)
            mask: precomputed text mask (0/255); computed when not provided

        Returns:
            A tuple containing the representative HSV values (h, s, v) of
            the text strokes
        """
        if mask is None:
            mask = self.get_text_mask(image)

        hsv_image = self.convert_image_to_hsv(image)
        return self._robust_hsv_color(hsv_image, mask)

    def get_background_color(self, image: Image):
        """
        Sample the representative background (non-text) color of a text line.

        The pixels are grouped into coarse color bins. When the rows just
        above and below the glyphs share one color, that color is the
        background: a highlight bar extends past the glyphs, so this holds
        even when the highlighted text is drawn in the normal background
        color. Otherwise the most common color in the middle half of the line
        is used, since text strokes cover less of it than the fill behind
        them, and it stays clear of neighbouring rows in tightly packed menus.

        Args:
            image: The text line (PIL Image, RGB).

        Returns:
            A tuple containing the representative HSV values (h, s, v) of the
            background
        """
        bins = self._color_bins(image)
        selected = self._text_border_mask(bins)
        if selected is None:
            height = bins.shape[0]
            quarter = height // 4
            selected = np.zeros(bins.shape[:2], dtype=bool)
            selected[quarter : height - quarter] = True

        _, dominant, _ = self._most_common(bins[selected])
        hsv = self.convert_image_to_hsv(image)
        return self._circular_median_hsv(hsv[selected][dominant])

    @staticmethod
    def _color_bins(image: Image) -> np.ndarray:
        """
        Group the pixels of an image into coarse RGB color bins.

        Args:
            image: Input image (PIL Image).

        Returns:
            An array of shape (height, width, 3) holding the bin of each
            channel of each pixel.
        """
        rgb = np.asarray(image.convert("RGB")).astype(np.int32)
        return rgb >> _BACKGROUND_BIN_SHIFT

    @staticmethod
    def _most_common(bins: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
        """
        Find the most common color among pixel color bins.

        Each bin is counted together with the bins next to it, so a color
        split across a bin boundary by noise keeps its whole count.

        Args:
            bins: A non-empty array of shape (N, 3) of pixel color bins.

        Returns:
            The most common bin, a mask of the pixels within one bin of it,
            and the fraction of pixels in that mask.
        """
        unique, counts = np.unique(bins, axis=0, return_counts=True)
        near = np.abs(unique[:, None] - unique[None, :]).max(axis=2) <= 1
        best = unique[np.argmax(near @ counts)]
        mask = np.abs(bins - best).max(axis=1) <= 1
        return best, mask, float(mask.mean())

    def _text_border_mask(self, bins: np.ndarray) -> np.ndarray | None:
        """
        Select the rows bordering the glyphs of a text line.

        Rows crossing glyphs mix colors, the others are a single color. The
        outer columns are ignored, since a highlight bar may stop short of the
        OCR box.

        Args:
            bins: Per-pixel color bins of the text line, of shape
                (height, width, 3).

        Returns:
            A mask of the rows directly above and below the glyphs, or None
            when the glyphs reach the top or bottom of the line, or the two
            rows differ in color.
        """
        height, width = bins.shape[:2]
        trim = min(max(width // 8, height // 4), (width - 1) // 2)
        core = bins[:, trim : width - trim]
        ink = [self._most_common(row)[2] < _INK_ROW_PURITY for row in core]
        ink_rows = np.flatnonzero(ink)
        if ink_rows.size == 0:
            return None

        # The glyphs of this line are the block of mixed rows nearest the
        # middle; a margin may reach into the glyphs of a neighbouring row.
        above = below = ink_rows[np.argmin(np.abs(ink_rows - height // 2))]
        while above >= 0 and ink[above]:
            above -= 1
        while below < height and ink[below]:
            below += 1
        if above < 0 or below >= height:
            return None
        top_color, _, _ = self._most_common(core[above])
        bottom_color, _, _ = self._most_common(core[below])
        if np.abs(top_color - bottom_color).max() > 1:
            return None

        mask = np.zeros(bins.shape[:2], dtype=bool)
        mask[[above, below], trim : width - trim] = True
        return mask

    def _is_background_similar(
        self,
        color1: tuple,
        color2: tuple,
        tolerance: int,
    ) -> bool:
        """
        Check whether two background colors match within tolerance.

        Unlike `is_hsv_color_similar`, this accounts for OpenCV's 0-179
        circular hue range (including the 0/179 wraparound) and only compares
        hue and value, which is what distinguishes a highlighted background
        from the common one. Hue is ignored when either color is near grey or
        black (see `_hue_distance`).

        Args:
            color1: First color in HSV (h, s, v).
            color2: Second color in HSV (h, s, v).
            tolerance: Allowed difference in percent.

        Returns:
            True if the colors are within tolerance, False otherwise.
        """
        hue_diff = self._hue_distance(color1, color2)
        value_diff = abs(color1[2] - color2[2])
        hue_threshold = 180.0 * tolerance / 100.0
        value_threshold = 255.0 * tolerance / 100.0
        return hue_diff <= hue_threshold and value_diff <= value_threshold

    @staticmethod
    def _hue_distance(color1: tuple, color2: tuple) -> float:
        """
        Compute the circular hue distance between two HSV colors.

        OpenCV hue is in 0-179, so the distance wraps around at 180. When
        either color has a low chroma (near grey or black) its hue is mostly
        noise, so the distance is reported as 0.

        Args:
            color1: First color in HSV (h, s, v).
            color2: Second color in HSV (h, s, v).

        Returns:
            The hue distance in 0-90, or 0 if hue is not meaningful.
        """
        chroma1 = color1[1] * color1[2] / 255.0
        chroma2 = color2[1] * color2[2] / 255.0
        if min(chroma1, chroma2) < _MIN_HUE_CHROMA:
            return 0.0

        hue_diff = abs(color1[0] - color2[0])
        return min(hue_diff, 180.0 - hue_diff)

    def find_outlier_region_index(
        self,
        image: Image,
        regions: list[Region],
        tolerance: int = 20,
    ) -> int | None:
        """
        Find the region whose background color stands out from the rest.

        In a keyboard-driven menu the selected item is drawn with a distinct
        background (an inverted or highlighted bar). Given the regions of the
        menu items, this samples each item's background color and returns the
        index of the one that deviates from the common background, without
        needing to know the highlight color in advance.

        At least `MIN_OUTLIER_REGIONS` regions are required: the common
        background is the median of all of them, so with only two regions it
        falls halfway between both and neither can be told apart.

        Args:
            image: The image the regions were detected in (PIL Image, RGB).
            regions: The item regions to compare.
            tolerance: Allowed background color difference in percent, beyond
                which a region is considered highlighted.

        Returns:
            The index of the highlighted region, or None when fewer than
            `MIN_OUTLIER_REGIONS` regions are given or none stands out.
        """
        if len(regions) < MIN_OUTLIER_REGIONS:
            return None

        backgrounds = [
            self.get_background_color(
                self.crop_image_with_padding(image, region, pad=2)
            )
            for region in regions
        ]

        consensus = self._consensus_hsv_color(backgrounds)

        best_index = None
        best_deviation = 0.0
        for index, background in enumerate(backgrounds):
            if self._is_background_similar(consensus, background, tolerance):
                continue
            deviation = self._hue_distance(background, consensus) + abs(
                background[2] - consensus[2]
            )
            if deviation > best_deviation:
                best_deviation = deviation
                best_index = index

        log_image(
            self.create_background_comparison_image(
                backgrounds, consensus, best_index
            ),
            "Highlight detection: line backgrounds vs consensus "
            "(outlier boxed in red)",
        )

        return best_index

    def create_background_comparison_image(
        self,
        backgrounds: list,
        consensus: tuple,
        outlier_index: int | None = None,
        swatch_size: int = 80,
    ) -> Image.Image:
        """
        Build an image comparing each line's background to the consensus.

        The leftmost swatch shows the consensus (common) background color and
        the numbered swatches show each line's sampled background, so the
        highlighted line can be seen as the color outlier. The detected
        outlier, if any, is boxed in red.

        Args:
            backgrounds: Per-line background colors in HSV (h, s, v).
            consensus: The consensus background color in HSV (h, s, v).
            outlier_index: Index of the detected outlier line, if any.
            swatch_size: Side length in pixels of each color square.

        Returns:
            A PIL image with the consensus and per-line color swatches.
        """
        gap = 8
        label_height = 20
        count = len(backgrounds) + 1
        width = count * (swatch_size + gap) + gap
        height = swatch_size + label_height * 2
        image = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(image)

        def draw_swatch(x: int, hsv: tuple, label: str, boxed: bool) -> None:
            rgb = self.convert_hsv_to_rgb(
                (int(hsv[0]), int(hsv[1]), int(hsv[2]))
            )
            draw.rectangle(
                (x, label_height, x + swatch_size, label_height + swatch_size),
                fill=rgb,
                outline=(0, 0, 0),
            )
            if boxed:
                draw.rectangle(
                    (
                        x - 3,
                        label_height - 3,
                        x + swatch_size + 3,
                        label_height + swatch_size + 3,
                    ),
                    outline=(255, 0, 0),
                    width=3,
                )
            draw.text((x, 4), label, fill=(0, 0, 0))

        x = gap
        draw_swatch(x, consensus, "consensus", False)
        x += swatch_size + gap
        for index, background in enumerate(backgrounds):
            draw_swatch(x, background, str(index), index == outlier_index)
            x += swatch_size + gap

        return image

    def _consensus_hsv_color(self, colors: list):
        """
        Compute a representative HSV color shared by most of the given colors.

        Uses the median for saturation and value and a circular median for
        hue, so a highlighted minority cannot skew the consensus the way an
        arithmetic mean would.

        Args:
            colors: Sequence of (h, s, v) tuples.

        Returns:
            A tuple of consensus (h, s, v) values.
        """
        return self._circular_median_hsv(np.array(colors, dtype=np.float64))

    @staticmethod
    def _circular_median_hsv(hsv: np.ndarray) -> tuple:
        """
        Compute the median HSV color of an (N, 3) array of HSV values.

        Uses the median for saturation and value and a circular median for
        hue: hue is circular (0..179 in OpenCV), so the median is taken on the
        angle and the 0/179 wraparound cannot distort the result.

        Args:
            hsv: Array of shape (N, 3) holding (h, s, v) rows.

        Returns:
            A tuple of median (h, s, v) values.
        """
        hsv = hsv.astype(np.float64)
        saturation = float(np.median(hsv[:, 1]))
        value = float(np.median(hsv[:, 2]))

        hue_rad = hsv[:, 0] * (2.0 * np.pi / 180.0)
        median_sin = np.median(np.sin(hue_rad))
        median_cos = np.median(np.cos(hue_rad))
        hue = (np.arctan2(median_sin, median_cos) % (2.0 * np.pi)) * (
            180.0 / (2.0 * np.pi)
        )

        return (hue, saturation, value)

    def _robust_hsv_color(
        self,
        hsv_image: np.ndarray,
        mask: np.ndarray,
    ):
        """
        Compute a robust representative HSV color over the masked pixels.

        Uses the median for saturation and value and a circular median for
        hue, so a minority of residual border or background pixels cannot
        skew the result the way an arithmetic mean would.

        Args:
            hsv_image: image in HSV color space
            mask: binary mask (0/255) selecting text pixels

        Returns:
            A tuple of representative (h, s, v) values
        """
        pixels = hsv_image[mask == 255]
        if pixels.size == 0:
            return cv2.mean(hsv_image, mask=mask)[:3]

        return self._circular_median_hsv(pixels)

    def postprocess_mask(
        self,
        mask: Image,
        min_area: int = 25,
        open_ksize: int = 1,
        close_ksize: int = 1,
    ):
        """
        Helper to clean a binary mask (remove tiny blobs, smooth edges)

        Args:
            mask: Input binary mask to be post-processed
            min_area: minimum area to keep a connected component
            open_ksize: kernel size for morphological opening
            close_ksize: kernel size for morphological closing

        Returns:
            Cleaned and smoothed mask as numpy array
        """
        if open_ksize > 0:
            kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (open_ksize, open_ksize)
            )
            mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
        if close_ksize > 0:
            kernel = cv2.getStructuringElement(
                cv2.MORPH_ELLIPSE, (close_ksize, close_ksize)
            )
            mask = cv2.morphologyEx(
                mask, cv2.MORPH_CLOSE, kernel, iterations=1
            )

        # remove small connected components
        num, labels, stats, _ = cv2.connectedComponentsWithStats(
            mask, connectivity=8
        )
        keep = np.zeros_like(mask)
        for i in range(1, num):
            if stats[i, cv2.CC_STAT_AREA] >= min_area:
                keep[labels == i] = 255
        return keep

    def _build_kmeans_masks(
        self, lab: np.ndarray, h: int, w: int
    ) -> tuple[np.ndarray, np.ndarray]:
        """
        Build candidate text masks using K-means clustering on Lab color space.

        Args:
            lab: Input image in Lab color space
            h: Image height in pixels
            w: Image width in pixels

        Returns:
            A tuple of two binary masks corresponding to the two k-means clusters
        """
        lab_pixels = lab.reshape((-1, 3)).astype(np.float32)
        criteria = (
            cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER,
            20,
            0.5,
        )
        _ret, labels, _centers = cv2.kmeans(
            lab_pixels, 2, None, criteria, 3, cv2.KMEANS_PP_CENTERS
        )
        labels = labels.reshape((h, w))
        mask_k0 = self.postprocess_mask((labels == 0).astype(np.uint8) * 255)
        mask_k1 = self.postprocess_mask((labels == 1).astype(np.uint8) * 255)
        return mask_k0, mask_k1

    def _build_contrast_mask(
        self, gray: np.ndarray, hsv: np.ndarray
    ) -> np.ndarray:
        """
        Build a contrast-based text mask combining dark and saturated regions.

        Args:
            gray: Grayscale image as numpy array
            hsv: Image in HSV color space as numpy array

        Returns:
            Binary mask highlighting dark or highly saturated regions
        """
        _thr, otsu = cv2.threshold(
            gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU
        )
        dark_text = cv2.bitwise_not(otsu)
        saturation = hsv[:, :, 1]
        s_med = int(np.median(saturation))
        sat_text = (saturation > min(s_med + 20, 255)).astype(np.uint8) * 255
        return self.postprocess_mask(cv2.bitwise_or(dark_text, sat_text))

    def _select_best_mask(
        self,
        candidates: list[np.ndarray],
        h: int,
        w: int,
        edges: np.ndarray,
    ) -> np.ndarray:
        """
        Score candidate masks by edge density and select the best one.

        Args:
            candidates: List of binary mask arrays to evaluate
            h: Image height in pixels
            w: Image width in pixels
            edges: Edge map used to score mask quality

        Returns:
            The candidate mask with the highest edge-density score
        """

        def score(mask):
            area = max(cv2.countNonZero(mask), 1)
            edge_overlap = cv2.countNonZero(cv2.bitwise_and(edges, mask))
            frac = area / float(h * w)
            penalty = 0.35 if frac < 0.005 or frac > 0.65 else 1.0
            return (edge_overlap / area) * penalty

        scored = sorted(
            ((m, score(m)) for m in candidates),
            key=lambda x: x[1],
            reverse=True,
        )
        best_mask, _ = scored[0]
        frac_best = cv2.countNonZero(best_mask) / float(h * w)
        if (frac_best < 0.003 or frac_best > 0.80) and len(scored) > 1:
            best_mask, _ = scored[1]
        return best_mask

    def segment_text_mask(self, bgr_roi: np.ndarray):
        """
        Returns a binary mask (uint8 0/255) of likely text strokes within ROI.

        Args:
            bgr_roi: Input image (BGR or RGB format)

        Returns:
            Binary mask with text regions marked as 1, background as 0
        """
        h, w = bgr_roi.shape[:2]
        if h == 0 or w == 0:
            return np.zeros((h, w), np.uint8)

        # Mild denoise to stabilize clustering
        bgr_blur = cv2.bilateralFilter(
            bgr_roi, d=5, sigmaColor=50, sigmaSpace=5
        )

        # Prepare color spaces
        lab = cv2.cvtColor(bgr_blur, cv2.COLOR_BGR2LAB)
        hsv = cv2.cvtColor(bgr_blur, cv2.COLOR_BGR2HSV)
        gray = cv2.cvtColor(bgr_blur, cv2.COLOR_BGR2GRAY)

        mask_k0, mask_k1 = self._build_kmeans_masks(lab, h, w)
        mask_contrast = self._build_contrast_mask(gray, hsv)

        # Score masks by edge density per area
        edges = cv2.Canny(gray, 50, 150)
        return self._select_best_mask(
            [mask_k0, mask_k1, mask_contrast], h, w, edges
        )

    def convert_rgb_to_hsv(self, color: RGB):
        """
        Convert an RGB color to HSV color space.

        Args:
            color: Input color as an RGB dataclass instance

        Returns:
            HSV representation of the color as a numpy array
        """
        return cv2.cvtColor(
            np.array([[astuple(color)]], dtype=np.uint8), cv2.COLOR_RGB2HSV
        )[0, 0]

    def convert_hsv_to_rgb(self, color: tuple[int, int, int]):
        """
        Convert an HSV color to an RGB tuple.

        Args:
            color: Input color in HSV format (h, s, v)

        Returns:
            RGB representation of the color as a (r, g, b) tuple
        """
        rgb = cv2.cvtColor(
            np.array([[color]], dtype=np.uint8), cv2.COLOR_HSV2RGB
        )[0, 0]
        return int(rgb[0]), int(rgb[1]), int(rgb[2])

    def create_color_comparison_image(
        self,
        expected_hsv: tuple[int, int, int],
        detected_hsv: tuple[int, int, int],
        swatch_size: int = 120,
    ) -> Image.Image:
        """
        Build an image comparing two HSV colors as side-by-side swatches.

        The left square shows the expected color to match and the right
        square shows the mean color detected by the algorithm, so they can
        be compared visually.

        Args:
            expected_hsv: Expected color to match in HSV format (h, s, v)
            detected_hsv: Detected mean color in HSV format (h, s, v)
            swatch_size: Side length in pixels of each color square

        Returns:
            A PIL image with both colors drawn as labelled squares
        """
        label_height = 24
        gap = 10
        width = swatch_size * 2 + gap
        height = swatch_size + label_height
        comparison = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(comparison)

        expected_rgb = self.convert_hsv_to_rgb(expected_hsv)
        detected_rgb = self.convert_hsv_to_rgb(detected_hsv)

        draw.rectangle(
            (0, label_height, swatch_size, label_height + swatch_size),
            fill=expected_rgb,
            outline=(0, 0, 0),
        )
        draw.rectangle(
            (
                swatch_size + gap,
                label_height,
                swatch_size * 2 + gap,
                label_height + swatch_size,
            ),
            fill=detected_rgb,
            outline=(0, 0, 0),
        )

        draw.text((0, 0), "Expected", fill=(0, 0, 0))
        draw.text((swatch_size + gap, 0), "Detected", fill=(0, 0, 0))

        return comparison
