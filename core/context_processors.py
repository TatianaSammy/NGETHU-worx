# core/context_processors.py

from core.registry import registry


def sidebar_context(request):

    app_label = getattr(request.resolver_match, "app_name", None)

    return {
        "app_groups": registry.sidebar(app_label, request=request),
    }


def permission_popups(request):
    """Consume once per rendered HTML request any queued 54-second permission popups."""
    cached = getattr(request, "_qad_permission_popups_cache", None)
    if cached is not None:
        return {"qad_permission_popups": cached}

    session = getattr(request, "session", None)
    items = []
    if session is not None and "_qad_permission_popups" in session:
        raw_items = session.pop("_qad_permission_popups", [])
        if isinstance(raw_items, list):
            items = [item for item in raw_items if isinstance(item, dict) and item.get("message")]
    request._qad_permission_popups_cache = items
    return {"qad_permission_popups": items}
