from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
BUILD_SCRIPT = ROOT / "scripts" / "build_release.ps1"
AGENTS_DOC = ROOT / "AGENTS.md"


def _extract_run_blocks(workflow_text: str) -> list[str]:
    """Extract shell commands from single-line and multiline YAML `run:` keys."""
    lines = workflow_text.splitlines()
    blocks: list[str] = []
    idx = 0
    while idx < len(lines):
        line = lines[idx]
        match = re.match(r"^(\s*)run:\s*(.*)$", line)
        if not match:
            idx += 1
            continue

        base_indent = len(match.group(1))
        rest = match.group(2).strip()
        if rest in {"|", "|-", "|+", ">", ">-", ">+"}:
            idx += 1
            block_lines: list[str] = []
            while idx < len(lines):
                current = lines[idx]
                if current.strip() == "":
                    block_lines.append("")
                    idx += 1
                    continue
                indent = len(current) - len(current.lstrip(" "))
                if indent <= base_indent:
                    break
                block_lines.append(current)
                idx += 1
            blocks.append("\n".join(block_lines))
        else:
            blocks.append(rest)
            idx += 1
    return blocks


class ReleaseWorkflowTests(unittest.TestCase):
    def test_release_workflow_triggers_and_top_level_permissions(self) -> None:
        text = RELEASE_WORKFLOW.read_text(encoding="utf-8")

        self.assertIn('tags:\n      - "v*.*.*"', text)
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("version:", text)
        self.assertRegex(
            text,
            r"(?m)^permissions:\n  contents: read\n",
        )

    def test_release_workflow_jobs_permissions_and_slsa_attestation(self) -> None:
        text = RELEASE_WORKFLOW.read_text(encoding="utf-8")

        self.assertIn("  quality-and-tests:", text)
        self.assertIn("  windows-build:", text)
        self.assertIn("  publish-release:", text)

        publish_section = text.split("  publish-release:", maxsplit=1)[1]
        self.assertIn("- quality-and-tests", publish_section)
        self.assertIn("- windows-build", publish_section)
        self.assertIn("contents: write", publish_section)
        self.assertIn("id-token: write", publish_section)
        self.assertIn("attestations: write", publish_section)
        self.assertIn("uses: actions/attest-build-provenance@v2", publish_section)
        self.assertIn("release_dist/StoriesPessoal.exe", publish_section)
        self.assertIn("release_dist/StoriesPessoal-CLI.exe", publish_section)
        self.assertIn(
            "release_dist/StoriesPessoal-${{ needs.windows-build.outputs.version }}-Windows-x64.zip",
            publish_section,
        )
        self.assertIn("SHA256SUMS.txt", publish_section)
        self.assertIn("--generate-notes", publish_section)

        before_publish = text.split("  publish-release:", maxsplit=1)[0]
        self.assertNotIn("contents: write", before_publish)
        self.assertNotIn("id-token: write", before_publish)
        self.assertNotIn("attestations: write", before_publish)

    def test_release_workflow_avoids_unsafe_expression_interpolation_in_run_blocks(
        self,
    ) -> None:
        text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        run_blocks = _extract_run_blocks(text)
        self.assertGreater(len(run_blocks), 0)
        for block in run_blocks:
            self.assertNotIn(
                "${{",
                block,
                f"Found direct GitHub Actions expression interpolation inside run block:\n{block}",
            )

    def test_build_release_script_derives_and_validates_version(self) -> None:
        script = BUILD_SCRIPT.read_text(encoding="utf-8")

        self.assertNotIn("v2.1.0", script)
        self.assertIn("git -C $RepoRoot describe --tags --exact-match", script)
        self.assertIn("git -C $RepoRoot describe --tags --always --dirty", script)
        self.assertIn("return 'dev'", script)
        self.assertIn("^[A-Za-z0-9][A-Za-z0-9._-]*$", script)
        self.assertIn("StoriesPessoal-$Version-Windows-x64.zip", script)
        self.assertIn("SHA256SUMS.txt", script)

    def test_agents_documents_dynamic_version_and_verification(self) -> None:
        doc = AGENTS_DOC.read_text(encoding="utf-8")

        self.assertIn("scripts/build_release.ps1 -SkipTests", doc)
        self.assertIn("scripts/build_release.ps1 -Version ", doc)
        self.assertIn("git describe --tags --exact-match", doc)
        self.assertIn("gh attestation verify", doc)


if __name__ == "__main__":
    unittest.main()
