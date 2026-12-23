from __future__ import annotations

import subprocess
import sys
import os
import tempfile
import time
from pathlib import Path
from typing import Any


def word_processes_running() -> bool:
    """Return whether any Microsoft Word process already exists.

    Starting a second isolated Word automation instance while another Word is
    holding Normal.dotm can display an unavoidable desktop warning. Generation
    therefore skips the optional Word/PDF pass when Word is already in use.
    """
    if os.name != "nt":
        return False
    result = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq WINWORD.EXE", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )
    return "winword.exe" in result.stdout.lower()


def run_word_qa(docx_path: Path, qa_dir: Path, timeout_seconds: int = 90) -> dict[str, Any]:
    docx_path = docx_path.resolve()
    qa_dir = qa_dir.resolve()
    qa_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = qa_dir / f"{docx_path.stem}.pdf"
    pid_path = Path(tempfile.gettempdir()) / f"board-doc-word-{os.getpid()}-{docx_path.stem}.pid"
    if getattr(sys, "frozen", False):
        command = [
            sys.executable,
            "--word-qa-worker",
            str(docx_path),
            str(pdf_path),
            str(pid_path),
        ]
    else:
        command = [
            sys.executable,
            "-m",
            "app.word_qa_worker",
            str(docx_path),
            str(pdf_path),
            str(pid_path),
        ]
    try:
        proc = subprocess.run(
            command,
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
            timeout=timeout_seconds,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        _terminate_worker_word(pid_path)
        pid_path.unlink(missing_ok=True)
        return {
            "ok": False,
            "error": "Microsoft Word 排版校验超时，请关闭 Word 对话框后重试。",
        }
    if proc.returncode != 0 or not pdf_path.exists():
        _terminate_worker_word(pid_path)
        pid_path.unlink(missing_ok=True)
        return {
            "ok": False,
            "error": (proc.stderr or proc.stdout or "Word 排版校验失败").strip(),
        }
    # Quit() may return before WINWORD.EXE has released Normal.dotm. Do not
    # launch the next document until this exact automation process is gone.
    if not _wait_for_worker_word_exit(pid_path, timeout_seconds=15):
        _terminate_worker_word(pid_path)
    pid_path.unlink(missing_ok=True)
    try:
        import fitz

        pdf = fitz.open(pdf_path)
        blank_pages = []
        page_text_lengths = []
        for index, page in enumerate(pdf):
            length = len(page.get_text("text").strip())
            page_text_lengths.append(length)
            if length < 5:
                blank_pages.append(index + 1)
        page_count = pdf.page_count
        pdf.close()
    except Exception as exc:
        return {"ok": False, "error": f"PDF 页面检查失败：{exc}"}
    return {
        "ok": not blank_pages,
        "pdf_path": str(pdf_path),
        "page_count": page_count,
        "blank_pages": blank_pages,
        "page_text_lengths": page_text_lengths,
        "error": f"检测到疑似空白页：{blank_pages}" if blank_pages else "",
    }


def _terminate_worker_word(pid_path: Path) -> None:
    """Terminate only the hidden Word instance created by this QA worker."""
    try:
        process_id = int(pid_path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return
    if process_id <= 0:
        return
    subprocess.run(
        ["taskkill", "/PID", str(process_id), "/T", "/F"],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


def _wait_for_worker_word_exit(pid_path: Path, timeout_seconds: int) -> bool:
    try:
        process_id = int(pid_path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return True
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {process_id}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if str(process_id) not in result.stdout:
            return True
        time.sleep(0.2)
    return False
