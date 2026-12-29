"""Expose aggregate platform account metadata without tenant business records.

Revision ID: 0026_platform_owner_metadata
Revises: 0025_email_verify_one_active
"""

# ruff: noqa: I001
from alembic import op


revision = "0026_platform_owner_metadata"
down_revision = "0025_email_verify_one_active"
branch_labels = None
depends_on = None


def upgrade():
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.platform_owner_summary()
        RETURNS jsonb
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog
        AS $function$
        DECLARE
            owner_id uuid;
            summary jsonb;
        BEGIN
            owner_id := NULLIF(
                current_setting('app.current_user_id', true),
                ''
            )::uuid;

            IF owner_id IS NULL OR NOT EXISTS (
                SELECT 1
                FROM public.platform_owners AS owner_grant
                WHERE owner_grant.user_id = owner_id
            ) THEN
                RAISE EXCEPTION 'Platform owner access required.'
                    USING ERRCODE = '42501';
            END IF;

            SELECT jsonb_build_object(
                'companies', (
                    SELECT jsonb_build_object(
                        'total', count(*),
                        'active', count(*) FILTER (WHERE is_active),
                        'inactive', count(*) FILTER (WHERE NOT is_active)
                    )
                    FROM public.companies
                ),
                'users', (
                    SELECT jsonb_build_object(
                        'total', count(*),
                        'active', count(*) FILTER (WHERE is_active),
                        'inactive', count(*) FILTER (WHERE NOT is_active),
                        'verified', count(*) FILTER (WHERE email_verified),
                        'unverified', count(*) FILTER (WHERE NOT email_verified)
                    )
                    FROM public.users
                ),
                'membership_roles', COALESCE(
                    (
                        SELECT jsonb_agg(
                            jsonb_build_object(
                                'role', role_counts.role,
                                'count', role_counts.member_count
                            )
                            ORDER BY role_counts.role
                        )
                        FROM (
                            SELECT membership.role, count(*) AS member_count
                            FROM public.company_memberships AS membership
                            GROUP BY membership.role
                        ) AS role_counts
                    ),
                    '[]'::jsonb
                ),
                'company_accounts', COALESCE(
                    (
                        SELECT jsonb_agg(
                            jsonb_build_object(
                                'name', company.name,
                                'status', CASE
                                    WHEN company.is_active THEN 'active'
                                    ELSE 'inactive'
                                END,
                                'member_count', (
                                    SELECT count(*)
                                    FROM public.company_memberships AS membership
                                    WHERE membership.company_id = company.id
                                ),
                                'active_member_count', (
                                    SELECT count(*)
                                    FROM public.company_memberships AS membership
                                    WHERE membership.company_id = company.id
                                      AND membership.status = 'active'
                                )
                            )
                            ORDER BY company.created_at DESC, company.name
                        )
                        FROM public.companies AS company
                    ),
                    '[]'::jsonb
                )
            )
            INTO summary;

            RETURN summary;
        END
        $function$
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.platform_owner_summary() FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.platform_owner_summary() TO sales_dash_app"
    )


def downgrade():
    op.execute(
        "REVOKE EXECUTE ON FUNCTION public.platform_owner_summary() FROM sales_dash_app"
    )
    op.execute("DROP FUNCTION IF EXISTS public.platform_owner_summary()")
