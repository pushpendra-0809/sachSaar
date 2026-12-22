"""SachSaar: run with `streamlit run app.py`. Screens are in ui/, the engine in modules/."""
from ui.demo import is_demo, lock_down_settings

if is_demo():
    lock_down_settings()  # before any setting is read

from ui.main import main  # noqa: E402

main()
