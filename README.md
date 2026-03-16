# ESG Report Generator — Streamlit MVP

An agentic AI layer that reads any corporate PDF and produces a
CSRD-ready ESG compliance report, mapped to ESRS standards.

## What it does

1. Accepts any PDF (annual report, sustainability report, supplier audit)
2. Extracts all text using PyMuPDF
3. Sends to Claude API with a structured ESRS extraction prompt
4. Maps findings to all 9 ESRS topics (E1–E5, S1–S3, G1)
5. Produces a downloadable PDF report with audit trail

## Setup

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Get an Anthropic API key

Sign up at https://console.anthropic.com and create an API key.

### 3. Run the app

```bash
streamlit run app.py
```

Open http://localhost:8501 in your browser.

### 4. Use the app

- Enter your Anthropic API key in the sidebar
- Upload any corporate PDF
- Click "Run ESG analysis"
- Review the findings in the three tabs
- Download the formatted PDF report

## Architecture

```
PDF upload
    │
    ▼
PyMuPDF (text extraction)
    │
    ▼
Claude claude-sonnet-4-6 (ESG mapping agent)
    │   Prompt: ESRS framework + extraction instructions
    │   Output: structured JSON with all 9 ESRS topics
    ▼
ReportLab (PDF report generation)
    │
    ▼
Download + on-screen review
```

## ESRS topics covered

| Topic | Coverage |
|-------|----------|
| E1 — Climate change | Scope 1/2/3, energy, targets |
| E2 — Pollution | Air, water, soil |
| E3 — Water & marine | Withdrawal, consumption, reuse |
| E4 — Biodiversity | Sites, land use, species |
| E5 — Resource use | Materials, waste, circularity |
| S1 — Own workforce | Headcount, gender, safety, pay |
| S2 — Value chain workers | Supplier audits, labour standards |
| S3 — Communities | Investment, human rights |
| G1 — Business conduct | Anti-corruption, governance |

## Next steps (Phase 2)

- [ ] Add SAP OData connector (replace CSV/PDF input with live API)
- [ ] Add XBRL/iXBRL output for regulator submission
- [ ] Add human review / approval workflow
- [ ] Add multi-document comparison
- [ ] Add year-on-year trend analysis
- [ ] Deploy to Streamlit Cloud or Railway

## Deployment (Streamlit Cloud — free)

1. Push this folder to a GitHub repository
2. Go to https://streamlit.io/cloud
3. Connect your GitHub repo
4. Set `ANTHROPIC_API_KEY` as a secret in the app settings
5. Deploy — your app is live at a public URL

## Cost estimate

Each analysis uses approximately 8,000–15,000 input tokens + 2,000–4,000
output tokens with claude-sonnet-4-6.

At current pricing (~$3/MTok input, $15/MTok output):
- Cost per analysis: ~$0.05–$0.10
- 100 analyses/month: ~$5–$10
