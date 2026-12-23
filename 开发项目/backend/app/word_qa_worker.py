from __future__ import annotations

import sys
import ctypes
import gc
from contextlib import suppress
from pathlib import Path


def main(args: list[str] | None = None) -> int:
    args = sys.argv[1:] if args is None else args
    if len(args) not in {2, 3}:
        print("usage: word_qa_worker DOCX PDF [PID_FILE]", file=sys.stderr)
        return 2
    docx_path = str(Path(args[0]).resolve())
    pdf_path = str(Path(args[1]).resolve())
    pid_path = Path(args[2]).resolve() if len(args) == 3 else None
    error: Exception | None = None
    word = None
    document = None
    pythoncom = None
    try:
        import pythoncom as _pythoncom
        import win32com.client

        pythoncom = _pythoncom
        pythoncom.CoInitialize()
        word = win32com.client.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        word.Options.SaveNormalPrompt = False
        with suppress(Exception):
            word.Options.SavePropertiesPrompt = False
        with suppress(Exception):
            word.NormalTemplate.Saved = True
        try:
            document = word.Documents.Open(docx_path, False, False, False)
            if pid_path is not None:
                with suppress(Exception):
                    process_id = ctypes.c_ulong()
                    ctypes.windll.user32.GetWindowThreadProcessId(
                        int(word.ActiveWindow.Hwnd), ctypes.byref(process_id)
                    )
                    pid_path.write_text(str(process_id.value), encoding="ascii")
            try:
                document.Fields.Update()
            except Exception:
                pass
            document.Save()
            document.ExportAsFixedFormat(pdf_path, 17)
        except Exception as exc:
            error = exc
        finally:
            if document is not None:
                with suppress(Exception):
                    document.Close(0)
            if word is not None:
                with suppress(Exception):
                    word.Options.SaveNormalPrompt = False
                    word.NormalTemplate.Saved = True
                with suppress(Exception):
                    word.Quit(0)
            # Release all COM proxies before returning. Word can otherwise stay
            # alive briefly and collide with the next document over Normal.dotm.
            document = None
            word = None
            gc.collect()
            if pythoncom is not None:
                with suppress(Exception):
                    pythoncom.CoUninitialize()
            gc.collect()
    except Exception as exc:
        error = exc
    if error is not None:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
