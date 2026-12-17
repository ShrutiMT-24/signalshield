"""Runs before any test: keep tests in paper mode with a temporary data folder,
even when .env holds real Delta keys (so tests never touch your real account or data/)."""
import os
import tempfile

os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="signalshield-test-")
os.environ["COLLECT_BOOKS"] = "false"
os.environ["DELTA_API_KEY"] = ""
os.environ["DELTA_API_SECRET"] = ""