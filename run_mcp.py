"""供 MCP 客户端以绝对路径直接启动的入口：

    python C:/path/to/mcp-sql-guard/run_mcp.py --db C:/path/to/demo.db
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sqlguard.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
