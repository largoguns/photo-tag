"""QR codes as SVG, to open on the phone what is on the computer's screen. Made here with
OpenCV: the address goes to no other service."""

import cv2
from django.utils.html import format_html

QUIET = 4  # modules of white margin the readers need


def matrix(text):
    """Rows of booleans (dark modules) of the QR of `text`, without margin."""
    image = cv2.QRCodeEncoder.create().encode(text)
    dark = image < 128
    rows = dark.any(axis=1).nonzero()[0]
    columns = dark.any(axis=0).nonzero()[0]
    return dark[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]


def svg(text):
    dark = matrix(text)
    size = len(dark) + 2 * QUIET
    path = "".join(
        f"M{x + QUIET} {y + QUIET}h1v1h-1z"
        for y, row in enumerate(dark)
        for x, on in enumerate(row)
        if on
    )
    # Black on white in both themes: some readers do not see it the other way round.
    return format_html(
        '<svg class="qr" viewBox="0 0 {0} {0}" shape-rendering="crispEdges" aria-hidden="true">'
        '<rect width="{0}" height="{0}" fill="#fff"/><path d="{1}" fill="#000"/></svg>',
        size,
        path,
    )
