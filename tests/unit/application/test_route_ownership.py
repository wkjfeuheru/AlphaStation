import re


def test_each_http_route_has_one_owner():
    from finance_multiagent.composition.web import app
    owners = {}
    def routes(router):
        for route in router.routes:
            if hasattr(route, 'original_router'):
                yield from routes(route.original_router)
            else:
                yield route
    for route in routes(app):
        for method in getattr(route, 'methods', ()):
            key = method, re.sub(r'\{[^}]+\}', '{}', route.path)
            assert key not in owners, f'{key} registered by both {owners.get(key)} and {route.endpoint}'
            owners[key] = route.endpoint
    for key in [('GET', '/api/v1/artifacts'), ('GET', '/api/v1/skills'),
                ('GET', '/api/v1/artifacts/{}/content'), ('GET', '/api/v1/plans/{}/artifacts'),
                ('GET', '/api/v1/workspaces/{}/plans'), ('GET', '/api/v1/skills/{}/versions/{}/files/{}')]:
        assert key in owners
