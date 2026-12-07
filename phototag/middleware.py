class HtmxMiddleware:
    """Flag requests made by HTMX that expect an HTML fragment instead of a full page."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.htmx_partial = (
            request.headers.get("HX-Request") == "true"
            and request.headers.get("HX-Boosted") != "true"
        )
        response = self.get_response(request)
        response.headers.setdefault("Vary", "HX-Request")
        return response


class ImageVaryMiddleware:
    """Image responses without Vary (docs/spec/security.md, images).

    HTMX, the language and the session add «Vary: HX-Request, Accept-Language, Cookie» to
    every response, so any cookie change (signing in, the CSRF token) would stop the
    browser from reusing the images it already has. An image does not depend on any of
    them: what depends on the user (their vetoes) is already in its URL. They stay
    private, so only the user's browser keeps them. First in MIDDLEWARE, so it is the
    last to touch the response.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if getattr(response, "is_image", False) and response.has_header("Vary"):
            del response["Vary"]
        return response
