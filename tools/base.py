"""
tools/base.py
-------------
Abstract base class for all EWA tools.

This mirrors the Claude tool-use pattern: every capability the agent has is
exposed as a named, self-describing Tool object with an execute() method.
The orchestrator holds a registry of tools and calls them by name.

Benefits of this design:
- Tools are independently testable
- Tools can be swapped (e.g., swap JiraClient for a GitHubClient) without
  touching the orchestrator
- Dry-run behaviour is encapsulated in the tool, not scattered across code
- New tools can be added without changing the orchestration logic

Usage:
    class MyTool(BaseTool):
        name = "my_tool"
        description = "Does something useful"

        def execute(self, **kwargs) -> dict:
            ...
            return {"result": "..."}
"""

from abc import ABC, abstractmethod
from typing import Any


class BaseTool(ABC):
    """
    Abstract base for all agent tools.

    Every tool must declare:
      - name: unique identifier used to reference the tool
      - description: human-readable explanation of what the tool does
      - execute(): the actual implementation
    """

    #: Unique identifier for this tool (used in logs and tool registries)
    name: str = ""

    #: One-sentence description of what this tool does (shown in dry-run output)
    description: str = ""

    def __repr__(self) -> str:
        return f"<Tool name={self.name!r}>"

    @abstractmethod
    def execute(self, **kwargs: Any) -> dict[str, Any]:
        """
        Execute the tool and return a result dict.

        Implementations must:
        - Never raise exceptions for expected failure cases — encode errors in the result
        - Include a 'success' bool in the returned dict
        - Respect a `dry_run` attribute if present, logging intent instead of acting

        Args:
            **kwargs: Tool-specific parameters

        Returns:
            A dict containing at minimum {'success': bool}
        """
        ...
