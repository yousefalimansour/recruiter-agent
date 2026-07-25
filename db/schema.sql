-- schema.sql — AI Recruitment Agent database schema (PostgreSQL + pgvector)
--
-- Source of truth: CONTRACT.md §4 (emitted verbatim). Context: ../PRoject-Plans/Arch/02-DATA-MODEL.md
-- Applied automatically as a Postgres init script (docker-compose /docker-entrypoint-initdb.d)
-- or manually via `psql "$DATABASE_URL" -f db/schema.sql` for Neon/Render. See db/README.md.
--
-- PostgreSQL is the brain, memory, and audit log. Extensions come first, then all tables
-- and indexes. Table/column names here are referenced by every other builder — do not rename.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE EXTENSION IF NOT EXISTS "vector";

CREATE TABLE companies (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  name TEXT NOT NULL, domain TEXT UNIQUE, ats_type TEXT, ats_slug TEXT,
  careers_url TEXT, hq_country TEXT, metadata JSONB DEFAULT '{}', created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE jobs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  company_id UUID REFERENCES companies(id),
  -- Employer name as reported by the feed. Aggregator sources (RemoteOK,
  -- Remotive, Arbeitnow) have no row in `companies`, so without this the actual
  -- hiring company is lost and the UI can only show the board's name.
  company_name TEXT,
  source TEXT NOT NULL, external_id TEXT, dedup_key TEXT NOT NULL UNIQUE,
  url TEXT, title TEXT NOT NULL, location TEXT, remote BOOLEAN, country TEXT, seniority TEXT,
  salary_min NUMERIC, salary_max NUMERIC, salary_currency TEXT,
  description TEXT, tech_stack TEXT[], posted_at TIMESTAMPTZ, discovered_at TIMESTAMPTZ DEFAULT now(),
  status TEXT NOT NULL DEFAULT 'discovered', match_score INT, priority_rank INT
);
CREATE INDEX ON jobs (status);
CREATE INDEX ON jobs (priority_rank DESC);

CREATE TABLE resume_versions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), label TEXT, profile_json JSONB NOT NULL,
  keywords_used TEXT[], pdf_path TEXT, ats_score_est INT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE cover_letters (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), body TEXT NOT NULL, model TEXT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE applications (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id) UNIQUE,
  resume_version_id UUID REFERENCES resume_versions(id),
  cover_letter_id UUID REFERENCES cover_letters(id),
  ats_type TEXT, status TEXT NOT NULL DEFAULT 'pending',
  needs_human BOOLEAN DEFAULT false, human_reason TEXT, attempt_count INT DEFAULT 0,
  submitted_at TIMESTAMPTZ, confirmation_ref TEXT, screenshot_path TEXT, error TEXT,
  created_at TIMESTAMPTZ DEFAULT now(), updated_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE ai_decisions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id UUID REFERENCES jobs(id), stage TEXT, decision TEXT, score INT, reasons JSONB,
  model TEXT, prompt_hash TEXT, tokens_in INT, tokens_out INT, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE recovery_logs (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  application_id UUID REFERENCES applications(id), problem TEXT, action_taken TEXT,
  outcome TEXT, detail JSONB, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE questions (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  raw_text TEXT NOT NULL, normalized TEXT, embedding VECTOR(768),
  field_type TEXT, created_at TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX ON questions USING ivfflat (embedding vector_cosine_ops);

CREATE TABLE answers (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  question_id UUID REFERENCES questions(id), answer_value TEXT NOT NULL,
  source TEXT, company_id UUID REFERENCES companies(id), confidence NUMERIC,
  times_used INT DEFAULT 0, created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE user_preferences ( id INT PRIMARY KEY DEFAULT 1, prefs JSONB NOT NULL, updated_at TIMESTAMPTZ DEFAULT now() );

CREATE TABLE outreach_contacts (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  email TEXT UNIQUE NOT NULL, email_valid BOOLEAN, company_name TEXT, domain TEXT,
  country_guess TEXT, source_row INT, status TEXT DEFAULT 'new', created_at TIMESTAMPTZ DEFAULT now()
);

CREATE TABLE outreach_sends (
  id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  contact_id UUID REFERENCES outreach_contacts(id) UNIQUE,
  subject TEXT, body TEXT, message_id TEXT, sent_at TIMESTAMPTZ, opened_at TIMESTAMPTZ,
  replied_at TIMESTAMPTZ, bounced BOOLEAN DEFAULT false
);
