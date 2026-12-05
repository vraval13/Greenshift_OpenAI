"""GitHub integration: dispatch workflows and open cron-moving PRs."""

from .client import GitHubClient, GitHubError

__all__ = ["GitHubClient", "GitHubError"]
