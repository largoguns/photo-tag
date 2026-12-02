"""Classic face morphing (docs/spec/videos.md, 6.2): plain geometry, nothing generated.

Both faces get the same Delaunay triangulation, made on the mean of their points plus 8
fixed points on the canvas border (so the background deforms smoothly too). For a factor
t, the points are interpolated, each image is warped triangle by triangle onto them
(one affine transform per triangle) and the two results are blended with weight t.

The warp is vectorised: a map with the triangle of each pixel is painted with
fillConvexPoly, every pixel gets its source position from the inverse affine transform of
its triangle with numpy, and cv2.remap samples the image. About a thousand triangles per
frame cost no Python loop over pixels.
"""

import cv2
import numpy as np

from videos.services.timeline import ease_in_out

NO_TRIANGLE = np.iinfo(np.uint16).max
# The warp maps are computed at 1/MAP_STEP of the resolution and enlarged: a piecewise
# affine warp is continuous, so this barely changes it and makes each frame ~3× faster.
MAP_STEP = 2


def border_points(canvas):
    """Corners and middles of the four sides of the canvas."""
    w, h = canvas.width - 1, canvas.height - 1
    return np.array(
        [(0, 0), (w / 2, 0), (w, 0), (w, h / 2), (w, h), (w / 2, h), (0, h), (0, h / 2)],
        np.float64,
    )


def with_border(points, canvas):
    """Face points kept inside the canvas, followed by the 8 border points."""
    limit = (canvas.width - 1, canvas.height - 1)
    inside = np.clip(np.asarray(points, np.float64), (0, 0), limit)
    return np.vstack([inside, border_points(canvas)])


def triangulate(points, canvas):
    """(T, 3) indices into `points` of a Delaunay triangulation covering the canvas."""
    subdiv = cv2.Subdiv2D((0, 0, canvas.width, canvas.height))
    for x, y in points:
        subdiv.insert((float(x), float(y)))
    triangles = []
    for row in subdiv.getTriangleList():
        corners = row.reshape(3, 2)
        if (
            (corners < 0).any()
            or (corners[:, 0] >= canvas.width).any()
            or (corners[:, 1] >= canvas.height).any()
        ):
            continue  # a triangle using the subdivision's virtual outer vertices
        # Map each corner to the point it came from (duplicates collapse onto one).
        indices = [int(np.argmin(((points - corner) ** 2).sum(axis=1))) for corner in corners]
        if len(set(indices)) == 3:
            triangles.append(indices)
    return np.array(triangles, np.int64).reshape(-1, 3)


def _inverse_affines(src, dst, triangles):
    """(T, 2, 3) affine transforms mapping each dst triangle onto its src triangle."""
    d = dst[triangles]  # (T, 3, 2)
    s = src[triangles]
    ones = np.ones((len(triangles), 3, 1))
    d_h = np.concatenate([d, ones], axis=2)  # rows (x, y, 1) of each corner
    det = np.linalg.det(d_h)
    ok = np.abs(det) > 1e-9
    matrices = np.zeros((len(triangles), 2, 3))
    matrices[:, 0, 0] = matrices[:, 1, 1] = 1.0  # identity for degenerate triangles
    # Solve d_h @ M^T = s for each triangle: M^T = inv(d_h) @ s.
    matrices[ok] = np.transpose(np.linalg.solve(d_h[ok], s[ok]), (0, 2, 1))
    return matrices, ok


class Morph:
    """Morph from (frame_a, points_a) to (frame_b, points_b) on the same canvas."""

    def __init__(self, frame_a, points_a, frame_b, points_b, canvas):
        self.canvas = canvas
        self.frame_a, self.frame_b = frame_a, frame_b
        self.points_a = with_border(points_a, canvas)
        self.points_b = with_border(points_b, canvas)
        self.triangles = triangulate((self.points_a + self.points_b) / 2, canvas)
        # Sample grid of the maps, in canvas pixels (every MAP_STEP pixels).
        self._small = (-(-canvas.width // MAP_STEP), -(-canvas.height // MAP_STEP))
        ys, xs = np.mgrid[0 : self._small[1], 0 : self._small[0]].astype(np.float32)
        self._xs, self._ys = xs * MAP_STEP, ys * MAP_STEP

    def _triangle_map(self, points, valid):
        """uint16 map (on the sample grid) with the triangle covering each sample."""
        index = np.full((self._small[1], self._small[0]), NO_TRIANGLE, np.uint16)
        scaled = points / MAP_STEP
        for i, triangle in enumerate(self.triangles):
            if valid[i]:
                cv2.fillConvexPoly(index, np.round(scaled[triangle]).astype(np.int32), int(i))
        return index

    def _warp(self, image, src, dst, index):
        matrices, _ = _inverse_affines(src, dst, self.triangles)
        covered = index != NO_TRIANGLE
        chosen = matrices[np.where(covered, index, 0)].astype(np.float32)  # (h, w, 2, 3)
        xs, ys = self._xs, self._ys
        map_x = chosen[..., 0, 0] * xs + chosen[..., 0, 1] * ys + chosen[..., 0, 2]
        map_y = chosen[..., 1, 0] * xs + chosen[..., 1, 1] * ys + chosen[..., 1, 2]
        map_x = np.where(covered, map_x, xs)  # rounding gaps: keep the pixel where it is
        map_y = np.where(covered, map_y, ys)
        size = (self.canvas.width, self.canvas.height)
        if MAP_STEP > 1:
            # Sample (i, j) is canvas pixel (i·step, j·step): enlarge keeping that grid.
            full = (self._small[0] * MAP_STEP, self._small[1] * MAP_STEP)
            map_x = cv2.resize(map_x, full, interpolation=cv2.INTER_LINEAR)[: size[1], : size[0]]
            map_y = cv2.resize(map_y, full, interpolation=cv2.INTER_LINEAR)[: size[1], : size[0]]
        return cv2.remap(
            image, map_x, map_y, interpolation=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT
        )

    def points_at(self, t):
        return (1 - t) * self.points_a + t * self.points_b

    def frame(self, t, eased=True):
        """The morph at t in [0, 1] (eased so it starts and ends gently)."""
        t = float(ease_in_out(t)) if eased else min(1.0, max(0.0, t))
        if t <= 0.0:
            return self.frame_a
        if t >= 1.0:
            return self.frame_b
        points = self.points_at(t)
        _, valid = _inverse_affines(self.points_a, points, self.triangles)
        index = self._triangle_map(points, valid)
        warped_a = self._warp(self.frame_a, self.points_a, points, index)
        warped_b = self._warp(self.frame_b, self.points_b, points, index)
        return cv2.addWeighted(warped_a, 1.0 - t, warped_b, t, 0)
