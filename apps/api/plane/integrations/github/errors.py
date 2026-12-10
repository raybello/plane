# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from typing import Optional


class GitHubError(Exception):
    """Base error. `retryable` tells the event task whether to retry the delivery."""

    retryable = False

    def __init__(self, message: str, *, status: Optional[int] = None, retry_after: Optional[float] = None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class GitHubNotConfigured(GitHubError):
    pass


class GitHubAuthError(GitHubError):
    pass


class GitHubNotFound(GitHubError):
    pass


class GitHubRequestError(GitHubError):
    """4xx other than auth, not-found and rate limits: retrying will not help."""


class GitHubRetryableError(GitHubError):
    retryable = True


class GitHubRateLimited(GitHubRetryableError):
    pass


class GitHubServerError(GitHubRetryableError):
    pass
