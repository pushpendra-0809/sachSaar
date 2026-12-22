import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def isolated_home(tmp_path_factory):
    home = tmp_path_factory.mktemp("sachsaar_home")
    cache = tmp_path_factory.mktemp("sachsaar_cache")
    os.environ["SACHSAAR_HOME"] = str(home)
    os.environ["SACHSAAR_CACHE_DIR"] = str(cache)
    os.environ.pop("SACHSAAR_DATABASE_URL", None)
    os.environ["SACHSAAR_ASR_LIVE"] = "false"
    for k in ("SACHSAAR_LLM_BASE_URL", "SACHSAAR_LLM_MODEL"):
        os.environ[k] = ""
    from ui.config import reset_settings_cache
    from ui.db.session import reset_engines

    reset_settings_cache()
    reset_engines()
    yield home
    reset_engines()


@pytest.fixture(scope="session")
def demo(isolated_home):
    from ui.services import demo_service

    return {folder.name: demo_service.load_case(folder, "pytest")[0] for folder in demo_service.bundled_cases()}


@pytest.fixture
def new_case(isolated_home):
    from ui.services import case_service

    def make(title="Test case", **kw):
        return case_service.create_case(title, "pytest case", "pytest", synthetic=True, **kw).case_id
    return make


def make_event(text, sender="Ankit Sharma", **kw):
    from ui.contracts.schemas import Event, SourceRef

    base = dict(event_id="EVD_T-L1", case_id="CASE_T", source=SourceRef(evidence_id="EVD_T", file="x.txt", line=1),
                source_kind="chat", type="message", sender=sender, text=text, time_utc="2026-03-12T05:12:00+00:00",
                time_ist="2026-03-12T10:42:00+05:30")
    base.update(kw)
    return Event(**base)
