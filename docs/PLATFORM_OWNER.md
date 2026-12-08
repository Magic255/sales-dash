# Platform owner account

The platform-owner grant is distinct from company Admin membership. It provides app-wide operational oversight only; it does not grant access to customer, sales, inventory, supplier, or other tenant business records.

## Provision the permanent owner

Run this command only from a trusted operator environment with `ADMIN_DATABASE_URL` configured:

```powershell
flask --app backend/run.py create-platform-owner
```

The command creates an account if needed, grants the global platform-owner role, and leaves email verification and password setup to the account holder. If the email already exists, it grants the role to that existing account rather than creating a duplicate. It never prints or accepts a password.

The owner must verify their email using the normal verification flow, set a private password using **Forgot password?**, then sign in. Configure MFA immediately after first sign-in.

## Security boundary

- Only the separate operator database connection can grant or revoke the platform-owner role.
- The web runtime can read only the signed-in user's own platform-owner grant.
- Platform ownership does not bypass PostgreSQL tenant row-level security.
- Global oversight screens must use purpose-built, non-sensitive operational summaries; tenant business records remain private to each company.
- Never place operator credentials or real passwords in source control, chat, logs, or the public web service.


## Owner dashboard integrations

After deploying the dashboard, configure these server-side environment variables to enable the operational panels:

- \`VERCEL_ACCESS_TOKEN\`: read-only Vercel API token with access to the SALES DASH Vercel project.
- \`VERCEL_PROJECT_ID\`: the Vercel project ID.
- \`VERCEL_TEAM_ID\`: the Vercel team ID (preferred over the team slug).
- \`GITHUB_REPOSITORY\`: repository in owner/name format; defaults to Magic255/sales-dash.
- \`GITHUB_READ_TOKEN\`: optional fine-grained, read-only token if the repository is private or GitHub API access needs authentication.

The Vercel token is used only by the server to request deployment metadata. It is never returned to the browser. Without the Vercel variables, the dashboard still shows application categories, system/database health, and GitHub development activity, while the deployment panels clearly report that Vercel is not configured.

The dashboard does not read company records. It displays module availability, open pull requests/issues, database readiness, and deployment metadata only.
