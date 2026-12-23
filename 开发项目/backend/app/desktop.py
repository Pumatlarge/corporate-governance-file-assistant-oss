from __future__ import annotations

import socket
import threading
import time
import webbrowser
from contextlib import suppress

import uvicorn

from .main import app

APP_WINDOW_TITLE = "公司治理文件助手"
SINGLE_INSTANCE_MUTEX = "Local\\CorporateGovernanceFileAssistant.Desktop.Singleton"


def _acquire_single_instance():
    """Keep one desktop shell while allowing the EXE's Word worker mode."""
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, SINGLE_INSTANCE_MUTEX)
        if not handle:
            return None, True
        already_running = kernel32.GetLastError() == 183
        if already_running:
            user32 = ctypes.windll.user32
            window = user32.FindWindowW(None, APP_WINDOW_TITLE)
            if window:
                user32.ShowWindow(window, 9)
                user32.SetForegroundWindow(window)
            kernel32.CloseHandle(handle)
            return None, True
        return handle, False
    except Exception:
        return None, False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def main() -> None:
    mutex_handle, already_running = _acquire_single_instance()
    if already_running:
        return
    port = _free_port()
    # PyInstaller's windowed mode sets stdout/stderr to None. Uvicorn's default
    # formatter calls stream.isatty(), so desktop builds must not install its
    # console-oriented logging configuration.
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(80):
        if server.started:
            break
        time.sleep(0.1)
    if not server.started:
        raise RuntimeError("本地服务启动失败，请重新打开应用。")
    try:
        try:
            import webview

            window = webview.create_window(
                APP_WINDOW_TITLE,
                url,
                width=1440,
                height=940,
                min_size=(720, 600),
            )

            def stop_server() -> None:
                server.should_exit = True

            window.events.closed += stop_server
            webview.start(gui="edgechromium", debug=False)
        except Exception:
            webbrowser.open(url)
            try:
                thread.join()
            except KeyboardInterrupt:
                server.should_exit = True
    finally:
        server.should_exit = True
        if mutex_handle:
            with suppress(Exception):
                import ctypes

                ctypes.windll.kernel32.CloseHandle(mutex_handle)


if __name__ == "__main__":
    main()
