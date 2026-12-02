from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ordax_dev_agent.models import ActionResult
from ordax_dev_agent.projects import Project
from ordax_dev_agent.workspace_actions import WorkspaceActions


class _Memory:
    def __init__(self, active_slug: str | None):
        self._active_slug = active_slug

    def active_project(self):
        if self._active_slug is None:
            return None
        return {"name": self._active_slug}


class _Registry(WorkspaceActions):
    def __init__(self, projects, active_slug, repositories):
        self.projects = projects
        self._memory = _Memory(active_slug)
        self._repositories = repositories

    def _memory_store_instance(self):
        return self._memory

    def _preview_mode(self, project):
        return "not-configured"

    def git_repository_info(self, payload):
        return ActionResult(
            True,
            "repository inspected",
            dict(self._repositories[payload["project"]]),
        )


class WorkspaceRepositoryCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        valid_root = root / "registered"
        valid_root.mkdir()
        non_repo_root = root / "non-repository"
        non_repo_root.mkdir()

        self.projects = {
            "registered": Project(slug="registered", root=valid_root),
            "non_repository": Project(slug="non_repository", root=non_repo_root),
        }
        self.repositories = {
            "registered": {
                "is_repository": True,
                "remote": "https://github.com/ordaxsystems/ordax-runtime.git",
                "branch": "main",
                "root": str(valid_root),
            },
            "non_repository": {
                "is_repository": False,
                "root": str(non_repo_root),
            },
        }

    def test_stale_memory_active_project_is_not_published(self):
        registry = _Registry(
            self.projects,
            active_slug="web-app",
            repositories=self.repositories,
        )

        result = registry.workspace_repository_catalog({})

        self.assertTrue(result.ok)
        self.assertIsNone(result.data["active_project"])
        self.assertEqual(
            [project["slug"] for project in result.data["projects"]],
            ["registered"],
        )

    def test_active_project_must_survive_repository_validation(self):
        registry = _Registry(
            self.projects,
            active_slug="non_repository",
            repositories=self.repositories,
        )

        result = registry.workspace_repository_catalog({})

        self.assertTrue(result.ok)
        self.assertIsNone(result.data["active_project"])
        self.assertEqual(
            [project["slug"] for project in result.data["projects"]],
            ["registered"],
        )

    def test_active_project_is_returned_when_present_in_visible_catalog(self):
        registry = _Registry(
            self.projects,
            active_slug="registered",
            repositories=self.repositories,
        )

        result = registry.workspace_repository_catalog({})

        self.assertTrue(result.ok)
        self.assertEqual(result.data["active_project"], "registered")
        self.assertEqual(
            [project["slug"] for project in result.data["projects"]],
            ["registered"],
        )


if __name__ == "__main__":
    unittest.main()
