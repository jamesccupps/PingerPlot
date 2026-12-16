"""scripts/demo.py's made-up names resolve to its made-up paths.

The demo answered name lookups by replacing socket.gethostbyname; targets
are now resolved with getaddrinfo (both IP versions), so its names went to
the real resolver and the pictures showed "Cannot resolve". Run in a
child process: importing the demo points APPDATA at a temporary folder.
The real resolver is replaced with one that refuses, so nothing is looked
up on the network whatever happens.
"""
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

CODE = """
import socket, sys
def refuse(*a, **k):
    raise socket.gaierror(socket.EAI_NONAME, "the test refused a real lookup")
socket.getaddrinfo = refuse
sys.path.insert(0, "scripts")
import demo
demo.install()
from pingerplot import monitor
print(monitor._addresses_of("voip.example.com"))
print(monitor._addresses_of("203.0.113.53"))
"""


def test_the_demo_s_names_resolve_to_its_paths():
    out = subprocess.run([sys.executable, "-c", CODE], cwd=REPO, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["['203.0.113.80']", "['203.0.113.53']"]
