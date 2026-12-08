"""«HX-Trigger: celebration» on the response that earned one (docs/spec/celebrations.md)."""

import json

from gamification.services import celebrations


class CelebrationTriggerMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        celebrations.start_request()
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if (
            request.headers.get("HX-Request") == "true"
            and user is not None
            and user.is_authenticated
            and celebrations.created_for(user.pk)
        ):
            current = response.headers.get("HX-Trigger", "")
            if not current:
                response["HX-Trigger"] = "celebration"
            elif current.lstrip().startswith("{"):
                events = json.loads(current)
                events["celebration"] = True
                response["HX-Trigger"] = json.dumps(events)
            elif "celebration" not in current:
                response["HX-Trigger"] = f"{current}, celebration"
        return response
