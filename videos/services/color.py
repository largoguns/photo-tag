"""Colour homogenisation of the source images (docs/videos.md, 7.1).

Styles fit a Grader on all the images of a video and apply it to each one before
compositing, so the correction is stable over time (no flicker within a photo).
"""

import cv2
import numpy as np

NATURAL = "natural"
BW = "bw"
SEPIA = "sepia"
MODES = (NATURAL, BW, SEPIA)

# Limits of the per-channel gray-world gain, so photos dominated by one colour
# (a red dress, the sea) are not turned grey.
GAIN_LIMITS = (0.7, 1.4)
# How far each image's mean luminance moves towards the mean of all of them (0..1).
LUMINANCE_STRENGTH = 0.6
# Classic sepia matrix written for BGR pixels (rows give the output B, G, R channels).
SEPIA_MATRIX = np.array(
    [
        [0.131, 0.534, 0.272],
        [0.168, 0.686, 0.349],
        [0.189, 0.769, 0.393],
    ],
    np.float32,
)


def gray_world(image):
    """White balance: scale each channel so that their means are equal."""
    pixels = image.reshape(-1, 3).astype(np.float32)
    means = pixels.mean(axis=0)
    if means.min() < 1:
        return image
    gains = np.clip(means.mean() / means, *GAIN_LIMITS)
    return np.clip(image.astype(np.float32) * gains, 0, 255).astype(np.uint8)


def mean_luminance(image):
    """Mean L of the image in Lab, from 0 to 1."""
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    return float(lab[..., 0].mean()) / 255.0


def luminance_towards(image, target, strength=LUMINANCE_STRENGTH):
    """Gamma on the L channel so the mean luminance moves towards `target` (0..1)."""
    current = mean_luminance(image)
    if not 0.02 < current < 0.98 or target is None:
        return image
    desired = float(np.clip(current + strength * (target - current), 0.05, 0.95))
    gamma = np.log(desired) / np.log(current)
    lut = np.clip(((np.arange(256) / 255.0) ** gamma) * 255.0, 0, 255).astype(np.uint8)
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.LUT(lab[..., 0], lut)
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def black_and_white(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def sepia(image):
    toned = cv2.transform(image.astype(np.float32), SEPIA_MATRIX)
    return np.clip(toned, 0, 255).astype(np.uint8)


class Grader:
    """Colour mode + the target luminance learnt from all the images of a video."""

    def __init__(self, mode=NATURAL, target_luminance=None):
        self.mode = mode if mode in MODES else NATURAL
        self.target_luminance = target_luminance

    @classmethod
    def fit(cls, mode, images):
        images = [image for image in images if image is not None and image.size]
        target = None
        if images:
            target = float(np.mean([mean_luminance(gray_world(image)) for image in images]))
        return cls(mode, target)

    def apply(self, image):
        image = luminance_towards(gray_world(image), self.target_luminance)
        if self.mode == BW:
            return black_and_white(image)
        if self.mode == SEPIA:
            return sepia(image)
        return image
