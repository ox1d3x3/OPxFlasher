"""Entry point frozen into the portable builds (OPxFlasher.exe / .AppImage)."""

import sys

if __name__ == "__main__":
    if sys.argv[1:2] == ["mcp"]:
        # an AI program (Claude, Codex, LM Studio ...) starts the app as its MCP server: no window, MCP over stdio
        from opx.cli import main as cli_main

        sys.exit(cli_main(sys.argv[1:]))
    if sys.argv[1:2] == ["mcp-ask"]:  # that server asks the user before it removes anything
        from opx.gui.ask_window import main as ask_main

        sys.exit(ask_main())
    from opx.gui.app import main

    sys.exit(main())
