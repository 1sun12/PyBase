"""The nginx and Caddy examples of docs/Running.md, with real proxies and HTTPS. Skipped where a proxy isn't installed."""

import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import time
from pathlib import Path

import pytest

RUNNING = (Path(__file__).parent.parent / "docs" / "Running.md").read_text()
VISITOR = "127.0.0.2"  # another address than the proxy's, which connects from 127.0.0.1
BIG = 50 << 20


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def example(text):
    """The code block of the docs that holds this text."""
    for block in re.findall(r"```\w*\n(.*?)```", RUNNING, re.S):
        if text in block:
            return block
    pytest.fail(f"the docs no longer have an example with {text}")


def nginx_config(folder, port, backend, cert, key):
    location = example("proxy_pass").replace("127.0.0.1:8090", f"127.0.0.1:{backend}")
    temp = "\n".join(f"{name}_temp_path {folder}/{name};" for name in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"))
    (folder / "nginx.conf").write_text(f"""
pid {folder}/nginx.pid;
events {{}}
http {{
    access_log off;
    {temp}
    server {{
        listen 127.0.0.1:{port} ssl;
        ssl_certificate {cert};
        ssl_certificate_key {key};
        {location}
    }}
}}
""")
    return ["nginx", "-p", str(folder), "-c", str(folder / "nginx.conf"), "-e", str(folder / "error.log"), "-g", "daemon off;"]


def caddy_config(folder, port, backend, cert, key):
    site = example("reverse_proxy").replace("127.0.0.1:8090", f"127.0.0.1:{backend}")
    inner = re.search(r"\{(.*)\}", site, re.S).group(1)
    (folder / "Caddyfile").write_text(f"""
{{
    admin off
    auto_https disable_redirects
}}
https://localhost:{port} {{
    bind 127.0.0.1
    tls {cert} {key}
    {inner}
}}
""")
    return ["caddy", "run", "--config", str(folder / "Caddyfile"), "--adapter", "caddyfile"]


def certificate(folder):
    cert, key = folder / "cert.pem", folder / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
         "-keyout", str(key), "-out", str(cert)],
        check=True, capture_output=True,
    )  # fmt: skip
    return cert, key


class Proxied:
    """A server behind a proxy. Requests come from `VISITOR`, over HTTPS, and check the certificate."""

    def __init__(self, port, cert, server, headers):
        self.port, self.server, self.su = port, server, headers
        self.tls = ssl.create_default_context(cafile=str(cert))

    def connection(self, timeout=15):
        return http.client.HTTPSConnection("localhost", self.port, timeout=timeout, source_address=(VISITOR, 0), context=self.tls)

    def request(self, method, path, body=None, headers=None, timeout=60):
        connection = self.connection(timeout)
        try:
            connection.request(method, path, body, {"Connection": "close", **self.su, **(headers or {})})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def json(self, method, path, data):
        return self.request(method, path, json.dumps(data), {"Content-Type": "application/json"})


@pytest.fixture(params=["nginx", "caddy"])
def proxied(request, app, visitors, tmp_path):
    """The settings of the docs, the proxy with the example, and the server behind it."""
    kind = request.param
    for tool in (kind, "openssl"):
        if not shutil.which(tool):
            pytest.fail(f"needs {tool}") if os.environ.get("PYBASE_REQUIRE_PROXIES") else pytest.skip(f"needs {tool}")
    settings = json.loads(example('"trustedProxy"'))
    port = free_port()
    settings["meta"]["appURL"] = f"https://localhost:{port}"
    app.save_settings(settings)
    _, backend = server = request.getfixturevalue("server")
    folder = tmp_path / kind
    folder.mkdir()
    cert, key = certificate(folder)
    args = (nginx_config if kind == "nginx" else caddy_config)(folder, port, backend, cert, key)
    process = subprocess.Popen(args, cwd=folder, env={"PATH": os.environ["PATH"], "HOME": str(folder), "XDG_DATA_HOME": str(folder), "XDG_CONFIG_HOME": str(folder)},
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # fmt: skip
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            break
        except OSError:
            if process.poll() is not None:
                pytest.fail(f"{kind} didn't start: {process.stderr.read().decode()}")
            time.sleep(0.1)
    else:
        pytest.fail(f"{kind} didn't start")
    yield Proxied(port, cert, server, visitors["superuser"])
    process.kill()
    process.wait()


def logged(app, path):
    """The entry of a request, once it's written."""
    for _ in range(100):
        app.logs.flush()
        row = app.logs.db.reader().execute("SELECT data FROM _logs WHERE json_extract(data, '$.url') = ? ORDER BY rowid DESC", (path,)).fetchone()
        if row:
            return json.loads(row[0])
        time.sleep(0.1)
    pytest.fail(f"no log entry for {path}")


def test_the_docs_have_what_these_tests_use():
    assert "proxy_buffering off" in example("proxy_pass")
    assert "X-Forwarded-For" in example("proxy_pass")
    assert json.loads(example('"trustedProxy"'))["trustedProxy"]["headers"] == ["X-Forwarded-For"]


def test_https_reaches_the_api_and_the_dashboard(proxied):
    status, _, body = proxied.request("GET", "/api/health")
    assert status == 200 and json.loads(body)["code"] == 200
    status, headers, body = proxied.request("GET", "/_/")
    assert status == 200 and b"PyBase" in body
    assert "content-security-policy" in {k.lower() for k in headers}


def test_a_plain_request_does_not_work_on_the_https_port(proxied):
    with socket.create_connection(("127.0.0.1", proxied.port), 5) as s:
        s.sendall(b"GET /api/health HTTP/1.0\r\n\r\n")
        s.settimeout(5)
        try:
            answer = s.recv(4096)
        except (ConnectionResetError, TimeoutError):
            answer = b""
    assert b"API is healthy" not in answer


def test_the_server_sees_the_visitor_and_not_the_proxy(app, proxied):
    path = f"/api/health?n={secrets.token_hex(4)}"
    assert proxied.request("GET", path)[0] == 200
    entry = logged(app, path)
    assert entry["userIP"] == VISITOR and entry["remoteIP"] == "127.0.0.1"


def test_a_visitor_cannot_fake_the_address(app, proxied):
    path = f"/api/health?n={secrets.token_hex(4)}"
    assert proxied.request("GET", path, headers={"X-Forwarded-For": "203.0.113.9"})[0] == 200
    assert logged(app, path)["userIP"] == VISITOR


def read_event(response, name):
    """The data of the next event with this name. Raises ``TimeoutError`` if it doesn't arrive in time."""
    current = ""
    while True:
        line = response.fp.readline().decode().strip()
        if line.startswith("event:"):
            current = line[len("event:") :]
        elif line.startswith("data:") and current == name:
            return json.loads(line[len("data:") :])


def test_realtime_events_arrive_at_once(proxied):
    stream = proxied.connection(timeout=5)  # a proxy that buffers would hold the events back for longer
    try:
        stream.request("GET", "/api/realtime", headers={"Accept": "text/event-stream"})
        response = stream.getresponse()
        assert response.status == 200
        client_id = read_event(response, "PB_CONNECT")["clientId"]
        assert proxied.json("POST", "/api/realtime", {"clientId": client_id, "subscriptions": ["public/*"]})[0] == 204
        started = time.monotonic()
        status, _, body = proxied.json("POST", "/api/collections/public/records", {"title": "live"})
        assert status == 200, body
        event = read_event(response, "public/*")
        assert event["action"] == "create" and event["record"]["title"] == "live"
        assert time.monotonic() - started < 3
    finally:
        stream.close()


def test_a_large_upload_passes(app, proxied):
    status, _, body = proxied.json("POST", "/api/collections", {"name": "docs", "createRule": "", "fields": [{"name": "file", "type": "file", "maxSize": 100 << 20}]})
    assert status == 200, body

    def upload(size):
        boundary = secrets.token_hex(8)
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.bin"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()
        return proxied.request("POST", "/api/collections/docs/records", head + b"x" * size + f"\r\n--{boundary}--\r\n".encode(), {"Content-Type": f"multipart/form-data; boundary={boundary}"}, 120)

    status, _, body = upload(BIG)
    assert status == 200, body[:300]
    assert json.loads(body)["file"].endswith(".bin")
    assert len(app.records("docs").all()) == 1


def test_stopping_with_an_open_stream_is_quick_and_ends_the_stream(proxied):
    process, _ = proxied.server
    stream = proxied.connection(timeout=20)
    stream.request("GET", "/api/realtime", headers={"Accept": "text/event-stream"})
    response = stream.getresponse()
    read_event(response, "PB_CONNECT")
    started = time.monotonic()
    process.send_signal(signal.SIGTERM)
    process.wait(15)
    assert time.monotonic() - started < 12
    while response.fp.readline() not in (b"", b"0\r\n"):  # the end of a chunked answer; it doesn't hang until the timeout
        pass
    stream.close()
    assert process.returncode in (0, -signal.SIGTERM)
    assert proxied.request("GET", "/api/health")[0] in (502, 503)  # the proxy says that the server is gone
