from app import app


def test_arbitrage_page_loads():
    client = app.test_client()
    response = client.get("/arbitrage")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Trade Hub Arbitrage Scanner" in html
    assert "Dodixie" in html


def test_report_page_loads():
    client = app.test_client()
    response = client.get("/")

    assert response.status_code == 200


def test_scan_status_route_reports_state():
    client = app.test_client()
    response = client.get("/arbitrage/status")

    assert response.status_code == 200
    payload = response.get_json()
    assert "status" in payload
    assert "step" in payload
    assert "eta_seconds" in payload
    assert payload["status"] in {"idle", "running", "done"}
