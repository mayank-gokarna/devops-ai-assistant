"""Integration registry: maps a connection ``kind`` to its client class and UI metadata.

To add a new integration (e.g. GitHub Actions, Bitbucket, Prometheus):
  1. subclass :class:`app.integrations.base.BaseIntegration` (read-only GET methods),
  2. register it in ``REGISTRY`` below with its form fields,
  3. expose tools for the AI in :mod:`app.ai.tools`.
"""

from __future__ import annotations

from typing import Any

from .argocd import ArgoCDIntegration
from .aws import AWSIntegration
from .base import BaseIntegration
from .git import GitHubIntegration, GitLabIntegration
from .jenkins import JenkinsIntegration
from .jfrog import JFrogIntegration
from .jira import JiraIntegration

REGISTRY: dict[str, type[BaseIntegration]] = {
    "jenkins": JenkinsIntegration,
    "github": GitHubIntegration,
    "gitlab": GitLabIntegration,
    "argocd": ArgoCDIntegration,
    "aws": AWSIntegration,
    "jira": JiraIntegration,
    "jfrog": JFrogIntegration,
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
    "aws": {
        "label": "AWS (read-only)",
        "category": "cloud",
        "url_hidden": True,
        "default_url": "aws://",
        "username_label": "Access key ID (optional)",
        "secret_label": "Secret access key (optional)",
        "secret_help": "Leave both empty to use a profile below (e.g. after 'aws sso login') or the server's default "
                       "credentials. Use an identity/role with the AWS managed ReadOnlyAccess policy - never admin keys.",
        "options": [
            {"key": "region", "label": "Region (e.g. eu-west-1)", "type": "text"},
            {"key": "profile", "label": "AWS CLI profile name (optional, from ~/.aws/config on the server)", "type": "text"},
            {"key": "role_arn", "label": "Role to assume (optional, e.g. arn:aws:iam::123456789012:role/devops-ai-readonly)", "type": "text"},
            {"key": "external_id", "label": "External ID for the role (optional)", "type": "text"},
        ],
    },
    "jira": {
        "label": "Jira",
        "category": "tracking",
        "url_placeholder": "https://yourcompany.atlassian.net  (or your Jira Server URL)",
        "username_label": "Email (Jira Cloud) - leave empty for a Server/Data Center personal access token",
        "secret_label": "API token (Cloud) or personal access token (Server/DC)",
        "secret_help": "Cloud: id.atlassian.com > Security > API tokens. Server/DC: Profile > Personal Access Tokens. "
                       "The account only needs Browse Projects permission.",
        "options": [
            {"key": "default_projects", "label": "Default project keys (comma separated, optional)", "type": "list"},
        ],
    },
    "jfrog": {
        "label": "JFrog Artifactory",
        "category": "artifacts",
        "url_placeholder": "https://yourcompany.jfrog.io",
        "username_label": "Username (optional - leave empty when using an access token)",
        "secret_label": "Access token (or password/identity token with a username)",
        "secret_help": "JFrog Platform > User Management > Access Tokens. A token scoped to a read-only group is enough.",
        "options": [],
    },
}
