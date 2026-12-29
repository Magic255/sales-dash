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

The dashboard does not read tenant business records. It displays module availability, open pull requests/issues, database readiness, and deployment metadata only. The owner-gated account summary shows aggregate company/user statuses, company names and membership counts, and role distributions; it never returns user emails or sales, customer, inventory, finance, supplier, or other tenant business records.


## Secure production provisioning

The repository includes a manually triggered GitHub Actions workflow named **Provision permanent platform owner**. Before running it:

1. Add \`ADMIN_DATABASE_URL\` as a secret in the GitHub Actions environment named \`production\`. Do not add this operator connection to the Vercel web runtime or send it in chat.
2. Configure required reviewers for the \`production\` GitHub environment if approval is required by your release process.
3. Open **Actions → Provision permanent platform owner → Run workflow**, use the requested owner email, and approve the production environment if prompted.

The workflow applies pending Alembic migrations using the operator connection, then runs \`create-platform-owner\`. It does not generate or display a usable password. The account owner must verify their email and use the existing password-recovery flow to set a private password.

## Revoke an incorrect platform-owner grant

Use the manually triggered **Revoke mistaken platform-owner access** workflow with the exact account email entered twice. It uses the protected `production` environment and the `ADMIN_DATABASE_URL` secret. The command removes only the matching row from `platform_owners`; it does not delete the user, change company memberships, or touch tenant business records. Review the workflow run result before provisioning a replacement owner.

