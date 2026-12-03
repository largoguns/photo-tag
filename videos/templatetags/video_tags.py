from django import template

register = template.Library()


@register.filter
def video_duration(seconds):
    """142.3 → «2:22»."""
    if seconds is None:
        return ""
    total = round(float(seconds))
    return f"{total // 60}:{total % 60:02d}"


@register.filter
def get_item(mapping, key):
    """{{ mapping|get_item:key }}: a value of a dict (None when missing)."""
    return (mapping or {}).get(key)
