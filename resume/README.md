# resume/ — master profile + LOCKED ATS résumé template

This folder is the résumé-rendering half of **Phase 2 / WF3**
(see [`../../PRoject-Plans/Arch/11-PHASE-2-resume-coverletter.md`](../../PRoject-Plans/Arch/11-PHASE-2-resume-coverletter.md)
and [`../CONTRACT.md`](../CONTRACT.md) §6).

## Files

| File | Owner | Purpose |
|------|-------|---------|
| `master_profile.json` | you (human) | Single source of truth. **Only true, verifiable facts.** Placeholders (`<< ... >>`) are filled in with your real data before rendering. |
| `template.html` | locked | Jinja2 single-column, ATS-friendly layout. Maps every profile field. Never edited by the LLM. |
| `template.css` | locked | Fonts, colors, spacing = the "locked design". Print-friendly (A4/Letter). Never edited by the LLM. |

## The flow: profile → render → PDF

```
master_profile.json         (true facts only, in git)
        │
        ▼   Gemini (agent-core/app/tailoring.py) reorders skills/projects,
        │   rewrites summary, weaves TRUTHFUL JD keywords — schema-locked output
        │   that matches master_profile.json exactly.
tailored_profile.json        (same schema, same facts, different ordering/phrasing)
        │
        ▼   VALIDATION GATE (see below) — deterministic, blocks fabrication
        │
        ▼   POST /render  ->  playwright-svc renders template.html + template.css
        │                     with the profile and calls Playwright page.pdf()
tailored_resume.pdf          (identical design, ATS-optimized content)
        │
        ▼   agent-core stores it in `resume_versions`
            (profile_json, pdf_path, keywords_used, ats_score_est, label)
```

### Rendering contract

`playwright-svc` exposes `POST /render` (CONTRACT §2):

```
POST /render
{ "profile": { ...master_profile shape... }, "label": "backend_v1" }
-> { "pdf_path": "/data/resumes/<label>.pdf" }
```

`playwright-svc/app/render.py` is expected to:

1. Load `resume/template.html` and `resume/template.css` (Jinja2 environment).
2. Render the template with `profile=<the posted profile>`.
3. Inline or attach `template.css` (e.g. `page.set_content(html)` after injecting
   the stylesheet, or set a base URL to this folder so the relative
   `template.css` resolves), then call `page.pdf(format="A4",
   print_background=True)`.

Because the template + CSS own **all** design and the input is a plain data
object, the render is deterministic: **same profile in → same pixels out**
(Phase 2 acceptance criterion: design diff = 0).

## Why design can never be fabricated or drifted

- **Design lives in `template.html` / `template.css`, not in the profile.**
  The LLM only ever produces a *data* object (the profile). It cannot touch
  fonts, colors, or layout because those are not fields it emits.
- **The `design` block is validated byte-identical.** The profile carries a
  small `design` object (`template`, `font`, `accent`). Per CONTRACT §6 rule 1,
  `tailoring.py` asserts the tailored `design` block is byte-identical to the
  master before rendering — any drift is rejected.

## The validation gate (enforces "never fabricate")

After Gemini returns the tailored profile and **before** anything is rendered or
stored, `agent-core/app/tailoring.py` runs a deterministic check
(CONTRACT §6 rule 1 / plan §3):

- `set(tailored.skills) ⊆ set(master.skills)` — no new languages / frameworks / tools.
- Employers, titles, and dates in `experience` are **unchanged** from the master.
- The `design` block is **byte-identical** to the master.
- (Anti-stuffing) a missing keyword may appear in at most the skills block + one
  bullet that genuinely supports it; unsupported keywords stay in `missing_skills`,
  surfaced rather than faked.

On violation → discard, **retry once** with a stricter prompt → if it still
fails, **escalate** (raise / human review). This makes "never fabricate" an
enforced invariant, not a polite request in the prompt.

## Editing `master_profile.json`

- Replace every `<< ... >>` placeholder with your **real** data.
- Add or remove list items freely — the template loops over whatever is present
  and omits empty sections.
- Keep the field *shape* identical (keys, nesting) so the schema-locked LLM
  output and the validation gate keep matching.
- Do **not** put anything you cannot back up in an interview. The whole pipeline
  is built to never say something that isn't in this file.

## Field reference (shape)

`identity{name, title, email, phone, location, links{portfolio, github, linkedin}}`,
`summary`, `skills{languages[], frameworks[], tools[]}`,
`projects[{name, bullets[], tech[], url}]`,
`experience[{role, company, dates, bullets[]}]`,
`education[{degree, institution, dates, details}]`,
`certifications[]`,
`design{template, font, accent}` (**locked**).
