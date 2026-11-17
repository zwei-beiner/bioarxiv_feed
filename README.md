# Daily bioRxiv Bioinformatics email (arXiv-style)

Send yourself an **unlimited daily list** of every bioRxiv **Bioinformatics** preprint, separated into **new submissions** (version 1), **revisions** (version 2+) and **related posts in other categories** (approximate keyword matches; bioRxiv does not have arXiv's formal cross-listings).

This package uses only Python's standard library, bioRxiv's public API, and an SMTP mailbox. It includes a GitHub Actions schedule to send email without leaving a computer running.

**NEW: Institution highlighting.** Every newly emailed paper (new submissions, revisions, and related papers) gets a visible gold `★ Cambridge`, `★ MIT`, etc. badge if a matched author affiliation names one or more of **University of Cambridge, University of Oxford, Harvard, MIT, Yale, Princeton, Stanford or Caltech**. All matching institutions are shown, with matching papers counted at the top of the email.

## Get started with GitHub Actions

1. Create a **private GitHub repository** and upload both `biorxiv_digest.py` and `.github/workflows/daily-digest.yml`, preserving the directory structure. (You can also upload this README.) Make sure the default branch includes the workflow.
2. In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add these three secrets:
   - `SMTP_USER`: the Gmail address to send from, e.g., `yourname@gmail.com`.
   - `SMTP_PASSWORD`: a **Gmail App Password** (not your normal Google password). Enable 2-Step Verification first, then visit https://myaccount.google.com/apppasswords. An App Password may not be available on some managed or high-security accounts.
   - `EMAIL_TO`: the address to receive the daily digest (can be the same Gmail address).
3. In repository **Settings → Actions → General → Workflow permissions**, permit read/write access for `GITHUB_TOKEN` (or otherwise allow the workflow's `contents: write` permission). The workflow commits `state.json` so you don't get duplicate emails and can catch up on missed runs. If branch protection blocks workflow pushes, adjust the permissions or run it locally with a persistent `state.json`.
4. Open **Actions → Daily bioRxiv Bioinformatics email → Run workflow** for an initial test.
5. The workflow runs daily at **03:00 UK time** (`Europe/London`: GMT in winter, BST in summer). GitHub Actions automatically adjusts for daylight saving time. Scheduled workflows can start later than their nominal time. When there are no previously unreported papers, it will not send an empty email. Emails contain all matching papers, not just 10.

Google documents Gmail SMTP at `smtp.gmail.com:465` and states that App Passwords require 2-Step Verification. If your mail provider isn't Gmail, edit `SMTP_HOST` and `SMTP_PORT` in the workflow and configure that provider's SMTP credentials.

## Run locally or backfill dates

Requires Python 3.10+ and no dependencies.

Try a dry run first:

```bash
python biorxiv_digest.py --start 2026-11-01 --end 2026-11-01 --dry-run
```

Send an email locally (macOS/Linux; PowerShell uses `$env:NAME = 'value'`):

```bash
export SMTP_USER='yourname@gmail.com'
export SMTP_PASSWORD='your-16-character-app-password'
export EMAIL_TO='yourname@gmail.com'
python biorxiv_digest.py
```

To manually catch up on a date range:

```bash
python biorxiv_digest.py --start 2026-10-29 --end 2026-11-01
```

The first run defaults to **yesterday UTC**. Subsequent runs re-check the previous seven days (plus any gap since the last successful date), and use `state.json` to avoid emailing the same DOI and version twice. Keep the state file across runs. A failed API call or SMTP send stops execution before state is updated. A successful send followed by a failed GitHub commit can cause some duplicate emails, but no deliberate skipping.

## University affiliation highlighting

The script first attempts to read **the full list of author affiliations** from the paper's bioRxiv JATS XML (using the `jatsxml` API field, with the paper's `.full.xml` address as fallback). It looks only inside article metadata; it **does not** search the abstract, references, or body text for institution names. The daily email has visible yellow-gold labels, e.g. `★ Cambridge  MIT` (including more than one affiliation where appropriate). Highlighting is enabled for new submissions, revisions, and related posts, and **does not filter anything out**.

**Important accuracy limits:** The bioRxiv metadata API itself supplies only `author_corresponding_institution`, *not* affiliations for every coauthor. Where JATS XML is missing, not yet posted, blocked, malformed, or unreachable, we fall back to that corresponding-author institution. If it matches, the paper is visibly tagged **"corresponding author only; other affiliations not checked"**. If it does not match, the email displays a `? Full author affiliations unavailable` label rather than silently claiming there is no match. If JATS author-affiliation XML is available, the paper is checked against all affiliation entries, and matching institutions are shown. Incomplete/unstructured affiliations can still cause missed matches.

Matching is conservative to avoid false positives: `Cambridge, MA` or `Oxford, UK` as a location *alone* do not count. University names and well-defined institutional names do. Edit `INSTITUTION_PATTERNS` in `biorxiv_digest.py` to add other universities or hospital/institute aliases.

The script makes extra web requests for JATS XML for **each new paper** (up to 3 concurrent requests) and can take several minutes if the site is slow. To skip these lookups, use `--no-affiliations`, though unverified papers then display the `?` label. Automated runs use full affiliation checks by default.

A sample paper with Harvard and Cambridge coauthors could appear like this in an HTML email:

> **A sample computational genomics paper (v1)**  
> ★ **Cambridge** **Harvard**  
> A. Researcher, B. Investigator | 2026-11-01 | bioinformatics

## Categories and cross-lists

bioRxiv authors pick **one** category for each preprint, so there is no official equivalent to arXiv's cross-lists. The third section searches **Genomics**, **Genetics**, and **Systems Biology** using phrases in `RELATED_TERMS` inside `biorxiv_digest.py`. These are **heuristic matches**; they are neither exhaustive nor officially cross-listed. You can edit `RELATED_CATEGORIES` and `RELATED_TERMS` or skip the section with `--no-related`.

## Important limitations

- A 7-day recheck catches many API-indexing delays, but no finite lookback guarantees recovery of arbitrarily late postings or updates.
- GitHub scheduled actions can be delayed or occasionally dropped. The persisted success date lets a subsequent run catch up; check the Actions tab periodically.
- When a paper is initially posted to another category, but doesn't match your related keywords, it won't be included as Bioinformatics. This is a feature of bioRxiv's category scheme, not an API pagination limit.
- The API was documented as returning **30 papers per page** on the bioRxiv API site when this was written. The script increments by the actual number of records and checks `messages.total` to ensure full pagination. bioRxiv occasionally lists the same paper version twice (counting both in `messages.total`); the script keeps one copy and notes it in the log.
- Affiliation checks are best-effort; author-affiliation JATS XML can be missing or fail to download. A matching corresponding-author institution is still shown, explicitly marked as partial. A paper without a highlighted affiliation may simply lack full metadata.
- `test_affiliations.py` (highlighting and email rendering) and `test_digest.py` (API paging, date windows, saved state, sending and the daily run) are offline tests: they make no network requests, send no email and never touch `state.json`. Run `python -m unittest`.

## Sources

- bioRxiv API help: https://api.biorxiv.org/
- bioRxiv category rules: https://www.biorxiv.org/about-biorxiv
- GitHub Actions scheduled workflows: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax
- Gmail app passwords: https://support.google.com/mail/answer/185833
