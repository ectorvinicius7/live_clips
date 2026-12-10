from io import BytesIO

import pytest


POST_ROUTES = (
    "/login",
    "/logout",
    "/cultos/novo",
    "/cultos/1/upload",
    "/cultos/1/processar",
    "/cultos/1/excluir",
    "/cortes/1/aprovar",
    "/cortes/1/rejeitar",
)
POST_ROUTE_PATTERNS = {
    "/login",
    "/logout",
    "/cultos/novo",
    "/cultos/<int:culto_id>/upload",
    "/cultos/<int:culto_id>/processar",
    "/cultos/<int:culto_id>/excluir",
    "/cortes/<int:corte_id>/aprovar",
    "/cortes/<int:corte_id>/rejeitar",
}


def _post_data(path):
    if path == "/login":
        return {"username": "admin", "password": "password"}
    if path == "/cultos/novo":
        return {"titulo": "Culto", "youtube_url": "", "data_culto": ""}
    if path.endswith("/upload"):
        return {"video": (BytesIO(b"not-a-real-video"), "video.mp4")}
    if path.endswith("/aprovar"):
        return {"titulo": "Corte", "inicio": "0", "fim": "20"}
    return {}


@pytest.mark.parametrize("path", POST_ROUTES)
@pytest.mark.parametrize("token", [None, "invalid-csrf-token"])
def test_every_post_route_rejects_missing_or_invalid_csrf(app, path, token):
    client = app.test_client()
    data = _post_data(path)
    if token is not None:
        data["csrf_token"] = token

    response = client.post(path, data=data)

    assert response.status_code == 400


def test_post_route_inventory_is_covered_by_csrf_cases(app):
    actual_post_routes = {
        rule.rule for rule in app.url_map.iter_rules() if "POST" in rule.methods
    }

    assert actual_post_routes == POST_ROUTE_PATTERNS


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/cultos/novo",
        "/cultos/1",
        "/processamentos/1",
        "/processamentos/1/cortes",
        "/videos",
        "/arquivos/1",
        "/videos/1",
    ],
)
def test_all_admin_views_and_file_routes_require_authentication(app, path):
    response = app.test_client().get(path)

    assert response.status_code == 302
    assert response.headers["Location"].startswith("/login")
