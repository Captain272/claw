"""
External MCP connectors: ~/.claw/mcp.json is loaded, normalized to the SDK transport
shape, and each server is allowed — so a connector the user drops in is instantly usable.
"""
import json

from core import agent_brain


def _write(tmp_path, monkeypatch, data):
    """Point ~/.claw/mcp.json at a temp HOME (the loader uses os.path.expanduser)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    claw = tmp_path / ".claw"
    claw.mkdir(exist_ok=True)
    (claw / "mcp.json").write_text(json.dumps(data))


def test_missing_file_is_clean_empty(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))          # no ~/.claw/mcp.json present
    assert agent_brain._external_mcp() == ({}, [])


def test_loads_and_normalizes_stdio(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"mcpServers": {
        "gmail": {"command": "npx", "args": ["-y", "gmail-mcp"]}}})
    servers, allow = agent_brain._external_mcp()
    assert servers["gmail"]["type"] == "stdio"        # normalized
    assert servers["gmail"]["command"] == "npx"
    assert allow == ["mcp__gmail"]


def test_http_server_and_claw_name_skipped(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"mcpServers": {
        "remote": {"url": "https://example.com/mcp"},
        "claw": {"command": "should-be-ignored"}}})   # reserved for our in-process server
    servers, allow = agent_brain._external_mcp()
    assert "claw" not in servers
    assert servers["remote"]["type"] == "http"
    assert allow == ["mcp__remote"]


def test_bare_dict_without_wrapper(tmp_path, monkeypatch):
    _write(tmp_path, monkeypatch, {"slack": {"command": "slack-mcp", "args": []}})
    servers, allow = agent_brain._external_mcp()
    assert "slack" in servers and allow == ["mcp__slack"]
