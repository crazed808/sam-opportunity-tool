
Find and rank public SAM.gov contract opportunities in a local dashboard. The tool reviews available solicitation PDFs,
shows reported contract amounts when the source supports them, finds potential suppliers, and drafts requests for quotes
(RFQs). It does not send emails or submit bids.

## Quick start

**You need:** Python 3.10 or newer and your own SAM.gov public API key.

1. On GitHub, select **Code → Download ZIP** and extract it.
2. Open a terminal in the extracted folder containing `sam_tool.py`.
3. Install dependencies and create your local configuration:

   ```sh
   python sam_tool.py install
   python sam_tool.py setup
   ```

   If `python` is not recognized, use `py` on Windows or `python3` on macOS/Linux.

4. Sign in to [SAM.gov](https://sam.gov/) and find your **Public API Key** under **Account Details**. Open `.env.sam` in
a text editor and paste the key after `SAM_API_KEY=`. Do not enter your SAM.gov password. Optionally edit
`.env.business` to add your business signature and preferred distributors.
5. Fetch a small batch and start the dashboard:

   ```sh
   python sam_tool.py refresh --max-records 10
   python sam_tool.py dashboard
   ```

6. Open [http://127.0.0.1:8788/](http://127.0.0.1:8788/). Keep the terminal open while using the dashboard. Press
`Ctrl+C` to stop it.

After a reboot, run `python sam_tool.py dashboard` to view your saved results. Run `refresh` again only when you want
new results.

## Commands

Run each command after `python sam_tool.py`.

| Command | What it does |
|---|---|
| `install` | Creates `.venv` and installs `requirements.txt`. |
| `setup` | Creates `.env.sam` and `.env.business` without overwriting existing files. |
| `search --max-records 10` | Prints matching notices as JSON without downloading or analyzing PDFs. |
| `analyze --max-records 10` | Fetches and ranks notices without supplier research. |
| `refresh --max-records 10` | Runs analysis, looks up supplier leads in the SAM entity directory, and generates RFQ
drafts. |
| `refresh --max-records 10 --skip-suppliers` | Runs analysis only, saving supplier-directory API calls. |
| `suppliers --all --no-web --max-candidates 5` | Updates supplier leads and RFQ drafts for saved results. |
| `dashboard --port 8788` | Serves the saved results on localhost. |

By default, searches cover the past 30 days and filter for **Combined Synopsis/Solicitation** notices with **Total Small
Business Set-Asides**. Run `python sam_tool.py analyze --help` to see available filters, including NAICS and posting
dates. A successful refresh replaces `data/sam_contracts.json`; reload the dashboard to see the new results.

### Manual dependency install

The `install` command handles this for you. To install manually, first run `python -m venv .venv`, then:

- **Windows:** `.venv\Scripts\python.exe -m pip install -r requirements.txt`
- **macOS/Linux:** `.venv/bin/python -m pip install -r requirements.txt`

## Review before using results

- Rankings help you decide what to review first. They are not profit estimates or predictions of winning a contract.
- Missing contract amounts stay unknown. Scanned PDFs may need manual review.
- SAM directory matches are based on industry codes. They do not verify that a supplier carries the exact item, has
stock, or can quote it.
- Before sending an RFQ, check the original solicitation and amendments, confirm the quantities and part numbers, and
verify the supplier’s email address.

## Troubleshooting

- **API key missing or rejected:** Check that `.env.sam` contains your active SAM.gov public API key. On Windows, make
sure the file isn’t named `.env.sam.txt`.
- **No analyzed data:** Run `refresh --max-records 10`, then reload the dashboard. If the refresh returns zero matches,
review the date range and filters.
- **Port already in use:** Run `python sam_tool.py dashboard --port 8790`, then open
[http://127.0.0.1:8790/](http://127.0.0.1:8790/).

## Privacy

Keep `.env.sam`, `.env.business`, and `data/` local. They are ignored by Git and should not be uploaded or shared. The
dashboard may display your business details, so keep it bound to localhost.

See [GSA’s Opportunities API documentation](https://open.gsa.gov/api/get-opportunities-public-api/) for API access and
usage limits.

Licensed under the [MIT License](LICENSE).
```
