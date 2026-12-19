# Daily bioRxiv & arXiv emails: bioinformatics, biophysics and protein AI

Send yourself an **unlimited daily list** of every bioRxiv **Bioinformatics** and **Biophysics** preprint in one email a day. The email has three sections: **Flagged** (papers with a matching institution or department, below), **AI methods** (papers naming an AI method) and **Other papers**. Each paper is labelled with its category and what kind of paper it is, e.g. `[Biophysics · revision]`: **new** (version 1), **revision** (version 2+), **related** (a keyword match from another category; bioRxiv does not have arXiv's formal cross-listings) or **late** (posted before the previous email but not emailed yet). Within each section new papers come first, then revisions, related and late ones. Everything posted since the previous email counts as new, even if it's a day or two old by the time it arrives. Under each paper's authors are their affiliations, numbered as on a paper's title page.

A second email, sent right after the bioRxiv one, lists **arXiv** papers: every paper in **q-bio.BM** (Biomolecules) and **q-bio.QM** (Quantitative Methods), including papers cross-listed there, and papers from **cs.LG, cs.AI, stat.ML, physics.chem-ph, physics.bio-ph, q-bio.GN and q-bio.MN** whose title or abstract is about proteins, other biomolecules or bioinformatics. Much of the machine-learning work on proteins is posted only in those machine-learning categories. It has the same three sections, and each paper is labelled with its categories and, following arXiv's own listings, its kind: **new**, **cross-list**, **replacement**, **related** (a keyword match) or **late**, e.g. `[arXiv cs.LG, q-bio.BM · cross-list]`.

This package uses Python's standard library (plus, optionally, `pypdf` for arXiv PDFs), bioRxiv's public API, arXiv's OAI-PMH interface and an SMTP mailbox. It includes a GitHub Actions schedule to send email without leaving a computer running.

**Affiliation highlighting.** Every emailed paper gets a gold `★ Cambridge`, `★ MIT`, etc. badge if an author affiliation names one or more of **University of Cambridge, University of Oxford, Harvard, MIT, Yale, Princeton, Stanford, Caltech, the Broad Institute, the Kempner Institute, ETH Zurich, EMBL (including EMBL-EBI), the Max Planck institutes, the Weizmann Institute, the Wellcome Sanger Institute, the MRC Laboratory of Molecular Biology, the Francis Crick Institute, Google DeepMind, Isomorphic Labs, Microsoft Research, the Arc Institute, the Institute for Protein Design or the Flatiron Institute**, and a blue `◆ Statistics`-style badge if an author's department is in **Mathematics, Statistics, Computer Science or Physics**. All matches are shown, and matching papers are counted and listed first. Most arXiv authors work in those departments, so a department alone doesn't move an arXiv paper into the Flagged section; it still gets the badge.

**AI methods.** A green `▲ Language model`-style badge marks every paper whose title or abstract names an AI method: **language models, diffusion or flow models, structure predictors such as AlphaFold, graph or equivariant networks, or machine learning generally**. In each email these papers are listed together in an **AI methods** section after the Flagged one, each still labelled with its category; a paper that is also flagged stays in the Flagged section. Edit `AI_METHODS` in `biorxiv_digest.py` to change which methods count.

## Get started with GitHub Actions

1. Create a **private GitHub repository** and upload both `biorxiv_digest.py` and `.github/workflows/daily-digest.yml`, preserving the directory structure. (You can also upload this README, the `test_*.py` files and `.github/workflows/tests.yml`.) Make sure the default branch includes the workflow.
2. In your GitHub repository, open **Settings → Secrets and variables → Actions → New repository secret** and add these three secrets:
   - `SMTP_USER`: the Gmail address to send from, e.g., `yourname@gmail.com`.
   - `SMTP_PASSWORD`: a **Gmail App Password** (not your normal Google password). Enable 2-Step Verification first, then visit https://myaccount.google.com/apppasswords. An App Password may not be available on some managed or high-security accounts.
   - `EMAIL_TO`: the address to receive the daily digest (can be the same Gmail address). Separate several addresses with commas.
3. In repository **Settings → Actions → General → Workflow permissions**, permit read/write access for `GITHUB_TOKEN` (or otherwise allow the workflow's `contents: write` permission). The workflow commits `state.json` so you don't get duplicate emails and can catch up on missed runs. If branch protection blocks workflow pushes, adjust the permissions or run it locally with a persistent `state.json`.
4. Open **Actions → bioRxiv & arXiv — two daily emails at 5 PM UK → Run workflow** for an initial test. This sends the two real emails and records their papers as sent.
5. Set up the daily start at **17:00 UK time** (below). GitHub's own schedule started runs 4 to 20 hours late in December 2026, sometimes in the hour when arXiv's server doesn't answer, so the workflow is instead started by a free cron service through GitHub's API, which begins a run at once. If a run does start late, a run that starts after midnight dates its email the next day, and papers posted since the previous email still count as new. When there are no previously unreported papers, it still sends a short **"No new papers"** email, so you can tell the check ran. Emails contain all matching papers, not just 10.

Google documents Gmail SMTP at `smtp.gmail.com:465` and states that App Passwords require 2-Step Verification. If your mail provider isn't Gmail, edit `SMTP_HOST` and `SMTP_PORT` in the workflow (port 465 uses SSL; any other port uses STARTTLS) and configure that provider's SMTP credentials.

## Run locally or backfill dates

Requires Python 3.10+. One optional package, `pypdf`, lets the script read affiliations from arXiv PDFs (`python -m pip install pypdf`); the GitHub workflows install it, and without it the script works the same except for that fallback.

Try a dry run first. It prints both emails instead of sending them and doesn't change `state.json`; `--no-affiliations` skips the per-paper affiliation lookups so it finishes quickly:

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

If that date is earlier than when monitoring began, later Sunday runs cover the extra dates too. arXiv is checked from that date as well.

The first run checks only today's posting date. After that, each run rechecks the last **14 days** of posting dates (further back if the last successful run was longer ago), and every **Sunday** run rescans all posting dates since monitoring began, in weekly chunks. `state.json` records every DOI and version already emailed, so nothing is sent twice. Keep the state file across runs. A failed API call or SMTP send stops execution before state is updated. Each of the two emails is recorded as soon as it's sent, so if the arXiv one fails after the bioRxiv one went out, the next run sends only the arXiv one. A successful send followed by a failed GitHub commit can cause some duplicate emails, but no deliberate skipping.

bioRxiv's API and Crossref can list a paper days before bioRxiv's website shows it; until then, its link leads to an empty page at `biorxiv.org/node/`. bioRxiv puts papers on its website one by one: on 27 November 2026, a paper its API dated the 26th was live while one dated the 25th still wasn't. So before each email the script opens the link of every bioRxiv paper about to be emailed, and puts the ones the website doesn't show yet in the queue (below). bioRxiv's website turns away many requests from GitHub's servers (about two in three, in bursts), so each paper gets one try a round, 3 seconds apart, and the rounds repeat, at most 10 of them, until every paper is answered; a paper still unanswered joins the queue too. Since about 4 December 2026, bioRxiv's website has answered every automated request, from GitHub and elsewhere, with a Cloudflare challenge (HTTP 403, "Just a moment..."); the check then stops at its first request. A paper whose link couldn't be checked waits in the queue until **3 days after posting** (`BIORXIV_WAIT_DAYS`; 0 sends such papers at once), so that you can open it when the email arrives: in the runs where the check still worked, nearly every paper could be opened by then (on 2 and 3 December, all 152). It isn't a guarantee, since bioRxiv promises nothing, and revisions were the slowest to appear. A new submission can go sooner: bioRxiv's RSS feed for each subject (`connect.biorxiv.org/biorxiv_xml.php?subject=bioinformatics`, say) still answers scripts, and a paper it lists goes out at the next run. Each feed holds only the 30 newest new submissions in its subject, a day or two of them, and no revisions, so the papers it doesn't list wait the 3 days. Whether the feeds list only papers whose pages already work can't be checked by script, since that needs the website: any bioRxiv paper in an email that was posted less than 3 days before it came through a feed, so if one of those links doesn't work, the feeds aren't a reliable sign. If the website ever answers again, each paper goes out as soon as its link opens. bioRxiv's API and Crossref aren't affected by the block, so the papers and their affiliations and flags still come through (Crossref had affiliations for 56 of the 57 bioRxiv papers in the 5 December email); the block only stops the link check and the bioRxiv XML fallback for affiliations.

**The queue.** A paper whose checks didn't finish waits in the `queue` of `state.json`, with everything needed to email it, and every run checks it again until they do. A paper joins the queue when bioRxiv's website doesn't show it yet, when its link couldn't be checked, it was posted less than 3 days ago and bioRxiv's feeds don't list it, or when its affiliations couldn't be looked up: a server didn't answer (Crossref or arxiv.org busy or offline, or Crossref not yet registering a new paper's DOI), or the run reached its 5-hour limit first. A paper whose sources answered but list no affiliations doesn't wait, since waiting wouldn't change that. Each email's header says how many of its papers are in the queue and why, and a queued paper counts as new when it's finally emailed, however old it is. While arXiv can't be checked, its queued papers wait for its next successful check. No paper waits more than **7 days** in the queue (`QUEUE_MAX_DAYS`), counted from when it joined: after that it goes out with what there is, marked either "Waited 7 days in the queue; bioRxiv's website never confirmed this link works" or with the usual "Only corresponding-author affiliation checked" or "Full author affiliations unavailable". Normally papers leave within one to three days; the limit is only a safety net, for a paper whose DOI Crossref never registers, say. The one exception is arXiv papers while arXiv itself can't be checked, since they can't be emailed until it can. To drop a paper from the queue sooner, delete its entry from `state.json`.

arXiv keeps its own dates in `state.json`, by the day arXiv announced each paper. Its first check covers today, and each later check the last **7 days** (further back if its last successful check was longer ago). There is no Sunday rescan for arXiv, which would mean thousands of machine-learning papers a week; arXiv's OAI-PMH interface re-dates any record that changes, so the week's overlap is enough. If arXiv doesn't answer for one of the categories (as for cs.AI on 17 December 2026), that category is skipped, the others are still checked and their papers emailed, and the arXiv email names the skipped category. When arXiv's server doesn't answer at all (as for about an hour from 21:00 UTC on 17 and 18 December 2026, while arXiv prepares its evening announcement), the categories left aren't tried either, since each would only time out, and each request gets two tries rather than four, so such a day costs a few minutes of GitHub time rather than over an hour; arXiv's dates then stay put, so the next run checks the skipped category from before this one, without repeating papers already sent. Only if arXiv can't be checked at all does the arXiv email say **"arXiv check FAILED"** instead of listing papers; the bioRxiv email goes out as usual, and the next run catches up on arXiv's papers. arXiv announces new papers on weekday evenings US time (Sunday to Thursday), so Saturday and Sunday emails have no new arXiv papers.

## Affiliation highlighting

The script reads **the full list of author affiliations** that bioRxiv registers with Crossref for each preprint. If Crossref has none (some older preprints, or ones not registered yet), it falls back to the paper's bioRxiv JATS XML (the `jatsxml` API field), where it looks only inside article metadata; it **does not** search the abstract, references, body text or reviewer reports for institution names. HTML emails show one badge per match, e.g. `★ Cambridge` `★ MIT` `◆ Statistics`; the plain-text version lists them as `★ Matching institutions: Cambridge, MIT` and `◆ Matching departments: Statistics`. Matching papers from every section move into the **Flagged** section at the top of the email; **nothing is filtered out**.

**Important accuracy limits:** The bioRxiv metadata API itself supplies only `author_corresponding_institution`, *not* affiliations for every coauthor. Where neither Crossref nor the JATS XML has affiliations, we fall back to that corresponding-author institution (a paper whose sources couldn't be reached waits in the queue instead). If it matches, the paper is visibly marked **"Only corresponding-author affiliation checked"**. If it does not match, the email shows **"Full author affiliations unavailable"** (counted with a `?` at the top) rather than silently claiming there is no match. If JATS author-affiliation XML is available, the paper is checked against all affiliation entries, and matching institutions are shown. Incomplete/unstructured affiliations can still cause missed matches.

**arXiv** registers no affiliations with Crossref and names no corresponding institution, so for an arXiv paper the script reads the author list at the top of its **HTML version** on arxiv.org (`https://arxiv.org/html/<id>v<version>`), never the abstract or the paper itself. Most new arXiv papers have an HTML version: of 20 relevant papers announced on 23 November 2026, 17 had one, and all but one of those listed affiliations in it. For a paper without an HTML version (arXiv makes them only from LaTeX, so a paper written in Word has none) or whose author list gives only names and email addresses, the script reads the first page of its **PDF** instead, with `pypdf`: only the title block before the abstract or introduction, plus footnote lines there that name affiliations, so institutions mentioned in the paper's text don't count. arXiv 2612.06250, from Kazan, was the case that showed this was needed. Only a paper whose PDF yields no affiliations either (or when `pypdf` isn't installed) shows **"Full author affiliations unavailable"**.

Matching is conservative to avoid false positives: `Cambridge, MA` or `Oxford, UK` as a location *alone* do not count. University names and well-defined institutional names do; MIT also counts as the upper-case acronym `MIT`, but not inside the Broad's own name ("Broad Institute of MIT and Harvard"), which earns `★ Broad Institute` instead. Departments come from phrases such as "Department of Statistics", "School of Computer Science" or "Computer Science Department", and from departments tagged as such in the XML. Edit `INSTITUTIONS` and `DEPARTMENTS` in `biorxiv_digest.py` to change what is matched.

The script makes one Crossref request for **each emailed bioRxiv paper**, one at a time and at most five a second (Crossref's limits for clients without an API key), so 100 papers take under a minute. bioRxiv rate-limits its XML heavily, which is why it is only the fallback. arXiv papers are looked up after bioRxiv's, 15 seconds apart as arxiv.org's `robots.txt` asks, so a typical weekday's 25 take about six minutes. The lookups and link checks have no time limits of their own, so every emailed paper is looked up: a big day just takes longer (200 arXiv papers take about 50 minutes). Only the run as a whole stops checking after **5 hours** (`RUN_BUDGET_SECONDS`), an hour before GitHub would stop the job and lose its email. The emails then go out with what was checked, the papers not looked up by then wait in the queue for the next run, arXiv is skipped if the run hadn't reached it (the next run catches up), and both emails say the run hit its limit. Each request also has its own timeout. Until 2 December 2026 the lookups had a 15-minute limit, and on days with many arXiv papers the last ones went unchecked. To skip lookups entirely, use `--no-affiliations`; the email then shows no affiliation badges or notes at all. Automated runs use full affiliation checks by default.

**Author affiliations** are shown under each paper's authors, numbered in order of first mention, as on a title page. They come from the same sources as the highlighting: for bioRxiv, Crossref lists each author with their own affiliations (as does bioRxiv's XML, through its links between authors and affiliations). For arXiv, about 6 in 10 HTML versions mark up each author's affiliation, and they're matched when every author has their own; for the rest, and for papers read from their PDF, which author is at which affiliation can't be read reliably, so the affiliations are listed as printed (usually with the paper's own numbers), under "Affiliations, not matched to authors". A paper with only its corresponding author's institution shows that instead.

A sample paper with Harvard and Cambridge coauthors could appear like this in an HTML email:

> `Bioinformatics · new` **A sample computational genomics paper** (v1)  
> Ada Researcher¹˒², Ben Investigator² · 2026-11-01  
> ¹ Department of Statistics, University of Cambridge  
> ² Harvard Medical School  
> ★ Cambridge ★ Harvard ◆ Statistics  
> **Abstract:** …

## Daily start at 17:00 (cron-job.org)

1. **A GitHub token that can only start this workflow.** GitHub → your profile picture → **Settings → Developer settings → Personal access tokens → Fine-grained tokens → Generate new token**. Name it e.g. `cron-job.org bioarxiv_feed`; choose an expiry (GitHub emails you before it expires, and the emails stop until it's renewed); **Repository access: Only select repositories → bioarxiv_feed**; **Permissions → Repository permissions → Actions: Read and write** (leave everything else at "No access"). Copy the token; GitHub shows it only once.
2. **The cron job.** At https://cron-job.org, create a free account, then **Create cronjob**:
   - **URL:** `https://api.github.com/repos/<you>/bioarxiv_feed/actions/workflows/daily-digest.yml/dispatches`
   - **Schedule:** every day at **17:00**, time zone **Europe/London**
   - **Advanced → Request method:** `POST`; **Headers:** `Authorization: Bearer <the token>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`; **Request body:** `{"ref":"main"}`
   - Save, then use **Test run**: GitHub answers **204** and a run appears in the Actions tab (it sends that day's emails).

Anyone with the token can start this workflow and nothing else; to revoke it, delete it under Fine-grained tokens.

## Categories and cross-lists

Every paper in the categories listed in `CATEGORIES` (Bioinformatics and Biophysics) is emailed. To follow another category, add its bioRxiv name there with underscores for spaces (e.g. `cell_biology`). Its papers since monitoring began haven't been emailed yet, so the next runs will send them as catch-up.

bioRxiv authors pick **one** category for each preprint, so there is no official equivalent to arXiv's cross-lists. The papers tagged **related** come from **Genomics**, **Genetics**, and **Systems Biology**, matched using phrases in `RELATED_WORDS` inside `biorxiv_digest.py`. These are **heuristic matches**; they are neither exhaustive nor officially cross-listed. You can edit `RELATED` (the categories) and `RELATED_WORDS`, or set `RELATED = ()` to stop searching other categories.

On arXiv, every paper in `ARXIV_CATEGORIES` (q-bio.BM and q-bio.QM) is emailed, including papers whose primary category is elsewhere but which are officially cross-listed there; those are tagged **cross-list**. Papers in `ARXIV_RELATED` (cs.LG, cs.AI, stat.ML, physics.chem-ph, physics.bio-ph, q-bio.GN and q-bio.MN) are emailed, tagged **related**, when the terms in `ARXIV_WORDS` (proteins, antibodies, enzymes, AlphaFold, docking, genomics, single-cell, DNA and RNA, and so on) show they're about biology: a term in the **title**, or **two different terms**, or **one term three times**, in the abstract. A single passing mention, as in a machine-learning paper listing proteins among its applications, isn't enough. Over a week in November 2026 this added about 11 papers a day to the 14 a day from q-bio.BM and q-bio.QM. Add an arXiv category to either list by its arXiv name (e.g. `cond-mat.soft`); set both lists to `()` to stop checking arXiv.

## Important limitations

- Weekday runs recheck 14 days and Sunday runs rescan everything since monitoring began, so papers that bioRxiv indexes late are still emailed, under "Late / previously missed papers". Posting dates before monitoring began are only checked if you backfill with `--start`.
- If the cron service misses a day, nothing is lost: the persisted success date lets the next run catch up. Check the Actions tab, or cron-job.org's history, now and then.
- A paper posted to any other category is only included if that category is in `RELATED` and the paper matches your related keywords. This is a feature of bioRxiv's category scheme, not an API pagination limit.
- The API was documented as returning **30 papers per page** on the bioRxiv API site when this was written. The script increments by the actual number of records and checks `messages.total` to ensure full pagination. bioRxiv occasionally lists the same paper version twice (counting both in `messages.total`); the script keeps one copy and notes it in the log.
- Affiliation checks are best-effort; Crossref and the JATS XML can both lack affiliations or fail to respond. A matching corresponding-author institution is still shown, explicitly marked as partial. A paper without a highlighted affiliation may simply lack full metadata.
- arXiv's OAI-PMH interface also re-dates a record when only its metadata changes, e.g. when a journal reference is added years later. To keep such old papers out, arXiv versions submitted more than 14 days before arXiv monitoring began are skipped.
- arXiv papers tagged related are keyword matches, so it can include the odd machine-learning paper that discusses biology without being about it, and miss a biology paper described in other words. The script uses arXiv's OAI-PMH interface rather than its search API, which has been refusing many requests as "Rate exceeded" since early 2026.
- `test_affiliations.py` (highlighting and email rendering) and `test_digest.py` (bioRxiv and arXiv paging, date windows, saved state, sending and the daily run) are offline tests: they make no network requests, send no email and never touch `state.json`. Run `python -m unittest`. `.github/workflows/tests.yml` also runs them on Python 3.10 and 3.12 whenever you push.

## Sources

- bioRxiv API help: https://api.biorxiv.org/
- bioRxiv category rules: https://www.biorxiv.org/about-biorxiv
- arXiv OAI-PMH interface: https://info.arxiv.org/help/oa/index.html
- arXiv category taxonomy: https://arxiv.org/category_taxonomy
- arXiv robots.txt (crawl delay for the HTML versions): https://arxiv.org/robots.txt
- GitHub Actions scheduled workflows: https://docs.github.com/en/actions/reference/workflows-and-actions/workflow-syntax
- Gmail app passwords: https://support.google.com/mail/answer/185833
