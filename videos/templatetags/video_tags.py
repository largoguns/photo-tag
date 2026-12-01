from django import template

register = template.Library()


@register.filter
def video_duration(seconds):
    """142.3 → «2:22»."""
    if seconds is None:
        return ""
    total = round(float(seconds))
    return f"{total // 60}:{total % 60:02d}"
