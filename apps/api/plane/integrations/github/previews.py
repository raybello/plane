# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Preview deployments for pull requests.

Sources:
- deployment_status (success) with an environment URL, matched to PRs by head SHA or branch;
- bot comments from Vercel, Netlify, Cloudflare Pages and AWS Amplify;
- custom Markdown links whose label ends in "Preview" (e.g. "[Storybook Preview](https://...)"),
  in the PR description or in comments by the PR author or a bot.
Previews of PRs inactive for 30 days are not shown and are pruned on the next update.
"""

import re
from datetime import timedelta
from typing import Dict, Iterable, List, Optional
from urllib.parse import urlparse

from django.utils import timezone

from plane.integrations.constants import EntityKind, Provider
from plane.integrations.events.registry import EventContext, on
from plane.integrations.github.pull_requests import repository_for
from plane.integrations.models import ExternalEntity

EXPIRY = timedelta(days=30)
MAX_PREVIEWS = 10

PROVIDERS = (
    ("vercel", ("vercel.app", "vercel.sh"), ("vercel[bot]",)),
    ("netlify", ("netlify.app", "netlify.com"), ("netlify[bot]",)),
    ("cloudflare", ("pages.dev", "workers.dev"), ("cloudflare-pages[bot]", "cloudflare-workers-and-pages[bot]")),
    ("amplify", ("amplifyapp.com",), ("aws-amplify-us-east-1[bot]", "aws-amplify[bot]")),
)
PROVIDER_NAMES = {"vercel": "Vercel", "netlify": "Netlify", "cloudflare": "Cloudflare", "amplify": "Amplify"}

# [label ending in "Preview"](https://...)
CUSTOM_LINK_RE = re.compile(r"\[([^\]\n]{0,80}?preview)\]\((https?://[^\s)]+)\)", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s)\]\"'<>|]+")


def provider_for(url: str = "", login: str = "") -> Optional[str]:
    host = (urlparse(url).hostname or "").lower() if url else ""
    login = (login or "").lower()
    for key, domains, bots in PROVIDERS:
        if any(host == d or host.endswith("." + d) for d in domains) or login in bots:
            return key
    return None


def custom_previews(markdown: str) -> List[Dict[str, str]]:
    return [
        {"name": label.strip(), "url": url, "provider": provider_for(url) or "custom"}
        for label, url in CUSTOM_LINK_RE.findall(markdown or "")
    ]


def bot_previews(markdown: str, login: str) -> List[Dict[str, str]]:
    """Preview URLs from a deployment bot's comment (hosted on that provider's domain)."""
    provider = provider_for(login=login)
    if provider is None:
        return []
    previews = []
    for url in URL_RE.findall(markdown or ""):
        if provider_for(url) == provider and "inspect" not in url and "dashboard" not in urlparse(url).path:
            previews.append({"name": f"{PROVIDER_NAMES[provider]} preview", "url": url, "provider": provider})
            break  # the first matching URL is the preview; the rest are dashboards and logs
    return previews


def active_previews(entity: ExternalEntity) -> List[Dict[str, str]]:
    updated = entity.external_updated_at or entity.updated_at
    if updated and timezone.now() - updated > EXPIRY:
        return []
    return list(entity.data.get("previews") or [])


def merge_previews(entity: ExternalEntity, previews: Iterable[Dict[str, str]], replace_source: Optional[str] = None):
    """Add or refresh previews (one per name). replace_source drops previews from that source first,
    so editing the PR description removes links that were deleted from it."""
    current = active_previews(entity)
    if replace_source:
        current = [preview for preview in current if preview.get("source") != replace_source]
    by_name = {preview["name"]: preview for preview in current}
    now = timezone.now().isoformat()
    for preview in previews:
        by_name[preview["name"]] = {**preview, "updated_at": now}
    merged = sorted(by_name.values(), key=lambda p: p.get("updated_at", ""), reverse=True)[:MAX_PREVIEWS]
    if merged != entity.data.get("previews"):
        entity.data = {**entity.data, "previews": merged}
        ExternalEntity.objects.filter(pk=entity.pk).update(data=entity.data)
    return merged


@on(Provider.GITHUB, "pull_request")
@on(Provider.GITHUB_ENTERPRISE, "pull_request")
def previews_from_description(ctx: EventContext):
    entity = ctx.shared.get("pull_request")
    if entity is None or ctx.shared.get("stale"):
        return "skipped"
    body = (ctx.payload.get("pull_request") or {}).get("body") or ""
    previews = [{**preview, "source": "description"} for preview in custom_previews(body)]
    return {"previews": len(merge_previews(entity, previews, replace_source="description"))}


@on(Provider.GITHUB, "issue_comment")
@on(Provider.GITHUB_ENTERPRISE, "issue_comment")
def previews_from_comment(ctx: EventContext):
    gh_issue = ctx.payload.get("issue") or {}
    comment = ctx.payload.get("comment") or {}
    if ctx.installation is None or not gh_issue.get("pull_request") or ctx.action == "deleted":
        return "ignored"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    entity = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.PULL_REQUEST, number=gh_issue.get("number")
    ).first()
    if entity is None:
        return "unknown-pr"
    author = (comment.get("user") or {}).get("login", "")
    is_bot = (comment.get("user") or {}).get("type") == "Bot" or author.endswith("[bot]")
    previews = bot_previews(comment.get("body"), author)
    if author == entity.author_login or is_bot:
        previews += custom_previews(comment.get("body"))
    if not previews:
        return "none"
    return {"previews": len(merge_previews(entity, [{**p, "source": "comment"} for p in previews]))}


@on(Provider.GITHUB, "deployment_status")
@on(Provider.GITHUB_ENTERPRISE, "deployment_status")
def previews_from_deployment(ctx: EventContext):
    status = ctx.payload.get("deployment_status") or {}
    deployment = ctx.payload.get("deployment") or {}
    url = status.get("environment_url") or ""
    if ctx.installation is None or status.get("state") != "success" or not url:
        return "ignored"
    repository = repository_for(ctx)
    if repository is None:
        return "no-repository"
    entities = ExternalEntity.objects.filter(
        repository=repository, kind=EntityKind.PULL_REQUEST, state__in=["open", "draft"]
    )
    sha, ref = deployment.get("sha"), deployment.get("ref")
    matches = [
        e for e in entities if (sha and e.data.get("head_sha") == sha) or (ref and e.data.get("head_ref") == ref)
    ]
    creator = (deployment.get("creator") or {}).get("login", "")
    provider = provider_for(url, creator) or "custom"
    environment = deployment.get("environment") or status.get("environment") or "Preview"
    name = PROVIDER_NAMES.get(provider, environment) + (" preview" if provider != "custom" else "")
    preview = {"name": name, "url": url, "provider": provider, "source": "deployment", "environment": environment}
    for entity in matches:
        merge_previews(entity, [preview])
    return {"prs": len(matches)}
