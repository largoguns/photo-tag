"""Synthetic shots of a print for the mobile scan tests: a test photo on a dark table, seen
with a different perspective in each shot and a white glare spot that moves."""

import cv2
import numpy as np

from tests.scanner.test_external_fit import photo as textured_photo

PRINT = (600, 800)  # height, width of the print
FRAME = (1500, 2000)  # height, width of each shot


def print_image(seed=3):
    return textured_photo(seed=seed, size=PRINT)


def shot(print_img, corners, glare=None, background=(30, 32, 35), blur=0, table_noise=True):
    """The print seen at `corners` (TL, TR, BR, BL in the shot), with a glare spot at
    `glare` (x, y, radius) in print coordinates."""
    height, width = print_img.shape[:2]
    img = print_img.copy()
    if glare is not None:
        x, y, radius = glare
        spot = np.zeros((height, width), np.float32)
        cv2.circle(spot, (x, y), radius, 1.0, -1)
        spot = cv2.GaussianBlur(spot, (0, 0), radius / 4)[..., None]
        img = (img * (1 - spot) + 250 * spot).astype(np.uint8)
    source = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    matrix = cv2.getPerspectiveTransform(source, np.float32(corners))
    frame = np.full((*FRAME, 3), background, np.uint8)
    if table_noise:
        rng = np.random.default_rng(0)
        noise = rng.integers(-4, 5, frame.shape)
        frame = np.clip(frame.astype(int) + noise, 0, 255).astype(np.uint8)
    warped = cv2.warpPerspective(img, matrix, FRAME[::-1])
    covered = cv2.warpPerspective(np.full((height, width), 255, np.uint8), matrix, FRAME[::-1])
    frame[covered > 0] = warped[covered > 0]
    if blur:
        kernel = np.zeros((blur, blur), np.float32)
        kernel[blur // 2, :] = 1 / blur
        frame = cv2.filter2D(frame, -1, kernel)
    return frame


CORNERS = [
    [[400, 300], [1600, 320], [1580, 1200], [420, 1180]],  # centred
    [[380, 280], [1620, 340], [1600, 1230], [360, 1160]],
    [[430, 330], [1560, 290], [1620, 1170], [440, 1210]],
    [[410, 260], [1590, 300], [1570, 1150], [390, 1220]],
    [[390, 320], [1610, 280], [1590, 1210], [430, 1170]],
]
GLARES = [(250, 200, 90), (560, 380, 90), (200, 430, 90), (600, 150, 90), (400, 300, 90)]


def batch(seed=3, glares=GLARES, corners=CORNERS, **extra):
    image = print_image(seed)
    return image, [shot(image, c, g, **extra) for c, g in zip(corners, glares, strict=False)]


PAGE = (1400, 1000)  # height, width of an album page
PAGE_SLOTS = {
    2: [(80, 100, 560, 840), (760, 100, 560, 840)],
    3: [(80, 80, 500, 380), (80, 540, 500, 380), (680, 260, 620, 480)],
    4: [(80, 80, 520, 380), (80, 540, 520, 380), (720, 80, 520, 380), (720, 540, 520, 380)],
}


def album_page(count, background="black", seed=5):
    """An album page (already straightened) with `count` photos on a dark, coloured or
    textured background. Returns (page, slots as (top, left, height, width))."""
    height, width = PAGE
    rng = np.random.default_rng(seed)
    if background == "black":
        page = np.full((height, width, 3), (22, 20, 20), np.uint8)
    elif background == "colour":
        page = np.full((height, width, 3), (40, 50, 120), np.uint8)  # dark red card
    else:  # textured: a grain and a weave
        base = np.full((height, width, 3), (60, 70, 85), np.float32)
        weave = 10 * np.sin(np.arange(width) / 3.0)[None, :, None]
        grain = rng.normal(0, 6, (height, width, 1))
        page = np.clip(base + weave + grain, 0, 255).astype(np.uint8)
    slots = PAGE_SLOTS.get(count, [])
    for index, (top, left, h, w) in enumerate(slots):
        page[top : top + h, left : left + w] = textured_photo(seed=seed + index, size=(h, w))
    return page, slots


def table(kind, seed=1):
    """A table as the phone sees it: wood grain, light laminate or dark cloth, with the
    uneven light of a room (brighter towards a window)."""
    height, width = FRAME
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    light = 0.8 + 0.35 * (x / width)  # a window on the right
    if kind == "wood":
        grain = 18 * np.sin(y / 9 + 4 * np.sin(x / 300)) + rng.normal(0, 5, (height, width))
        base = np.stack([60 + grain * 0.6, 95 + grain, 140 + grain], axis=2)
    elif kind == "light":
        base = np.stack([np.full((height, width), v, np.float32) for v in (200, 205, 210)], axis=2)
        base += rng.normal(0, 3, (height, width, 1))
    else:  # dark cloth
        base = np.stack([np.full((height, width), v, np.float32) for v in (40, 38, 45)], axis=2)
        base += rng.normal(0, 6, (height, width, 1))
    return np.clip(base * light[..., None], 0, 255).astype(np.uint8)


def bordered_print(seed=3, border=30):
    """A print with the white border of old copies."""
    image = print_image(seed)
    image[:border], image[-border:], image[:, :border], image[:, -border:] = 235, 235, 235, 235
    return image


def on_table(print_img, corners, surface, glare=None):
    """`shot` over a table picture instead of a flat colour."""
    frame = shot(print_img, corners, glare, table_noise=False)
    height, width = print_img.shape[:2]
    source = np.float32([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]])
    matrix = cv2.getPerspectiveTransform(source, np.float32(corners))
    covered = cv2.warpPerspective(np.full((height, width), 255, np.uint8), matrix, FRAME[::-1])
    out = surface.copy()
    out[covered > 0] = frame[covered > 0]
    return out


# The print filling most of the frame, as the guide asks.
BIG = [[150, 120], [1850, 140], [1830, 1390], [170, 1370]]
