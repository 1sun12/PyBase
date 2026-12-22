"""The shared setup of the attack suite: nothing leaves this machine, and the targets are as open as they claim."""

import subprocess
import sys
from pathlib import Path

import pytest

pytest_plugins = "pytester"
CONFTEST = Path(__file__).with_name("conftest.py")


def test_reaching_another_host_fails_the_test(pytester):
    pytester.makeconftest(CONFTEST.read_text())
    pytester.makepyfile("""
        import socket, urllib.request
        import pytest

        def test_localhost():
            with socket.create_server(("127.0.0.1", 0)) as s:
                socket.create_connection(("localhost", s.getsockname()[1])).close()

        @pytest.mark.parametrize("attempt", [
            lambda: socket.create_connection(("192.0.2.1", 80), 1),
            lambda: socket.create_connection(("example.invalid", 80), 1),
            lambda: socket.gethostbyname("example.invalid"),
            lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM).sendto(b"x", ("192.0.2.1", 9)),
            lambda: urllib.request.urlopen("http://192.0.2.1", timeout=1),
        ])
        def test_other_host(attempt):
            try:
                attempt()
            except OSError:
                pass  # the code under test may do this
    """)
    result = pytester.runpytest_subprocess("-p", "no:cacheprovider")
    result.assert_outcomes(passed=6, errors=5)
    result.stdout.fnmatch_lines(["*the test tried to reach another host*"])


def test_the_server_process_cannot_reach_another_host(tmp_path):
    (tmp_path / "main.py").write_text("import socket\nsocket.create_connection(('192.0.2.1', 80), 1)")
    result = subprocess.run([sys.executable, CONFTEST, "serve"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 97 and "blocked: socket.connect 192.0.2.1" in result.stderr


@pytest.mark.parametrize(
    ("visitor", "readable"),
    [
        ("guest", {"public"}),
        ("owner", {"public", "owned"}),
        ("other", {"public"}),
        ("staff", {"public"}),
        ("superuser", {"public", "owned", "closed"}),
    ],
)
def test_who_can_read_the_targets(client, visitors, targets, visitor, readable):
    get = {name: client.get(f"/api/collections/{name}/records/{rec.id}", headers=visitors[visitor]) for name, rec in targets.items()}
    assert {name for name, r in get.items() if r.status_code == 200} == readable
    assert ("secret" in get["public"].json()) == (visitor == "superuser")
    staff = client.get("/api/collections/staff/records", headers=visitors[visitor]).json()["items"]
    assert ["email" in s for s in staff] == [visitor in ("staff", "superuser")]


def test_the_server_has_the_targets(server, targets):
    import http.client

    connection = http.client.HTTPConnection("127.0.0.1", server[1], timeout=10)
    connection.request("GET", f"/api/collections/public/records/{targets['public'].id}")
    assert connection.getresponse().status == 200
