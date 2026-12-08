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
