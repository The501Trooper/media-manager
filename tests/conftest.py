import os
import sys
import tempfile

# Point the app at an empty throwaway project folder before anything imports media_manager.paths,
# so no test can read or write the real settings, state, archives or cookies.
os.environ["MEDIA_MANAGER_HOME"] = tempfile.mkdtemp(prefix="media-manager-tests-")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
