"""Every API route of a FastAPI application, whatever the framework's internal layout.

Until FastAPI 0.1xx `app.routes` was the flat list of every route. Since the release this project runs now, a
router added with `include_router` is ONE entry of `app.routes` (resolved lazily), so a test that walks
`app.routes` sees almost nothing — and a check such as "no route is unprotected" then passes on an empty list.
The route-coverage tests therefore enumerate through this helper, which uses the framework's own iterator (the
one its OpenAPI generation uses) and falls back to the flat list on a release that has none.
"""
from fastapi import routing
from fastapi.routing import APIRoute


def api_routes(app):
    """[(methods, path, dependant)] of every APIRoute, with router prefixes and router-level dependencies applied."""
    found = []
    iterate = getattr(routing, "iter_route_contexts", None)
    if iterate is None:
        for r in app.routes:
            if isinstance(r, APIRoute):
                found.append((set(r.methods), r.path, r.dependant))
        return found
    for context in iterate(app.routes):
        if isinstance(context.original_route, APIRoute):
            found.append((set(context.methods), context.path, context.dependant))
    return found


def all_paths(app) -> set:
    """The path of every route of any kind (API routes, plain routes, mounts)."""
    iterate = getattr(routing, "iter_route_contexts", None)
    routes = app.routes if iterate is None else iterate(app.routes)
    return {getattr(r, "path", None) or "" for r in routes}
