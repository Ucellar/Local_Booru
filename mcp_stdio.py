"""(v5.44.221) Local Booru for an AI app (MCP, stdio): the app starts this file with the program's Python — see
«Настройки → ИИ (MCP)» for the text to put into the app.  Every line goes to the running program (its MCP must be on);
without it, reading only (``core/mcp_server.main_stdio``)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

if __name__ == "__main__":
    from core.mcp_server import main_stdio
    raise SystemExit(main_stdio())
