"""First-frame JPEG encoding must survive a concurrent import at web fork."""

import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]

# Use a fresh interpreter so earlier tests cannot warm Pillow's lazy imports.
# Only replace the upstream web constructor: its forked child encodes a real
# JPEG instead of opening a socket. No camera or robot service is contacted.
IMPORT_RACE = r'''
import importlib
import importlib.abc
import importlib.machinery
from io import BytesIO
import multiprocessing as mp
import sys
import threading
from unittest.mock import patch

from PIL import Image
from g1d_pico.input import FreshTeleVuer, TeleVuer

assert "fractions" not in sys.modules, "fixture requires a cold fractions import"
entered = threading.Event()
release = threading.Event()
errors = []

class DelayedLoader(importlib.abc.Loader):
    def __init__(self, original):
        self.original = original

    def create_module(self, spec):
        return self.original.create_module(spec)

    def exec_module(self, module):
        entered.set()
        if not release.wait(5):
            raise RuntimeError("fixture import was never released")
        self.original.exec_module(module)

class DelayedFinder(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname != "fractions":
            return None
        spec = importlib.machinery.PathFinder.find_spec(fullname, path)
        spec.loader = DelayedLoader(spec.loader)
        return spec

def concurrent_import():
    try:
        importlib.import_module("fractions")
    except BaseException as exc:
        errors.append(exc)

def encode_frame(output):
    with BytesIO() as buffer, Image.new("RGB", (16, 8), (20, 40, 60)) as image:
        image.save(buffer, format="JPEG")
        buffer.seek(0)
        with Image.open(buffer) as decoded:
            decoded.load()
            output.send((decoded.format, decoded.size))
    output.close()

def fork_web(self, **kwargs):
    context = mp.get_context("fork")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=encode_frame, args=(sender,), daemon=True)
    child.start()
    sender.close()
    try:
        assert receiver.poll(3), "web child blocked encoding its first JPEG"
        assert receiver.recv() == ("JPEG", (16, 8))
        child.join(timeout=2)
        assert child.exitcode == 0, child.exitcode
    finally:
        if child.is_alive():
            child.terminate()
            child.join(timeout=2)
        receiver.close()
        child.close()

finder = DelayedFinder()
sys.meta_path.insert(0, finder)
importer = threading.Thread(target=concurrent_import, daemon=True)
importer.start()
assert entered.wait(3), "fixture did not acquire the fractions import lock"
# In the old ordering the fork happens while this import is incomplete.
# Releasing it in the parent cannot release the child's inherited lock.
timer = threading.Timer(0.5, release.set)
timer.start()
try:
    with patch.object(TeleVuer, "__init__", fork_web):
        FreshTeleVuer(binocular=True, img_shape=(8, 32), display_mode="immersive", zmq=True)
finally:
    release.set()
    timer.join(timeout=2)
    importer.join(timeout=2)
    sys.meta_path.remove(finder)
assert not errors, errors
print("first JPEG encoded after concurrent import and fork")
'''


@unittest.skipUnless(hasattr(os, "fork"), "Linux/Unix fork regression")
class InputStartupTests(unittest.TestCase):
    def test_first_image_does_not_inherit_an_unfinished_import(self):
        result = subprocess.run(
            [sys.executable, "-u", "-c", IMPORT_RACE],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("first JPEG encoded", result.stdout)


if __name__ == "__main__":
    unittest.main()
