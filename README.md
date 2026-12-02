# Soil Test Opportunity Desk

A public register of international engineering consultancy opportunities for Soil Test. The collector queries procurement sources and updates a static, filterable dashboard. The default branch schedules GitHub Actions for 06:17 Nepal time, with backup slots at 07:38 and 09:06. A scheduled run skips collection when the default branch already has a completed run for that Nepal calendar day. GitHub may delay scheduled events, so the dashboard flags older results and shows the actual collection time. Use **Run workflow** to request an immediate refresh. The refreshed data is saved in `site/data`.

[Read the latest morning brief](site/data/morning-brief.md) · [Download the opportunity register](site/data/opportunities.csv) · [Check the coverage log](site/data/coverage.csv)

## Run locally

```sh
python -m pip install -r requirements.txt
python -m unittest -v
python collect.py
python -m http.server 8080 --directory site
```

Open http://localhost:8080. The site displays a dated snapshot. The CSV contains the full public register and the JSON includes source coverage, changes and 30 run summaries.

## Deploy to GitHub Pages

Use a public repository in a GitHub organization with no organization-wide Pages custom domain. Set Pages' publishing source to GitHub Actions and allow Actions to write to the default branch. Push this branch's code to the new repository's default branch. Run **Check procurement sources** manually to confirm the initial deployment. The workflow archives public data on the default branch and publishes the dashboard from the organization repository. The original repository runs the collector with Pages publication disabled.

## Operate the desk

- Add an official listing or portal to `config/sources.json` with a stable source ID, market, languages, exact URL and access method. Add a country to the same file and check the official World Bank country label before relying on the API query.
- Review automated candidates against the buyer or designated donor publication. Save a stable record ID, project ID, package reference, dated evidence, local deadline with its UTC offset, latest amendment check and any TOR and eligibility citations in `config/research.json`. Retain the record ID when a package progresses from plan to notice.
- Successful checks mean a feed, API response or first page could be parsed. Interactive portals and discovery entry points have their own audit status. Read failed or blocked rows for the latest attempt and the last successful check.
- Scheduled checks detect changes to accessible evidence, and elapsed deadlines automatically leave Open. Bhutan e-GP notices can be marked open automatically when the original page confirms an international firm selection, permits foreign association, and supplies an active bidding timeframe. Ambiguous or amended Bhutan notices require review. Basic multilingual screening has partial keyword coverage and does not translate documents or run OCR. The generic listing reader does not handle login, JavaScript filters, every pagination system or attachments labeled only as downloads.
- Published World Bank consulting award and cancellation notices update a tracked record only when the notice is newer and the country, project ID and package reference all match. The register keeps the outcome and its official evidence in Archive.
- Reviewed World Bank records with a project ID and package reference get an exact-reference index check on each run. Opportunity details show the latest successful check. A linked EOI for a planned package or a later EOI for a currently open package is flagged for review.
- A newly found World Bank firm EOI can leave the review queue when the original notice wording confirms the indexed date, time and explicit time zone, and an exact-reference search returns a single matching official notice with the same text. The opportunity still shows whether its nationality, participation route and TOR have been verified.
- AIIB coverage reads the public catalogue behind the listing and screens the last 120 days of REOIs in the configured countries. The coverage log links to the data file and reports missing or inconsistent closing dates and entries without a sector match. Catalogue matches go to the review queue for document and eligibility checks.
- Pakistan Railways checks the first four buyer listing pages and compares the newest listing dates for tracked package references. Use the official REOI and its latest corrigendum to establish the buyer's closing time, eligibility and TOR access.
- Kiambu County coverage opens public EOI PDFs, matches them by package reference and reports specialist scope and registration conditions. The review queue retains packages whose foreign participation route needs confirmation.
- For tracked AIIB projects, each run records the procurement documents linked on the parent page. Changes in those links appear in the change log. A document link still needs a package-level review before changing an opportunity status.
- Laos ministry procurement checks stream the large ongoing listing, discard its inline images and screen dated consultancy cards. Candidates remain in the review queue until officials' attachments establish scope, eligibility and the closing time.
- Use the linked private GitHub issue tracker for watch items. Search the reference first. Assign a reviewer in GitHub and put the next review date and internal notes in the private issue. Parent-project links list all matching package IDs from subsequent runs.

The data file includes public procurement facts and source links. Team notes and membership are managed in the private repository.
