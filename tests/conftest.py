import os
import tempfile


_test_database = tempfile.TemporaryDirectory(prefix="asistente-sueno-tests-")
os.environ["DATABASE_URL"] = f"sqlite:///{_test_database.name}/test.db"
os.environ["JWT_SECRET_KEY"] = "tests-only-signing-secret"
os.environ["RAG_BACKEND"] = "tfidf"
os.environ["RAG_CONFIDENCE_THRESHOLD"] = "0.10"


def pytest_sessionfinish(session, exitstatus):
    _test_database.cleanup()
