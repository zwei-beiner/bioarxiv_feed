# Daily bioRxiv Bioinformatics & Biophysics email (arXiv-style)

Send yourself an **unlimited daily list** of every bioRxiv **Bioinformatics** and **Biophysics** preprint in one email, each labelled with its category (e.g. `[Biophysics]`) and separated into **new submissions** (version 1), **revisions** (version 2+), **related posts in other categories** (approximate keyword matches; bioRxiv does not have arXiv's formal cross-listings) and **late / previously missed papers** (versions with an earlier posting date that haven't been emailed yet). Papers with a matching institution or department (below) are moved into a **Flagged** section at the top of the email.

This package uses only Python's standard library, bioRxiv's public API, and an SMTP mailbox. It includes a GitHub Actions schedule to send email without leaving a computer running.

**Affiliation highlighting.** Every emailed paper gets a gold `★ Cambridge`, `★ MIT`, etc. badge if an author affiliation names one or more of **University of Cambridge, University of Oxford, Harvard, MIT, Yale, Princeton, Stanford, Caltech, the Broad Institute, the Kempner Institute, ETH Zurich, EMBL (including EMBL-EBI), the Max Planck institutes, the Weizmann Institute, the Wellcome Sanger Institute, the MRC Laboratory of Molecular Biology, the Francis Crick Institute, Google DeepMind or Isomorphic Labs**, and a blue `◆ Statistics`-style badge if an author's department is in **Mathematics, Statistics, Computer Science or Physics**. All matches are shown, and matching papers are counted and listed first.

## Get started with GitHub Actions

1. Create a **private GitHub repository** and upload both `biorxiv_digest.py` and `.github/workflows/daily-digest.yml`, preserving the directory structure. (You can also upload this README, the `test_*.py` files and `.github/workflows/tests.yml`.) Make sure the default branch includes the workflow.
2. In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add these three secrets:
   - `SMTP_USER`: the Gmail address to send from, e.g., `yourname@gmail.com`.
   - `SMTP_PASSWORD`: a **Gmail App Password** (not your normal Google password). Enable 2-Step Verification first, then visit https://myaccount.google.com/apppasswords. An App Password may not be available on some managed or high-security accounts.
   - `EMAIL_TO`: the address to receive the daily digest (can be the same Gmail address). Separate several addresses with commas.
3. In repository **Settings → Actions → General → Workflow permissions**, permit read/write access for `GITHUB_TOKEN` (or otherwise allow the workflow's `contents: write` permission). The workflow commits `state.json` so you don't get duplicate emails and can catch up on missed runs. If branch protection blocks workflow pushes, adjust the permissions or run it locally with a persistent `state.json`.
4. Open **Actions → bioRxiv Bioinformatics — one daily email at 5 PM UK → Run workflow** for an initial test. This sends a real email and records its papers as sent.
5. The workflow runs daily at **17:00 UK time** (`Europe/London`: GMT in winter, BST in summer). GitHub Actions automatically adjusts for daylight saving time. Scheduled workflows often start late, sometimes by several hours; a run that starts after midnight dates its email the next day. When there are no previously unreported papers, it still sends a short **"No new papers"** email, so you can tell the check ran. Emails contain all matching papers, not just 10.

Google documents Gmail SMTP at `smtp.gmail.com:465` and states that App Passwords require 2-Step Verification. If your mail provider isn't Gmail, edit `SMTP_HOST` and `SMTP_PORT` in the workflow (port 465 uses SSL; any other port uses STARTTLS) and configure that provider's SMTP credentials.

## Run locally or backfill dates

Requires Python 3.10+ and no dependencies.

Try a dry run first. It prints the email instead of sending it and doesn't change `state.json`; `--no-affiliations` skips the per-paper XML downloads so it finishes quickly:

```bash
python biorxiv_digest.py --dry-run --no-affiliations
```

Send an email locally (macOS/Linux; PowerShell uses `$env:NAME = 'value'`):

```bash
export SMTP_USER='yourname@gmail.com'
export SMTP_PASSWORD='your-16-character-app-password'
export EMAIL_TO='yourname@gmail.com'
python biorxiv_digest.py
```

A local run that sends email updates your local `state.json`. Commit and push it, or the next GitHub run will email the same papers again.

To check from an earlier posting date through today:

```bash
python biorxiv_digest.py --start 2026-10-29
```

If that date is earlier than when monitoring began, later Sunday runs cover the extra dates too.

The first run checks only today's posting date. After that, each run rechecks the last **14 days** of posting dates (further back if the last successful run was longer ago), and every **Sunday** run rescans all posting dates since monitoring began, in weekly chunks. `state.json` records every DOI and version already emailed, so nothing is sent twice. Keep the state file across runs. A failed API call or SMTP send stops execution before state is updated. A successful send followed by a failed GitHub commit can cause some duplicate emails, but no deliberate skipping.

## Affiliation highlighting

The script reads **the full list of author affiliations** that bioRxiv registers with Crossref for each preprint. If Crossref has none (some older preprints, or ones not registered yet), it falls back to the paper's bioRxiv JATS XML (the `jatsxml` API field), where it looks only inside article metadata; it **does not** search the abstract, references, body text or reviewer reports for institution names. HTML emails show one badge per match, e.g. `★ Cambridge` `★ MIT` `◆ Statistics`; the plain-text version lists them as `★ Matching institutions: Cambridge, MIT` and `◆ Matching departments: Statistics`. Matching papers from every section move into the **Flagged** section at the top of the email; **nothing is filtered out**.

**Important accuracy limits:** The bioRxiv metadata API itself supplies only `author_corresponding_institution`, *not* affiliations for every coauthor. Where neither Crossref nor the JATS XML has affiliations, or neither can be reached, we fall back to that corresponding-author institution. If it matches, the paper is visibly marked **"Only corresponding-author affiliation checked"**. If it does not match, the email shows **"Full author affiliations unavailable"** (counted with a `?` at the top) rather than silently claiming there is no match. If JATS author-affiliation XML is available, the paper is checked against all affiliation entries, and matching institutions are shown. Incomplete/unstructured affiliations can still cause missed matches.

Matching is conservative to avoid false positives: `Cambridge, MA` or `Oxford, UK` as a location *alone* do not count. University names and well-defined institutional names do; MIT also counts as the upper-case acronym `MIT`, but not inside the Broad's own name ("Broad Institute of MIT and Harvard"), which earns `★ Broad Institute` instead. Departments come from phrases such as "Department of Statistics", "School of Computer Science" or "Computer Science Department", and from departments tagged as such in the XML. Edit `INSTITUTIONS` and `DEPARTMENTS` in `biorxiv_digest.py` to change what is matched.

The script makes one Crossref request for **each emailed paper**, one at a time and at most five a second (Crossref's limits for clients without an API key), so 100 papers take under a minute. bioRxiv rate-limits its XML heavily, which is why it is only the fallback. Lookups stop after 15 minutes so that an outage can't hold up the email; any papers left are checked against the corresponding author only. To skip lookups entirely, use `--no-affiliations`; the email then shows no badges or affiliation notes at all. Automated runs use full affiliation checks by default.

A sample paper with Harvard and Cambridge coauthors could appear like this in an HTML email:

> `Bioinformatics` **A sample computational genomics paper** (v1)  
> A. Researcher, B. Investigator · 2026-11-01  
> ★ Cambridge ★ Harvard ◆ Statistics  
> **Abstract:** …

## Categories and cross-lists

Every paper in the categories listed in `CATEGORIES` (Bioinformatics and Biophysics) is emailed. To follow another category, add its bioRxiv name there with underscores for spaces (e.g. `cell_biology`). Its papers since monitoring began haven't been emailed yet, so the next runs will send them as catch-up.

bioRxiv authors pick **one** category for each preprint, so there is no official equivalent to arXiv's cross-lists. The related section searches **Genomics**, **Genetics**, and **Systems Biology** using phrases in `RELATED_WORDS` inside `biorxiv_digest.py`. These are **heuristic matches**; they are neither exhaustive nor officially cross-listed. You can edit `RELATED` (the categories) and `RELATED_WORDS`, or set `RELATED = ()` to stop searching other categories.

## Important limitations

- Weekday runs recheck 14 days and Sunday runs rescan everything since monitoring began, so papers that bioRxiv indexes late are still emailed, under "Late / previously missed papers". Posting dates before monitoring began are only checked if you backfill with `--start`.
- GitHub scheduled actions can be delayed (often by hours) or occasionally dropped. The persisted success date lets a subsequent run catch up; check the Actions tab periodically.
- A paper posted to any other category is only included if that category is in `RELATED` and the paper matches your related keywords. This is a feature of bioRxiv's category scheme, not an API pagination limit.
- The API was documented as returning **30 papers per page** on the bioRxiv API site when this was written. The script increments by the actual number of records and checks `messages.total` to ensure full pagination. bioRxiv occasionally lists the same paper version twice (counting both in `messages.total`); the script keeps one copy and notes it in the log.
- Affiliation checks are best-effort; Crossref and the JATS XML can both lack affiliations or fail to respond. A matching corresponding-author institution is still shown, explicitly marked as partial. A paper without a highlighted affiliation may simply lack full metadata.
- `test_affiliations.py` (highlighting and email rendering) and `test_digest.py` (API paging, date windows, saved state, sending and the daily run) are offline tests: they make no network requests, send no email and never touch `state.json`. Run `python -m unittest`. `.github/workflows/tests.yml` also runs them on Python 3.10 and 3.12 whenever you push.

## Sources

- bioRxiv API help: https://api.biorxiv.org/
- bioRxiv category rules: https://www.biorxiv.org/about-biorxiv
- GitHub Actions scheduled workflows: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax
- Gmail app passwords: https://support.google.com/mail/answer/185833
