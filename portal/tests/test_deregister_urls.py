"""Student ids and names stay out of request URLs, which access logs and
proxies record: the Deregister page sends them in the request body."""

from __future__ import annotations

from fastapi.routing import APIRoute

from app.routes import deregister


def test_no_deregister_route_reads_a_student_id_from_its_url() -> None:
    routes = [r for r in deregister.router.routes if isinstance(r, APIRoute)]

    assert {r.path for r in routes} == {
        "/api/deregister/lookup",
        "/api/deregister/preview",
        "/api/deregister",
    }
    for route in routes:
        assert route.methods == {"POST"}, route.path
        assert not route.dependant.query_params, route.path
        assert not route.dependant.path_params, route.path
