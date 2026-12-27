from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CI_WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
BUILD_SCRIPT = ROOT / "scripts" / "build_release.ps1"
INSTALLER = ROOT / "installer" / "StoriesPessoal.iss"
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


def _extract_job_blocks(workflow_text: str) -> dict[str, list[str]]:
    """Extract top-level job blocks under the workflow `jobs:` mapping."""
    lines = workflow_text.splitlines()
    jobs: dict[str, list[str]] = {}
    in_jobs = False
    job_indent: int | None = None
    current_job: str | None = None

    for line in lines:
        stripped = line.strip()
        if not in_jobs:
            if re.match(r"^jobs:\s*(?:#.*)?$", line):
                in_jobs = True
            continue

        if stripped == "" or stripped.startswith("#"):
            if current_job is not None:
                jobs[current_job].append(line)
            continue

        indent = len(line) - len(line.lstrip(" "))
        if indent == 0:
            break

        if job_indent is None:
            job_indent = indent

        if indent == job_indent:
            match = re.match(r"^\s*([A-Za-z0-9_-]+):\s*(?:#.*)?$", line)
            if match:
                current_job = match.group(1)
                jobs[current_job] = []
                continue

        if current_job is not None:
            jobs[current_job].append(line)

    return jobs


def _extract_job_timeout_minutes(job_lines: list[str]) -> int | None:
    """Return the job-level `timeout-minutes` integer if present and valid."""
    prop_indent: int | None = None
    for line in job_lines:
        stripped = line.strip()
        if stripped == "" or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if prop_indent is None or indent < prop_indent:
            prop_indent = indent

    if prop_indent is None:
        return None

    for line in job_lines:
        stripped = line.strip()
        if stripped == "" or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if indent != prop_indent:
            continue
        match = re.match(r"^\s*timeout-minutes:\s*(.+?)\s*(?:#.*)?$", line)
        if not match:
            continue
        raw_value = match.group(1).strip()
        if re.fullmatch(r"-?[0-9]+", raw_value):
            return int(raw_value)
        return None

    return None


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
        self.assertIn("uses: actions/attest-build-provenance@v4", publish_section)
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

    def test_ci_and_release_workflows_define_positive_job_timeouts(self) -> None:
        expected_jobs = {
            CI_WORKFLOW: {"quality-and-tests", "windows-build"},
            RELEASE_WORKFLOW: {"quality-and-tests", "windows-build", "publish-release"},
        }
        for workflow_path, expected_names in expected_jobs.items():
            text = workflow_path.read_text(encoding="utf-8")
            job_blocks = _extract_job_blocks(text)
            self.assertGreater(
                len(job_blocks), 0, f"No jobs parsed from {workflow_path.name}"
            )
            self.assertTrue(
                expected_names.issubset(job_blocks.keys()),
                f"Expected jobs {sorted(expected_names)} in {workflow_path.name}, got {sorted(job_blocks.keys())}",
            )
            for job_name, job_lines in job_blocks.items():
                timeout = _extract_job_timeout_minutes(job_lines)
                self.assertIsInstance(
                    timeout,
                    int,
                    f"Job '{job_name}' in {workflow_path.name} must define an integer timeout-minutes",
                )
                assert timeout is not None
                self.assertGreater(
                    timeout,
                    0,
                    f"Job '{job_name}' in {workflow_path.name} must define a positive timeout-minutes, got {timeout}",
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

    def test_installer_is_built_checked_and_published(self) -> None:
        script = BUILD_SCRIPT.read_text(encoding="utf-8")
        release = RELEASE_WORKFLOW.read_text(encoding="utf-8")
        publish = release.split("  publish-release:", maxsplit=1)[1]

        self.assertIn("installer\\StoriesPessoal.iss", script)
        self.assertIn("StoriesPessoal-Setup-$Version.exe", script)
        self.assertIn(
            "_build_version.txt;", script.replace("$versionFile", "_build_version.txt")
        )
        for workflow in (CI_WORKFLOW.read_text(encoding="utf-8"), release):
            self.assertIn("choco install innosetup", workflow)
        # Loop de verificação, upload e criação da release.
        self.assertEqual(
            publish.count("StoriesPessoal-Setup-${RELEASE_VERSION}.exe"), 3
        )
        self.assertIn(
            "StoriesPessoal-Setup-${{ needs.windows-build.outputs.version }}.exe",
            publish,
        )

    def test_installer_never_kills_the_app_nor_deletes_user_data(self) -> None:
        text = INSTALLER.read_text(encoding="utf-8-sig")

        self.assertIn("PrivilegesRequired=lowest", text)
        self.assertIn("CloseApplications=no", text)
        self.assertNotIn("taskkill", text.lower())
        self.assertNotIn("[UninstallDelete]", text)
        self.assertNotIn("[InstallDelete]", text)

    def test_agents_documents_dynamic_version_and_verification(self) -> None:
        doc = AGENTS_DOC.read_text(encoding="utf-8")

        self.assertIn("scripts/build_release.ps1 -SkipTests", doc)
        self.assertIn("scripts/build_release.ps1 -Version ", doc)
        self.assertIn("git describe --tags --exact-match", doc)
        self.assertIn("gh attestation verify", doc)


if __name__ == "__main__":
    unittest.main()
