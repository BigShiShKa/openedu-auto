"""OpenEdu Auto for Windows. Run from source or as a windowed bundle."""

import os
import sys
import time
from pathlib import Path


def main():
    root = Path(__file__).resolve().parent
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve().parent
        root = (
            exe.parent.parent
            if (exe.parent.parent / "src/desktop/service.py").exists()
            else Path(os.environ["LOCALAPPDATA"]) / "OpenEduAuto"
        )
    root.mkdir(exist_ok=True, parents=True)
    os.chdir(root)
    import ctypes

    mutex = ctypes.windll.kernel32.CreateMutexW(
        None, False, "Local\\OpenEduAutoDesktop"
    )
    if (
        "--smoke" not in sys.argv
        and mutex
        and ctypes.windll.kernel32.GetLastError() == 183
    ):
        ctypes.windll.user32.MessageBoxW(
            None, "Приложение уже открыто.", "OpenEdu Auto", 0
        )
        return
    import webview

    from src import config
    from src.desktop.service import Bridge, Service

    config.config["llm-backend"] = "codex"
    service = Service()
    bridge = Bridge(service)
    smoke = "--smoke" in sys.argv
    html = (Path(__file__).resolve().parent / "src/desktop/index.html").read_text(
        encoding="utf-8"
    )
    window = webview.create_window(
        "OpenEdu Auto",
        html=html,
        js_api=bridge,
        width=1160,
        height=800,
        min_size=(820, 610),
        background_color="#1a1b1e",
        hidden=smoke,
    )

    def closing():
        if service.lock.locked() and service.progress.get("index"):
            bridge.control("stop")
            return False
        return True

    window.events.closing += closing

    def verify():
        try:
            window.events.loaded.wait(15)
            for _ in range(90):
                if window.evaluate_js("document.body.dataset.ready==='yes'"):
                    break
                time.sleep(0.5)
            window.evaluate_js("""if(document.querySelector('.course')){
                document.querySelector('.course').click();
                const box=document.querySelector('#list input');
                if(box){box.click(); document.querySelector('#next').click();}
                document.body.dataset.checked=String(document.querySelectorAll('#list input').length)+'/'+document.querySelectorAll('input[name=mode]').length;
                m.close();go(0)
            }""")
            state = window.evaluate_js(
                "JSON.stringify([document.body.dataset.ready,document.body.dataset.checked,document.querySelectorAll('.course').length,!!document.querySelector('#pass'),document.querySelectorAll('aside button').length])"
            )
            (service.root / "smoke.txt").write_text(str(state), encoding="utf8")
        finally:
            window.destroy()

    webview.start(verify if smoke else None, gui="edgechromium", private_mode=True)


if __name__ == "__main__":
    main()
