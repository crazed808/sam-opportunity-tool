#!/usr/bin/env python3
"""Local read-only dashboard for analyzed SAM.gov opportunities."""

from __future__ import annotations

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA = ROOT / "data" / "sam_contracts.json"

HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SAM.gov Opportunity Ranking</title>
<style>
:root { color-scheme: light dark; --bg:#f4f6f8; --surface:#fff; --fg:#18212b; --muted:#64748b; --border:#d9e0e7; --accent:#1d4ed8; --success:#15803d; --warning:#b45309; }
@media (prefers-color-scheme: dark) { :root { --bg:#111827; --surface:#1f2937; --fg:#f3f4f6; --muted:#a7b0bd; --border:#374151; --accent:#93c5fd; --success:#86efac; --warning:#fbbf24; } }
* { box-sizing:border-box; } body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui,sans-serif; }
header { padding:28px max(20px,calc((100% - 1180px)/2)); background:var(--surface); border-bottom:1px solid var(--border); }
h1 { margin:0 0 6px; font-size:clamp(1.5rem,3vw,2.2rem); } .subtitle { color:var(--muted); margin:0; }
.controls { display:flex; flex-wrap:wrap; gap:12px; margin-top:18px; } input,select { padding:9px 11px; border:1px solid var(--border); border-radius:7px; background:var(--surface); color:var(--fg); }
main { max-width:1180px; margin:24px auto; padding:0 20px; } .status { color:var(--muted); margin-bottom:16px; }
.grid { display:grid; gap:16px; } .card { background:var(--surface); border:1px solid var(--border); border-radius:12px; padding:18px; box-shadow:0 1px 2px #0001; }
.card-head { display:flex; gap:16px; align-items:flex-start; } .score { flex:0 0 64px; height:64px; border-radius:50%; display:grid; place-items:center; background:var(--accent); color:white; font-size:1.25rem; font-weight:700; }
.score.medium { background:var(--warning); } .score.review { background:var(--muted); } h2 { margin:0 0 5px; font-size:1.15rem; } .meta { color:var(--muted); font-size:.9rem; }
.badges { display:flex; flex-wrap:wrap; gap:6px; margin:12px 0; } .badge { border:1px solid var(--border); border-radius:999px; padding:3px 9px; color:var(--muted); font-size:.8rem; }
.summary { margin:12px 0; } .facts { display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:10px; margin:12px 0; } .fact { border-top:1px solid var(--border); padding-top:7px; } .label { display:block; color:var(--muted); font-size:.78rem; text-transform:uppercase; letter-spacing:.04em; } .value { font-weight:600; }
.score-breakdown, .contacts, .quote-channels, .suppliers, .supplier-research, .documents { margin-top:14px; padding-top:12px; border-top:1px solid var(--border); } .score-breakdown span { display:inline-block; margin-right:14px; color:var(--muted); font-size:.86rem; } pre { white-space:pre-wrap; font:inherit; margin:8px 0 0; }
ul { margin:7px 0 0; padding-left:20px; } a { color:var(--accent); } .empty { padding:32px; text-align:center; color:var(--muted); background:var(--surface); border:1px dashed var(--border); border-radius:12px; }
</style>
</head>
<body>
<header><h1>SAM.gov Opportunity Ranking</h1><p class="subtitle">Evidence-based triage for Combined Synopsis/Solicitation small-business set-asides.</p>
<div class="controls"><input id="search" type="search" placeholder="Search title, agency, NAICS…" aria-label="Search opportunities"><select id="score"><option value="0">All scores</option><option value="75">75+ high</option><option value="55">55+ medium</option></select><select id="sort"><option value="score">Highest score</option><option value="deadline">Soonest deadline</option><option value="amount">Largest reported amount</option></select></div></header>
<main><div id="status" class="status">Loading…</div><section id="cards" class="grid" aria-live="polite"></section></main>
<script>
const state = { rows: [] };
const money = value => value == null ? 'Not reported' : new Intl.NumberFormat('en-US', {style:'currency', currency:'USD', maximumFractionDigits:0}).format(value);
const dateText = value => { if (!value) return 'Not reported'; const d = new Date(value); return Number.isNaN(d.valueOf()) ? value : d.toLocaleString(); };
function node(tag, text, cls) { const el = document.createElement(tag); if (text != null) el.textContent = text; if (cls) el.className = cls; return el; }
function link(parent, label, href) { if (!href || !/^(https:|mailto:)/i.test(href)) return; const a = node('a', label); a.href = href; a.target = '_blank'; a.rel = 'noreferrer'; parent.append(a); }
function fact(parent, label, value) { const box = node('div', null, 'fact'); box.append(node('span', label, 'label'), node('span', value || 'Not reported', 'value')); parent.append(box); }
function hasGlyphNoise(text) { return typeof text === 'string' && (text.match(/\/(?:i)?\d+/g) || []).length >= 3; }
function summaryFor(row) { const summary = row.summary || ''; return hasGlyphNoise(summary) ? (row.description_text_excerpt || 'No readable summary available.') : (summary || row.description_text_excerpt || 'No summary available.'); }
function render() {
  const query = document.querySelector('#search').value.trim().toLowerCase();
  const minScore = Number(document.querySelector('#score').value);
  const sort = document.querySelector('#sort').value;
  const rows = state.rows.filter(row => {
    const score = Number(row.score?.total || 0);
    const haystack = [row.title, row.organization, row.solicitation_number, ...(row.naics_codes || [])].join(' ').toLowerCase();
    return score >= minScore && (!query || haystack.includes(query));
  }).sort((a,b) => {
    if (sort === 'deadline') return String(a.response_deadline || '9999').localeCompare(String(b.response_deadline || '9999'));
    if (sort === 'amount') return Number(b.payment?.amount || 0) - Number(a.payment?.amount || 0);
    return Number(b.score?.total || 0) - Number(a.score?.total || 0);
  });
  document.querySelector('#status').textContent = !state.data_available ? 'No analyzed data file found. Run the refresh command in the README, then reload this page.' : `${rows.length} opportunities shown · ${state.rows.length} analyzed · generated ${state.generated_at || 'unknown'}`;
  const cards = document.querySelector('#cards'); cards.replaceChildren();
  if (!rows.length) { cards.append(node('div', 'No opportunities match the current filters.', 'empty')); return; }
  for (const row of rows) {
    const card = node('article', null, 'card');
    const head = node('div', null, 'card-head');
    const score = node('div', String(row.score?.total ?? '—'), `score ${row.score?.label || 'review'}`); score.title = row.score?.method || ''; head.append(score);
    const title = node('div'); const h2 = node('h2', row.title || 'Untitled'); title.append(h2);
    const meta = node('div', `${row.type || 'Unknown type'} · ${row.solicitation_number || 'No solicitation number'} · ${row.organization || 'Organization not reported'}`, 'meta'); title.append(meta); head.append(title); card.append(head);
    const badges = node('div', null, 'badges'); for (const text of [row.set_aside, ...(row.naics_codes || []).map(x => `NAICS ${x}`), row.classification_code && `PSC ${row.classification_code}`].filter(Boolean)) badges.append(node('span', text, 'badge')); card.append(badges);
    card.append(node('p', summaryFor(row), 'summary'));
    const facts = node('div', null, 'facts'); const reportedAmount = row.payment?.amount == null ? (row.payment?.pricing_fields_present ? 'Quote required' : 'Not reported in source') : money(row.payment.amount); fact(facts, 'Reported amount', reportedAmount); fact(facts, 'Response deadline', dateText(row.response_deadline)); fact(facts, 'Posted', dateText(row.posted_date)); fact(facts, 'Place of performance', [row.place_of_performance?.city?.name, row.place_of_performance?.state?.name].filter(Boolean).join(', ')); card.append(facts);
    const business = row.business_case || {}; const businessSection = node('div', null, 'quote-channels'); businessSection.append(node('strong', 'Resale business case')); const businessList = node('ul'); businessList.append(node('li', `Source system: ${business.source_system || 'Not identified'}`)); businessList.append(node('li', `Preferred distributors: ${(business.preferred_distributors || []).join(', ') || 'Not configured'}`)); businessList.append(node('li', `Sourcing match: ${business.sourcing_match_status || 'Not evaluated'}`)); businessList.append(node('li', `Supplier quote: ${business.supplier_quote_status === 'received' ? 'Received' : 'Not requested'}`)); businessList.append(node('li', `Target gross margin: ${business.target_gross_margin == null ? 'Not configured' : `${Number(business.target_gross_margin) * 100}%`}`)); businessList.append(node('li', `Bid economics: ${business.status === 'calculated' ? `${money(business.bid_price)} bid · ${money(business.expected_profit)} expected profit` : 'Awaiting wholesale unit cost and quantity confirmation'}`)); businessList.append(node('li', `Submission status: ${business.submission_status || 'Not started'}`)); businessSection.append(businessList); card.append(businessSection);
    const breakdown = node('div', null, 'score-breakdown'); breakdown.append(node('strong', 'Score breakdown: ')); for (const [label, value] of [['financial', row.score?.financial_potential], ['ease', row.score?.execution_ease], ['runway', row.score?.deadline_runway], ['quality', row.score?.information_quality]]) breakdown.append(node('span', `${label} ${value ?? 0}`)); card.append(breakdown);
    if (row.score?.flags?.length) { const flags = node('div', null, 'badges'); for (const flag of row.score.flags) flags.append(node('span', flag, 'badge')); card.append(flags); }
    const contacts = node('div', null, 'contacts'); contacts.append(node('strong', 'Government contacts')); const contactList = node('ul'); for (const contact of row.government_contacts || row.contacts || []) { const li = node('li', `${contact.name || 'Unnamed'}${contact.title ? ` — ${contact.title}` : ''}${contact.phone ? ` · ${contact.phone}` : ''}`); if (contact.email) { li.append(document.createTextNode(' · ')); link(li, contact.email, `mailto:${contact.email}`); } contactList.append(li); } if (!(row.government_contacts || row.contacts || []).length) contactList.append(node('li', 'No government contact listed.')); contacts.append(contactList); card.append(contacts);
    const quote = node('div', null, 'quote-channels'); quote.append(node('strong', 'Quote channels')); const quoteList = node('ul'); for (const channel of row.quote_channels || []) { const li = node('li'); if (channel.kind === 'email') { link(li, channel.value, `mailto:${channel.value}`); } else if (channel.value && /^(https:)/i.test(channel.value)) { link(li, channel.label || channel.value, channel.value); } else { li.append(node('span', `${channel.label || channel.kind}: ${channel.value}`)); } if (channel.source) li.append(node('span', ` — ${channel.source}`, 'meta')); quoteList.append(li); } if (!(row.quote_channels || []).length) quoteList.append(node('li', 'No quote submission channel found in the listing or attachments.')); quote.append(quoteList); card.append(quote);
    const suppliers = node('div', null, 'suppliers'); suppliers.append(node('strong', 'Supplier / award evidence')); const supplierList = node('ul'); for (const supplier of row.supplier_evidence || []) { const contact = supplier.contact || {}; const li = node('li', `${supplier.name || 'Unnamed awardee'}${supplier.uei ? ` · UEI ${supplier.uei}` : ''}${supplier.award_amount != null ? ` · ${money(supplier.award_amount)}` : ''}${contact.phone ? ` · ${contact.phone}` : ''}`); if (contact.email) { li.append(document.createTextNode(' · ')); link(li, contact.email, `mailto:${contact.email}`); } if (supplier.source_link) { li.append(document.createTextNode(' · ')); link(li, 'award notice', supplier.source_link); } supplierList.append(li); } if (!(row.supplier_evidence || []).length) supplierList.append(node('li', 'No supplier is listed; this appears to be a pre-award solicitation. Contact the government POC and follow the quote channel.')); suppliers.append(supplierList); card.append(suppliers);
    const research = node('div', null, 'supplier-research'); research.append(node('strong', 'Potential supplier candidates (NAICS matches)')); const researchList = node('ul'); for (const candidate of row.supplier_candidates || []) { const contact = candidate.emails?.[0] || candidate.phones?.[0] || ''; const qualifiers = [candidate.match_type === 'naics_directory_match' && 'SAM NAICS directory match', candidate.uei && `UEI ${candidate.uei}`, candidate.naics_code && `NAICS ${candidate.naics_code}`, candidate.small_business && 'SBA small-business assertion', candidate.contact_name, candidate.address].filter(Boolean).join(' · '); const li = node('li', `${candidate.name || 'Unnamed supplier'} · match score ${candidate.match_score ?? '—'}${qualifiers ? ` · ${qualifiers}` : ''}${contact ? ` · ${contact}` : ''}`); if (candidate.emails?.[0]) { li.append(document.createTextNode(' · ')); link(li, 'email', `mailto:${candidate.emails[0]}`); } li.append(document.createTextNode(' · ')); link(li, 'source', candidate.url); researchList.append(li); } if (!(row.supplier_candidates || []).length) researchList.append(node('li', row.supplier_discovery_status === 'no_public_matches' ? 'No qualified public supplier matches found.' : 'Supplier research has not been run for this opportunity.')); research.append(researchList); if (row.rfq_draft?.body) { const details = node('details'); const draft = row.rfq_draft; const status = draft.ready_for_send ? 'Ready for review/send' : 'Add a supplier recipient email before sending'; const category = draft.question_category ? `Question set: ${draft.question_category.replaceAll('_', ' ')}` : 'Question set: not classified'; const meta = node('div', `To: ${draft.to || 'No recipient email'} · Subject: ${draft.subject || 'Not provided'} · ${category} · ${status}`, 'meta'); details.append(node('summary', 'Draft RFQ (not sent)'), meta, node('pre', draft.body)); research.append(details); } card.append(research);
    const docs = node('div', null, 'documents'); docs.append(node('strong', 'Sources')); const sourceList = node('ul'); const source = node('li'); link(source, 'SAM.gov listing', row.ui_link); sourceList.append(source); for (const doc of row.documents || []) { const li = node('li'); link(li, `Attachment (${doc.pages || 0} pages, ${doc.bytes || 0} bytes)`, doc.url); if (doc.extraction_error) li.append(node('span', ` — ${doc.extraction_error}`, 'meta')); sourceList.append(li); } docs.append(sourceList); card.append(docs); cards.append(card);
  }
}
for (const id of ['search','score','sort']) document.querySelector(`#${id}`).addEventListener(id === 'search' ? 'input' : 'change', render);
fetch('/api/contracts').then(response => { if (!response.ok) throw new Error(`HTTP ${response.status}`); return response.json(); }).then(payload => { state.rows = payload.opportunities || []; state.generated_at = payload.generated_at; state.data_available = payload.data_available !== false; render(); }).catch(error => { document.querySelector('#status').textContent = `Unable to load analyzed data: ${error.message}`; document.querySelector('#cards').replaceChildren(node('div', 'Run the analyzer first, then refresh this page.', 'empty')); });
</script>
</body></html>"""


def load_contracts(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"data_available": False, "generated_at": None, "count": 0, "opportunities": []}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("opportunities"), list):
        raise RuntimeError(f"invalid SAM analysis file: {path}")
    return payload


def make_handler(data_path: Path) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib handler API
            path = urlparse(self.path).path
            if path == "/":
                body = HTML.encode("utf-8")
                content_type = "text/html; charset=utf-8"
            elif path == "/api/contracts":
                try:
                    body = json.dumps(load_contracts(data_path), ensure_ascii=False).encode("utf-8")
                except RuntimeError as exc:
                    body = json.dumps({"error": str(exc), "opportunities": []}).encode("utf-8")
                content_type = "application/json; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return DashboardHandler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    args = parser.parse_args(argv)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(args.data))
    print(f"SAM dashboard: http://{args.host}:{args.port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
