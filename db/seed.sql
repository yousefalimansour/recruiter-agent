-- seed.sql — idempotent seed data for the AI Recruitment Agent
--
-- Context: CONTRACT.md §4 (user_preferences JSON) + ../PRoject-Plans/Arch/02-DATA-MODEL.md.
-- Safe to re-run: every INSERT uses ON CONFLICT DO NOTHING against a UNIQUE key
-- (user_preferences.id, companies.domain). Run after schema.sql:
--   psql "$DATABASE_URL" -f db/schema.sql -f db/seed.sql
-- See db/README.md.

-- 1) The single permanent knowledge-base row (id = 1). Values are the exact block from
--    CONTRACT.md §4 / knowlage.md. Consumed by scoring.py and answers.resolve (preferences source).
INSERT INTO user_preferences (id, prefs) VALUES (
  1,
  '{
    "country": "Egypt",
    "preferred_locations": ["USA", "Europe", "Canada", "UAE", "Saudi Arabia"],
    "visa_sponsorship": true,
    "authorized_US": false,
    "authorized_EU": false,
    "authorized_UK": false,
    "relocate": true,
    "employment_type": "Full-time",
    "minimum_salary": "3500 USD",
    "preferred_roles": ["Backend Engineer", "Software Engineer", "Python Developer"]
  }'::jsonb
)
ON CONFLICT (id) DO NOTHING;

-- 2) Sample companies with real public-ATS slugs so /discovery/run has seeds to crawl.
--    ats_type + ats_slug drive the board pull in agent-core/discovery.py.
--    These are illustrative public boards; add/replace freely.
INSERT INTO companies (name, domain, ats_type, ats_slug, careers_url, hq_country) VALUES
  ('Stripe',  'stripe.com',  'greenhouse', 'stripe',  'https://boards.greenhouse.io/stripe',  'United States'),
  ('Airbnb',  'airbnb.com',  'greenhouse', 'airbnb',  'https://boards.greenhouse.io/airbnb',  'United States'),
  ('OpenAI',  'openai.com',  'ashby',      'openai',  'https://jobs.ashbyhq.com/openai',      'United States'),
  ('Netlify', 'netlify.com', 'lever',      'netlify', 'https://jobs.lever.co/netlify',        'United States')
ON CONFLICT (domain) DO NOTHING;
