from __future__ import annotations

import sys


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--word-qa-worker":
        from app.word_qa_worker import main as worker_main

        raise SystemExit(worker_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "--server":
        from app.server import main as server_main

        raise SystemExit(server_main())
    if len(sys.argv) > 1 and sys.argv[1] == "--server-backup":
        from app.server import backup_main

        raise SystemExit(backup_main())
    from app.desktop import main

    main()
