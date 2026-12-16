-- Nhaav LEGACY production schema (the nine tables currently live on Supabase).
--
-- Reconstructed from the read-only production inventory: table set, column
-- names/types/nullability, the ten enum types with their labels, the twelve
-- foreign keys, and the observed index/constraint names (PostgreSQL's default
-- `*_key` naming, which is *not* what migration 3241ce641a7d would produce).
--
-- Purpose: local rehearsal of the data migration. This file is NEVER run
-- against Supabase. Load it into a scratch database, e.g.
--     psql "$LEGACY_URL" -f ops/legacy_migration/legacy_schema.sql
--
-- Deliberately faithful details that matter for the migration:
--   * NO column defaults anywhere (production reported none).
--   * documents uses `ocr_extracted` (jsonb) and `status`, not the models'
--     `ocr_extracted_data` / `verification_status`.
--   * quotestatus contains `pending`, a value the current ORM enum lacks.
--   * notificationtype/documenttype/requeststatus are narrower than the models.

BEGIN;

CREATE TYPE availabilitystatus AS ENUM ('available', 'busy', 'unavailable');
CREATE TYPE documentstatus     AS ENUM ('pending', 'verified', 'rejected');
CREATE TYPE documenttype       AS ENUM ('cdc', 'coc', 'surveyor_license', 'other');
CREATE TYPE jobstatus          AS ENUM ('active', 'completed', 'cancelled');
CREATE TYPE notificationtype   AS ENUM ('quote', 'job', 'review', 'verification');
CREATE TYPE quotestatus        AS ENUM ('pending', 'accepted', 'rejected');
CREATE TYPE requeststatus      AS ENUM ('open', 'quoted', 'assigned', 'completed', 'cancelled');
CREATE TYPE urgencylevel       AS ENUM ('low', 'medium', 'high');
CREATE TYPE userrole           AS ENUM ('provider', 'client', 'admin', 'supplier');
CREATE TYPE verificationstatus AS ENUM ('pending', 'verified', 'rejected');

CREATE TABLE users (
    id            uuid PRIMARY KEY,
    email         varchar NOT NULL,
    password_hash varchar NOT NULL,
    role          userrole NOT NULL,
    full_name     varchar,
    phone         varchar,
    is_verified   boolean NOT NULL,
    created_at    timestamptz NOT NULL,
    last_login    timestamptz
);
CREATE UNIQUE INDEX ix_users_email ON users (email);
CREATE INDEX ix_users_id ON users (id);

CREATE TABLE profiles (
    id                  uuid PRIMARY KEY,
    user_id             uuid NOT NULL,
    position            varchar,
    company_name        varchar,
    bio                 varchar,
    years_experience    integer NOT NULL,
    skills              jsonb,
    ports_served        jsonb,
    availability_status availabilitystatus NOT NULL,
    verification_status verificationstatus NOT NULL,
    badge_label         varchar,
    rating_avg          double precision NOT NULL,
    jobs_completed      integer NOT NULL,
    created_at          timestamptz NOT NULL,
    updated_at          timestamptz NOT NULL,
    CONSTRAINT profiles_user_id_key UNIQUE (user_id)
);
CREATE INDEX ix_profiles_id ON profiles (id);

CREATE TABLE documents (
    id               uuid PRIMARY KEY,
    user_id          uuid NOT NULL,
    document_type    documenttype NOT NULL,
    file_url         varchar NOT NULL,
    ocr_extracted    jsonb,
    verification_score double precision,
    status           documentstatus NOT NULL,
    created_at       timestamptz NOT NULL,
    updated_at       timestamptz NOT NULL
);
CREATE INDEX ix_documents_id ON documents (id);

CREATE TABLE quotes (
    id         uuid PRIMARY KEY,
    request_id uuid NOT NULL,
    provider_id uuid NOT NULL,
    amount     double precision NOT NULL,
    currency   varchar NOT NULL,
    message    varchar,
    status     quotestatus NOT NULL,
    created_at timestamptz NOT NULL,
    updated_at timestamptz NOT NULL
);
CREATE INDEX ix_quotes_id ON quotes (id);

CREATE TABLE service_requests (
    id           uuid PRIMARY KEY,
    client_id    uuid NOT NULL,
    service_type varchar NOT NULL,
    port         varchar NOT NULL,
    description  varchar,
    urgency      urgencylevel NOT NULL,
    status       requeststatus NOT NULL,
    created_at   timestamptz NOT NULL,
    updated_at   timestamptz NOT NULL
);
CREATE INDEX ix_service_requests_id ON service_requests (id);

CREATE TABLE jobs (
    id           uuid PRIMARY KEY,
    request_id   uuid NOT NULL,
    provider_id  uuid NOT NULL,
    quote_id     uuid NOT NULL,
    status       jobstatus NOT NULL,
    started_at   timestamptz,
    completed_at timestamptz,
    created_at   timestamptz NOT NULL,
    CONSTRAINT jobs_request_id_key UNIQUE (request_id),
    CONSTRAINT jobs_quote_id_key UNIQUE (quote_id)
);
CREATE INDEX ix_jobs_id ON jobs (id);

CREATE TABLE reviews (
    id               uuid PRIMARY KEY,
    job_id           uuid NOT NULL,
    reviewer_id      uuid NOT NULL,
    reviewed_user_id uuid NOT NULL,
    rating           integer NOT NULL,
    comment          varchar,
    created_at       timestamptz NOT NULL,
    CONSTRAINT reviews_job_id_key UNIQUE (job_id)
);

CREATE TABLE notifications (
    id         uuid PRIMARY KEY,
    user_id    uuid NOT NULL,
    title      varchar NOT NULL,
    message    varchar NOT NULL,
    type       notificationtype NOT NULL,
    is_read    boolean NOT NULL,
    created_at timestamptz NOT NULL
);

CREATE TABLE service_categories (
    id             uuid PRIMARY KEY,
    name           varchar NOT NULL,
    category_group varchar NOT NULL,
    CONSTRAINT service_categories_name_key UNIQUE (name)
);

ALTER TABLE documents        ADD CONSTRAINT documents_user_id_fkey FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE jobs             ADD CONSTRAINT jobs_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE jobs             ADD CONSTRAINT jobs_quote_id_fkey FOREIGN KEY (quote_id) REFERENCES quotes (id) ON DELETE CASCADE;
ALTER TABLE jobs             ADD CONSTRAINT jobs_request_id_fkey FOREIGN KEY (request_id) REFERENCES service_requests (id) ON DELETE CASCADE;
ALTER TABLE notifications    ADD CONSTRAINT notifications_user_id_fkey FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE profiles         ADD CONSTRAINT profiles_user_id_fkey FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE quotes           ADD CONSTRAINT quotes_provider_id_fkey FOREIGN KEY (provider_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE quotes           ADD CONSTRAINT quotes_request_id_fkey FOREIGN KEY (request_id) REFERENCES service_requests (id) ON DELETE CASCADE;
ALTER TABLE reviews          ADD CONSTRAINT reviews_job_id_fkey FOREIGN KEY (job_id) REFERENCES jobs (id) ON DELETE CASCADE;
ALTER TABLE reviews          ADD CONSTRAINT reviews_reviewed_user_id_fkey FOREIGN KEY (reviewed_user_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE reviews          ADD CONSTRAINT reviews_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES users (id) ON DELETE CASCADE;
ALTER TABLE service_requests ADD CONSTRAINT service_requests_client_id_fkey FOREIGN KEY (client_id) REFERENCES users (id) ON DELETE CASCADE;

COMMIT;
