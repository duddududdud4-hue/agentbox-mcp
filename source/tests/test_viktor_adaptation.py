"""Tests for Viktor MCP skill instructions and OAuth client guidance."""
from pathlib import Path
import runtime
import task_tools


def test_get_agent_instructions_supports_viktor_and_default(tmp_path):
    cfg = runtime.config()
    runtime.initialize(cfg, tmp_path)

    default_info = task_tools.get_agent_instructions()
    assert "Notion" in default_info["instructions"]
    assert "viktor_instructions" in default_info
    assert "viktor_prompt" in default_info
    assert "Notion" not in default_info["viktor_instructions"]

    viktor_info = task_tools.get_agent_instructions(client="viktor")
    assert viktor_info["client"] == "viktor"
    assert "Notion" not in viktor_info["instructions"]
    assert "apply_edits" in viktor_info["instructions"]
    assert "run_command" in viktor_info["instructions"]
    assert "start_task" in viktor_info["master_prompt"]


def test_viktor_skill_markdown_and_zip_exist():
    root = Path(__file__).resolve().parents[2]
    skill_md = root / "docs" / "viktor-skill" / "SKILL.md"
    skill_zip = root / "docs" / "viktor-agentbox-skill.zip"
    assert skill_md.is_file()
    text = skill_md.read_text(encoding="utf-8")
    assert text.startswith("---\nname: agentbox-local-pc\n")
    assert "description:" in text
    assert skill_zip.is_file()
