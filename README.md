# Scholarship Agent

This is a small weekly scholarship collector. It reads scholarship listing pages, extracts open scholarships you may be able to apply to, scores them against your profile, writes `data/scholarships.csv`, and can sync the same rows into a Google Sheet.

The configured sources are:

- https://scholarshipamerica.org/students/browse-scholarships/
- https://bigfuture.collegeboard.org/scholarship-search
- https://www.scholarships.com/

College Board BigFuture is collected through College Board's public scholarship search API using the profile search terms in `config/sources.yml`.

## What It Tracks

- Scholarship name
- Source website
- Open/closed/coming soon status when available
- Award amount
- Deadline
- Eligible institution types
- State or territory
- Fit score and fit reasons
- Summary
- Application/info URL
- First seen and last seen timestamps

## Quick Start

```bash
cd scholarship-agent
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python scholarship_agent.py
```

Open the generated file:

```bash
open data/scholarships.csv
```

## Personalize Your Matches

Edit `config/profile.yml`.

Example:

```yaml
student:
  states:
    - California
    - National
  institutions:
    - Four-Year University
  keywords:
    - computer science
    - first generation
    - women
    - community service

filters:
  include_closed: false
  minimum_fit_score: 20
```

The default is `include_closed: false`, so the CSV and Google Sheet only keep scholarships that are still open or have a deadline today or later.

## Add More Websites

Edit `config/sources.yml`.

Use `parser: scholarship_america` for Scholarship America's browse page, `parser: scholarships_com` for Scholarships.com featured listings, `parser: bigfuture` for the College Board BigFuture search page, and `parser: generic` for other scholarship listing pages.

```yaml
sources:
  - name: Scholarship America
    url: https://scholarshipamerica.org/students/browse-scholarships/
    parser: scholarship_america

  - name: Scholarships.com
    url: https://www.scholarships.com/
    parser: scholarships_com

  - name: Local Foundation
    url: https://example.org/scholarships
    parser: generic
```

## Sync To Google Sheets

1. Create a Google Cloud service account.
2. Enable the Google Sheets API.
3. Create or open a Google Sheet.
4. Share the Sheet with the service account email as an editor.
5. Set these environment variables:

```bash
export GOOGLE_SHEET_ID="your-sheet-id-from-the-url"
export GOOGLE_APPLICATION_CREDENTIALS="/absolute/path/to/service-account.json"
python scholarship_agent.py --sync-google-sheet
```

For GitHub Actions, save these repository secrets instead:

- `GOOGLE_SHEET_ID`
- `GOOGLE_SERVICE_ACCOUNT_JSON`

`GOOGLE_SERVICE_ACCOUNT_JSON` should contain the full service account JSON.

## Run Every Week

### Option A: GitHub Actions

Copy this folder into a GitHub repository. The workflow in `.github/workflows/scholarship-agent.yml` runs every Monday at 16:00 UTC and can also be started manually from the Actions tab.

### Option B: Local Cron

Run `crontab -e` and add:

```cron
0 9 * * 1 cd /absolute/path/to/scholarship-agent && . .venv/bin/activate && python scholarship_agent.py --sync-google-sheet
```

That runs every Monday at 9:00 AM on your computer, as long as it is awake.

## Notes

Some scholarship sites change layout or block automated access. When that happens, add a source-specific parser for that site in `scholarship_agent.py`. The CSV output still works even if Google Sheets credentials are not configured.
