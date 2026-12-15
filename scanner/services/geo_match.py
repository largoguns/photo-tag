"""«Mismo sitio»: two photos of the same place by their geometry (event-matching.md, 1.2).

ORB keypoints (2000) on copies of 800 px, matched with Lowe's ratio test and a RANSAC
homography. At least 25 inliers, a quarter of the good matches, is the same place; the
score (`geo`, 0–1) is 0 below that and grows from 0.5 with the inliers. Expensive: only for
the best 20 candidates of a photo, never for every pair.
"""

from dataclasses import dataclass

import cv2
import numpy as np

SIDE = 800
ORB_POINTS = 2000
LOWE_RATIO = 0.75
RANSAC_PX = 5.0
MIN_INLIERS = 25
MIN_RATIO = 0.25
FULL_INLIERS = 120  # this many inliers or more: geo 1


@dataclass
class GeoMatch:
    inliers: int = 0
    ratio: float = 0.0

    @property
    def same_place(self):
        return self.inliers >= MIN_INLIERS and self.ratio >= MIN_RATIO

    @property
    def score(self):
        if not self.same_place:
            return 0.0
        extra = (self.inliers - MIN_INLIERS) / (FULL_INLIERS - MIN_INLIERS)
        return round(0.5 + 0.5 * float(np.clip(extra, 0, 1)), 3)


def prepare(image):
    """Grey copy of at most SIDE px on its long side."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    scale = SIDE / max(gray.shape[:2])
    if scale < 1:
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return gray


def features(image):
    """(keypoints, descriptors) of an image prepared or not."""
    orb = cv2.ORB_create(nfeatures=ORB_POINTS)
    return orb.detectAndCompute(prepare(image), None)


def match(first, second):
    """GeoMatch of two (keypoints, descriptors)."""
    (kp1, des1), (kp2, des2) = first, second
    if des1 is None or des2 is None or len(kp1) < 8 or len(kp2) < 8:
        return GeoMatch()
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(des1, des2, k=2)
    good = [m for m, *rest in pairs if rest and m.distance < LOWE_RATIO * rest[0].distance]
    if len(good) < 8:
        return GeoMatch()
    src = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    dst = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    _homography, mask = cv2.findHomography(src, dst, cv2.RANSAC, RANSAC_PX)
    if mask is None:
        return GeoMatch()
    inliers = int(mask.sum())
    return GeoMatch(inliers=inliers, ratio=round(inliers / len(good), 3))


def geo(image_a, image_b):
    """The «mismo sitio» score (0–1) of two BGR images."""
    return match(features(image_a), features(image_b)).score


def photo_image(photo):
    """A photo at about SIDE px, from its thumbnails, or None."""
    from django.conf import settings

    from scanner.services.images import photo_path, thumb_path

    # The smallest thumbnail larger than SIDE first (the 1600, as before the 800 existed).
    sizes = sorted(settings.THUMBNAIL_SIZES, key=lambda size: (size <= SIDE, abs(size - SIDE)))
    for path in [
        *(thumb_path(photo.file_name, size) for size in sizes),
        photo_path(photo.file_name),
    ]:
        image = cv2.imread(str(path))
        if image is not None:
            return image
    return None
