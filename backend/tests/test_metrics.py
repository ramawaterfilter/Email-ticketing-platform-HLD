def test_metrics_endpoint_exposes_prometheus(client):
    client.get("/api/v1/healthz")  # one request so the http metrics have a sample
    r = client.get("/metrics")
    assert r.status_code == 200
    assert "# HELP" in r.text and "http_request" in r.text
