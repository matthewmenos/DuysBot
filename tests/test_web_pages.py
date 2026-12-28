from datetime import datetime

import pytest

from web_app import app


@pytest.mark.parametrize(
    ("path", "heading"),
    [
        ("/", b"Crypto trading."),
        ("/features", b"Useful controls"),
        ("/arbitrage", b"Compare first."),
        ("/exchanges", b"Bring your own exchange."),
        ("/pricing", b"Pick a pace"),
        ("/privacy-policy", b"Privacy policy"),
        ("/terms-of-operation", b"Terms of operation"),
    ],
)
def test_public_pages_render_separate_documents(path, heading):
    response = app.test_client().get(path)

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    assert heading in response.data
    assert b'href="/privacy-policy"' in response.data
    assert b'href="/terms-of-operation"' in response.data
    assert "↗".encode() not in response.data


def test_public_site_assets_are_served():
    client = app.test_client()

    assert client.get("/static/site.css").status_code == 200
    assert client.get("/static/site.js").status_code == 200
    font = client.get("/static/fonts/chinese-rocks-rg.otf")
    assert font.status_code == 200
    assert font.mimetype == "font/otf"


def test_footer_copyright_year_is_current():
    current_year = datetime.now().year
    response = app.test_client().get("/")

    assert f"© {current_year} DUYS Trading Bot".encode() in response.data


def test_unknown_public_page_returns_not_found():
    assert app.test_client().get("/not-a-page").status_code == 404
