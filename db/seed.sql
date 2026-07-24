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
    "candidate_name": "Yousef Ali Mansour",
    "country": "Egypt",
    "preferred_locations": ["Remote", "Egypt", "UAE", "Saudi Arabia", "Europe", "Canada", "USA"],
    "visa_sponsorship": true,
    "authorized_US": false,
    "authorized_EU": false,
    "authorized_UK": false,
    "relocate": true,
    "remote_ok": true,
    "employment_type": "Full-time",
    "minimum_salary": "3500 USD",
    "experience": {
      "professional_years": 1,
      "professional_note": "About one year of real professional experience (founded and built NUMU, 2025 to present). For seniority matching, treat this candidate as ENTRY-LEVEL / JUNIOR.",
      "practical_skill_years_equivalent": 3,
      "practical_note": "Hands-on depth is roughly equivalent to 0-3 years based on five substantial shipped projects, but this is portfolio depth, NOT professional employment history, and must never be presented as employment.",
      "max_required_years_accepted": 3
    },
    "target_seniority": ["intern", "entry level", "junior", "graduate", "new grad", "associate"],
    "exclude_seniority": ["senior", "staff", "principal", "lead", "manager", "director", "head of", "architect"],
    "preferred_roles": [
      "Backend Engineer", "Backend Developer", "Software Engineer", "Software Developer",
      "Python Developer", "Python Backend Engineer", "Junior Backend Engineer",
      "Graduate Software Engineer", "API Engineer", "Django Developer",
      "FastAPI Developer", "Full Stack Engineer", "DotNET Backend Developer"
    ],
    "core_stack": ["Python", "FastAPI", "Django", "Django REST Framework", "PostgreSQL", "Redis", "Celery", "SQLAlchemy", "Docker", "AWS"],
    "secondary_stack": ["C#", "ASP.NET Core", "Entity Framework Core", "TypeScript", "React", "Go", "Kafka", "Flink", "SQL Server"],
    "education": "B.Sc. Computer and Information Science, Mansoura University, 2022-2026",
    "certifications": ["AWS Certified Cloud Practitioner"],
    "spoken_languages": ["Arabic (Native)", "English (B2)", "German (A1)"],
    "links": {
      "portfolio": "https://yousefali.duckdns.org",
      "github": "https://github.com/yousefalimansour",
      "linkedin": "https://www.linkedin.com/in/yousefalimansour"
    },
    "hard_rules": [
      "Reject any posting that requires MORE than 3 years of professional experience.",
      "Reject senior, staff, principal, lead, manager, director and architect titles.",
      "Never claim more than about one year of professional employment for this candidate.",
      "Strongly prefer postings that explicitly welcome junior, entry-level, graduate or new-grad candidates.",
      "If a posting requires on-site work in a country where the candidate is not authorized and offers no visa sponsorship, lower location_visa_fit and add a red flag.",
      "Portfolio projects demonstrate skill but must never be counted as years of professional employment."
    ]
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
