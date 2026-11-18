"""Integration registry: maps a connection ``kind`` to its client class and UI metadata.

To add a new integration (e.g. GitHub Actions, Bitbucket, Prometheus):
  1. subclass :class:`app.integrations.base.BaseIntegration` (read-only GET methods),
  2. register it in ``REGISTRY`` below with its form fields,
  3. expose tools for the AI in :mod:`app.ai.tools`.
"""

from __future__ import annotations

from typing import Any

from .argocd import ArgoCDIntegration
from .base import BaseIntegration
from .git import GitHubIntegration, GitLabIntegration
from .jenkins import JenkinsIntegration

REGISTRY: dict[str, type[BaseIntegration]] = {
    "jenkins": JenkinsIntegration,
    "github": GitHubIntegration,
    "gitlab": GitLabIntegration,
    "argocd": ArgoCDIntegration,
}

# Drives the Integrations tab form in the UI.
KIND_METADATA: dict[str, dict[str, Any]] = {
    "jenkins": {
        "label": "Jenkins",
        "category": "ci",
        "url_placeholder": "https://jenkins.example.com",
        "username_label": "Username",
        "username_required": True,
        "secret_label": "API token",
        "secret_help": "Jenkins > your user > Configure > API Token. Read-only (Overall/Read + Job/Read) is enough.",
        "options": [],
    },
    "github": {
        "label": "GitHub / GitHub Enterprise",
        "category": "git",
        "url_placeholder": "https://api.github.com  (GHE: https://ghe.example.com/api/v3)",
        "default_url": "https://api.github.com",
        "username_label": None,
        "secret_label": "Personal access token",
        "secret_help": "Fine-grained PAT with read-only Contents, Metadata and Pull requests access.",
        "options": [
            {"key": "organization", "label": "Organization (optional)", "type": "text"},
            {"key": "repositories", "label": "Default repositories (owner/repo, comma separated)", "type": "list"},
        ],
    },
    "gitlab": {
        "label": "GitLab",
        "category": "git",
        "url_placeholder": "https://gitlab.com",
        "default_url": "https://gitlab.com",
        "username_label": None,
        "secret_label": "Personal/Project access token",
        "secret_help": "Token with read_api + read_repository scopes.",
        "options": [
            {"key": "organization", "label": "Group (optional)", "type": "text"},
            {"key": "repositories", "label": "Default projects (group/project, comma separated)", "type": "list"},
        ],
    },
    "argocd": {
        "label": "Argo CD",
        "category": "cd",
        "url_placeholder": "https://argocd.example.com",
        "username_label": None,
        "secret_label": "API token",
        "secret_help": "argocd account generate-token --account <readonly-account>. Grant role:readonly.",
        "options": [
            {"key": "projects", "label": "Limit to projects (comma separated, optional)", "type": "list"},
        ],
    },
}
