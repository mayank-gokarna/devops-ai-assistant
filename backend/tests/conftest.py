import os
import sys
import tempfile
from pathlib import Path

# Isolated data dir + known admin password, set before the app is imported.
_tmp = tempfile.mkdtemp(prefix="devops-agent-test-")
os.environ["DEVOPS_DATA_DIR"] = _tmp
os.environ["DEVOPS_BOOTSTRAP_ADMIN_PASSWORD"] = "test-admin-password"
os.environ["DEVOPS_LOG_JSON"] = "false"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
