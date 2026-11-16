"""Docs checks. Mermaid diagrams can't be rendered in CI here, so catch the mistake that
broke them once: a reserved Mermaid keyword used as a node id (`graph` in a flowchart
makes GitHub show "Parse error ... got 'GRAPH'")."""

import re
from pathlib import Path

import pytest

DOCS = [Path("README.md"), Path("docs/architecture.md")]
RESERVED = {"graph", "end", "subgraph", "flowchart", "class", "classDef", "style", "click",
            "direction", "linkStyle", "call", "href"}
NODE_ID = re.compile(r"(?:^|-->|<-->|-\.->|\|)\s*([A-Za-z_]\w*)\s*[\[\(\{]", re.M)


def mermaid_blocks(path: Path) -> list[str]:
    return re.findall(r"```mermaid\n(.*?)```", path.read_text(), re.S)


@pytest.mark.parametrize("path", DOCS, ids=str)
def test_mermaid_node_ids_are_not_keywords(path: Path) -> None:
    blocks = mermaid_blocks(path)
    assert blocks, f"{path} has no mermaid diagrams"
    for block in blocks:
        if block.split()[0] in ("flowchart", "graph"):
            reserved = set(NODE_ID.findall(block)) & RESERVED
            assert not reserved, f"{path}: reserved Mermaid keyword used as a node id: {sorted(reserved)}"


def test_the_check_catches_the_original_bug() -> None:
    broken = 'flowchart LR\n    service --> graph["LangGraph agent"]\n    graph --> db\n'
    assert "graph" in set(NODE_ID.findall(broken)) & RESERVED
