class ApprovalRequired(Exception):
    """Raised by a tool when the action needs a human decision before it may run."""

    def __init__(self, tool: str, arguments: dict) -> None:
        super().__init__(f"approval required for {tool}")
        self.tool = tool
        self.arguments = arguments
