# Setting up the GitHub integration

The instance needs a public **https** `WEB_URL`, because GitHub must reach the webhook endpoint (for example through a reverse proxy or a tunnel).

## 1. Create the GitHub App (instance admin)

1. Open **God Mode → GitHub**.
2. Under **Create the GitHub App**, enter:
   - an **App name** that's unique on GitHub;
   - the **Owner organization**, or leave it empty to create the App under your personal account;
   - the **GitHub host**: `github.com`, `<name>.ghe.com` or your GitHub Enterprise Server host.
3. Keep **Allow installing on any account** ticked unless only the owner organization will ever be connected.
4. Optionally tick **Set up GitHub autolinks automatically**. This needs repository administration permission.
   Keep **Create branches, draft pull requests and AGENTS.md updates** ticked to grant write access to repository contents; the agent conventions sync in `AGENTS.md` needs it (see `AGENTS.md` in this folder).
5. Click **Create GitHub App**. GitHub asks you to confirm, creates the App, and sends its keys back to Plane, which stores them encrypted. You land back on the God Mode page.
6. Click **Turn on**.

The page shows the webhook, callback and setup URLs the App uses. If you'd rather create the App by hand, open **Already have a GitHub App?**, enter its credentials, and configure the App on GitHub as follows:

- Webhook URL: `<your-plane-url>/api/integrations/github/webhook/` (active, with a secret).
- Callback URL: `<your-plane-url>/api/integrations/github/oauth/callback/`.
- Setup URL: `<your-plane-url>/api/integrations/github/install/callback/`, with **Redirect on update** turned on.
- Leave **Expire user authorization tokens** on or off; both are supported, because refresh tokens are handled.
- Repository permissions:
  - read and write: issues, pull requests;
  - read: contents, checks, commit statuses, deployments, merge queues, metadata;
  - read and write: administration (optional, for autolinks);
  - read and write: contents (optional, instead of read: for creating branches and draft PRs from Plane and for the `AGENTS.md` sync).
- Organization permissions: read members.
- Account permissions: read email addresses.
- Events: issues, issue comment, label, milestone, sub issues, pull request, pull request review, pull request review comment, pull request review thread, push, create, delete, check run, check suite, status, deployment, deployment status, merge group, repository.

## 2. Connect an organization (workspace admin)

1. Open **Workspace settings → Integrations** and click **Connect GitHub**.
2. On GitHub, pick the organization (or your account) and the repositories to share.
3. GitHub sends you back through a sign-in step. Plane uses it to check that your GitHub account can access that installation, and connects your personal account at the same time.
4. The organization and its repositories appear on the Integrations page. Use **Choose repositories** to change the selection on GitHub, and **Refresh** to re-read it.

One GitHub organization can be connected to only one workspace.

## 3. Connect personal accounts (everyone)

Each member can click **Connect GitHub account** on the same page. Activity, reviews and comments from GitHub are then attributed to them. Admins can also map GitHub usernames to members by hand under **People on GitHub**.

## Turning it off

**God Mode → GitHub → Turn off** stops all processing: webhooks return 404 and the workspace pages say GitHub isn't set up. Nothing is deleted. **Remove GitHub App** deletes the stored credentials.
