"""Entry point of the MCP bundle: scripts/mcpb.py puts it in server/, beside the loadcap modules it needs."""
import sys

from loadcap.mcp_server import main

sys.exit(main())
