import os
import shutil
import tempfile

# Ensure importing app.storage.store during pytest never pollutes ./data
_TEST_ROOT_DATA_DIR = tempfile.mkdtemp(prefix="synthethic_pytest_")
os.environ["DATA_DIR"] = _TEST_ROOT_DATA_DIR


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TEST_ROOT_DATA_DIR, ignore_errors=True)
