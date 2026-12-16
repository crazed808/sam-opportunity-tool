# SAM.gov Opportunity Tool

A local dashboard for finding, ranking, and reviewing public SAM.gov notices. It reads available solicitation PDFs, shows reported amounts when supported by the source, and drafts supplier RFQs. It does not send emails, submit bids, or log into government websites.

## Quick start

Download and unzip the repository (GitHub: **Code → Download ZIP**) or clone it. Open a terminal in the project folder. Use Python 3.10 or newer; if your system uses `python3` or `py` instead of `python`, substitute that command below.

```sh
python sam_tool.py install
python sam_tool.py setup
```

Sign in to [SAM.gov](https://sam.gov/) and get your own **Public API Key** from **Account Details**. Open the newly created `.env.sam` in a text editor and paste it after the equals sign:

```dotenv
SAM_API_KEY=
```

Never put your SAM.gov password here. Optionally fill in `.env.business` for your RFQ signature and preferred distributors. `setup` does not overwrite existing settings.

```sh
python sam_tool.py refresh --max-records 10
python sam_tool.py dashboard
```

Open [http://127.0.0.1:8788/](http://127.0.0.1:8788/). Keep the terminal running; use Ctrl+C to stop. After a restart, run `dashboard` again to see saved results without a new API call.

## Commands

| Command (after `python sam_tool.py`) | What it does |
|---|---|
| `install` | Creates `.venv` and runs `pip install -r requirements.txt` inside it. Repeat to install dependencies in the existing environment. |
| `setup` | Creates local API-key and business-profile files. |
| `search --max-records 10` | Prints matching notices as JSON without analyzing PDFs. |
| `analyze --max-records 10` | Updates ranked results without supplier research. |
| `refresh --max-records 10` | Runs analysis, SAM entity-directory lookup, and RFQ drafting. |
| `suppliers --all --no-web --max-candidates 5` | Rebuilds supplier leads and RFQ drafts for saved results. |
| `dashboard --port 8788` | Serves saved results on localhost. |

Run `python sam_tool.py --help` for commands or `python sam_tool.py analyze --help` for search filters. `refresh` also accepts analysis filters, such as `--naics` or `--posted-from MM/DD/YYYY`. It defaults to the past 30 days, Combined Synopsis/Solicitation notices, and Total Small Business Set-Asides. Use `--skip-suppliers` to save directory API calls. A successful refresh replaces the previous results in `data/sam_contracts.json`; reload the browser to see changes.

To install dependencies manually after `python -m venv .venv`, run `.venv/bin/python -m pip install -r requirements.txt` (macOS/Linux) or `.venv\Scripts\python.exe -m pip install -r requirements.txt` (Windows).

## Review before using results

- Rankings are screening scores, not profit estimates or award predictions. Unknown amounts stay unknown. Scanned PDFs may require manual review.
- SAM directory results match by industry code; they do not establish that a supplier carries the exact item, has inventory, or can quote it. Check the original solicitation and amendments before using any draft.
- Keep `.env.sam`, `.env.business`, and `data/` local. They are ignored by Git. Dashboard results and RFQ drafts can contain your business details; do not expose the local server to a public network.

For API access details and quotas, see [GSA's opportunities API documentation](https://open.gsa.gov/api/get-opportunities-public-api/).

Licensed under the [MIT License](LICENSE).
