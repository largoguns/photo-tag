"""File responses with HTTP Range support, needed by <video> (Safari/iOS refuses without).

Open-ended ranges («bytes=0-», what browsers send while playing) are answered with at
most RANGE_CHUNK bytes: the browser asks for the next piece when it needs it, so a
playing video never holds a Gunicorn worker for the length of the whole file.
"""

import re

from django.http import FileResponse, HttpResponse, StreamingHttpResponse

RANGE_CHUNK = 4 * 1024 * 1024
READ_BLOCK = 64 * 1024
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _read(path, start, length):
    with path.open("rb") as handle:
        handle.seek(start)
        while length > 0:
            block = handle.read(min(READ_BLOCK, length))
            if not block:
                break
            length -= len(block)
            yield block


def parse_range(header, size):
    """(start, end) inclusive for a single «bytes=a-b» range, None if absent/unusable.

    Returns "invalid" for a range that cannot be satisfied.
    """
    match = _RANGE.match((header or "").strip())
    if not match:
        return None
    first, last = match.groups()
    if not first and not last:
        return None
    if not first:  # suffix: the last N bytes
        length = int(last)
        if length == 0:
            return "invalid"
        return max(0, size - length), size - 1
    start = int(first)
    if start >= size:
        return "invalid"
    end = min(int(last), size - 1) if last else min(size - 1, start + RANGE_CHUNK - 1)
    if end < start:
        return "invalid"
    return start, end


def ranged_file_response(
    request, path, content_type, filename=None, attachment=False, cache_control=None
):
    size = path.stat().st_size
    byte_range = parse_range(request.headers.get("Range"), size)
    if byte_range == "invalid":
        response = HttpResponse(status=416)
        response["Content-Range"] = f"bytes */{size}"
    elif byte_range is None:
        response = FileResponse(
            path.open("rb"), content_type=content_type, as_attachment=attachment, filename=filename
        )
    else:
        start, end = byte_range
        response = StreamingHttpResponse(
            _read(path, start, end - start + 1), status=206, content_type=content_type
        )
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
        response["Content-Length"] = str(end - start + 1)
        if filename:
            disposition = "attachment" if attachment else "inline"
            response["Content-Disposition"] = f'{disposition}; filename="{filename}"'
    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = cache_control or "private, max-age=3600"
    return response
