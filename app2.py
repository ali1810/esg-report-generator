import streamlit as st
import os, io, json
from datetime import datetime

st.set_page_config(
    page_title="ESG Report Generator",
    page_icon="🌿",
    layout="wide",
)

# ── dependency check ──────────────────────────────────────────────────────────
missing = []

try:
    import anthropic
except ImportError:
    missing.append("anthropic")

try:
    import fitz
except ImportError:
    missing.append("PyMuPDF")

try:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib import colors
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer,
        Table, TableStyle, HRFlowable,
    )
    from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
except ImportError:
    missing.append("reportlab")

try:
    import pandas as pd
except ImportError:
    missing.append("pandas")

if missing:
    st.error(f"Missing packages: {', '.join(missing)}")
    st.code(f"pip install {' '.join(missing)}", language="bash")
    st.stop()

# ── ESRS framework ────────────────────────────────────────────────────────────
EXTRACTION_PROMPT = """You are an expert ESG analyst specialising in CSRD and ESRS compliance.

Analyse the document text below and extract all ESG data. Return ONLY valid JSON — no markdown fences, no explanation, just the raw JSON object starting with {.

Use this exact structure:
{
  "company_name": "string",
  "reporting_period": "string e.g. FY2023",
  "document_type": "string e.g. Annual Report",
  "overall_csrd_readiness": 42,
  "key_strengths": ["strength 1", "strength 2", "strength 3"],
  "critical_gaps": ["gap 1", "gap 2", "gap 3"],
  "recommendations": ["rec 1", "rec 2", "rec 3", "rec 4"],
  "materiality_topics": ["E1 — Climate change"],
  "esrs_findings": {
    "E1 — Climate change": {
      "status": "full",
      "narrative_summary": "one sentence summary",
      "gaps": ["missing item"],
      "data_points": {
        "Scope 1 GHG emissions (tCO2e)": {"value": "12450", "year": "2023", "status": "found", "source_quote": "In 2023 our Scope 1 GHG emissions were 12,450 tCO2e", "source_page": 42},
        "Scope 2 GHG emissions (tCO2e)": {"value": null, "year": null, "status": "absent", "source_quote": null, "source_page": null}
      }
    },
    "E2 — Pollution": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "E3 — Water & marine resources": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "E4 — Biodiversity": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "E5 — Resource use & circular economy": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "S1 — Own workforce": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "S2 — Workers in value chain": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "S3 — Affected communities": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}},
    "G1 — Business conduct": {"status": "absent", "narrative_summary": "", "gaps": [], "data_points": {}}
  }
}

Rules:
- status options: "full" | "partial" | "absent"
- data_point status options: "found" | "partial" | "absent"
- overall_csrd_readiness: integer 0-100
- Include ALL 9 ESRS topics even if absent
- Extract exact figures with units when present
- source_quote: copy the EXACT sentence(s) from the document containing the figure — minimum 10 words, enough to locate it. Use null if absent.
- source_page: best guess at page or section number where the quote appears (integer or null)
- Return ONLY the JSON, nothing else

DOCUMENT:
"""

# ── helpers ───────────────────────────────────────────────────────────────────

def extract_pdf_text(pdf_bytes: bytes) -> str:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    pages = [page.get_text() for page in doc]
    doc.close()
    return "\n".join(pages)


def find_quote_in_text(doc_text: str, quote: str, context_chars: int = 300) -> dict:
    """
    Locate a source_quote inside the full document text.
    Returns the surrounding context with the matched portion marked,
    or None if not found.
    """
    if not quote or not doc_text:
        return None

    # Try exact match first, then progressively shorter substrings
    search_text = doc_text.lower()
    candidates = [quote]

    # also try the first 60 chars of the quote (handles minor whitespace diffs)
    if len(quote) > 40:
        candidates.append(quote[:60])
    # and a 5-word window from the middle of the quote
    words = quote.split()
    if len(words) >= 5:
        mid = len(words) // 2
        candidates.append(" ".join(words[mid:mid+5]))

    for candidate in candidates:
        idx = search_text.find(candidate.lower())
        if idx != -1:
            start = max(0, idx - context_chars)
            end   = min(len(doc_text), idx + len(candidate) + context_chars)
            snippet = doc_text[start:end]
            match_start_in_snippet = idx - start
            match_end_in_snippet   = match_start_in_snippet + len(candidate)
            return {
                "found": True,
                "snippet": snippet,
                "match_start": match_start_in_snippet,
                "match_end":   match_end_in_snippet,
                "char_position": idx,
                "approx_page": idx // 3000 + 1,  # rough estimate
            }

    return {"found": False, "snippet": None}


def repair_json(raw: str) -> str:
    """
    Attempt to fix truncated JSON by closing any open structures.
    Works for the most common case: response cut off mid-string or mid-object.
    """
    raw = raw.strip()

    # remove trailing partial string (open quote never closed on same line)
    # e.g.  "source_quote": "The company reported  <- cut here
    import re
    raw = re.sub(r',\s*"[^"]*":\s*"[^"]*$', '', raw)
    raw = re.sub(r',\s*"[^"]*$', '', raw)

    # count open braces/brackets and close them
    opens = raw.count('{') - raw.count('}')
    opens_sq = raw.count('[') - raw.count(']')

    # close any open string that ends without a quote
    if raw.endswith('"') is False and raw.count('"') % 2 == 1:
        raw += '"'

    raw = raw.rstrip(',').rstrip()
    raw += ']' * max(opens_sq, 0)
    raw += '}' * max(opens, 0)
    return raw


def strip_fences(raw: str) -> str:
    if "```" in raw:
        parts = raw.split("```")
        for part in parts:
            p = part.strip()
            if p.startswith("json"):
                p = p[4:].strip()
            if p.startswith("{"):
                return p
    return raw


def call_claude(text: str, api_key: str) -> dict:
    client = anthropic.Anthropic(api_key=api_key)

    # Limit input to ~100k chars — leaves plenty of room for a large JSON response
    truncated = text[:100_000]
    if len(text) > 100_000:
        truncated += f"\n\n[Document truncated at 100,000 characters for processing]"

    msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=8192,          # enough for full 9-topic ESRS JSON
        messages=[{"role": "user", "content": EXTRACTION_PROMPT + truncated}],
    )

    raw = msg.content[0].text.strip()
    raw = strip_fences(raw)

    start = raw.find("{")
    end   = raw.rfind("}") + 1

    if start == -1:
        raise ValueError(f"No JSON found in response.\n\nFirst 500 chars:\n{raw[:500]}")

    json_str = raw[start:end] if end > start else raw[start:]

    # Try parsing as-is first
    try:
        return json.loads(json_str)
    except json.JSONDecodeError:
        pass

    # Try repairing truncated JSON
    repaired = repair_json(json_str)
    try:
        return json.loads(repaired)
    except json.JSONDecodeError:
        pass

    # Last resort: ask Claude to fix its own output
    fix_msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=8192,
        messages=[
            {"role": "user",    "content": EXTRACTION_PROMPT + truncated},
            {"role": "assistant","content": raw},
            {"role": "user",    "content":
                "Your previous response was cut off or contains invalid JSON. "
                "Please output ONLY the complete, valid JSON object — "
                "no explanation, no markdown. Start with { and end with }."},
        ],
    )
    fixed = fix_msg.content[0].text.strip()
    fixed = strip_fences(fixed)
    fs = fixed.find("{")
    fe = fixed.rfind("}") + 1
    return json.loads(fixed[fs:fe])


def build_pdf(analysis: dict) -> bytes:
    buf = io.BytesIO()

    teal    = colors.HexColor("#085041")
    teal_l  = colors.HexColor("#E1F5EE")
    teal_m  = colors.HexColor("#1D9E75")
    purp    = colors.HexColor("#3C3489")
    purp_l  = colors.HexColor("#EEEDFE")
    coral   = colors.HexColor("#712B13")
    coral_l = colors.HexColor("#FAECE7")
    amber_l = colors.HexColor("#FAEEDA")
    gray_l  = colors.HexColor("#F1EFE8")
    gray_m  = colors.HexColor("#B4B2A9")
    black   = colors.HexColor("#2C2C2A")
    muted   = colors.HexColor("#5F5E5A")

    doc = SimpleDocTemplate(buf, pagesize=A4,
        leftMargin=18*mm, rightMargin=18*mm,
        topMargin=18*mm, bottomMargin=18*mm)

    base = getSampleStyleSheet()["Normal"]
    def sty(name, **kw):
        return ParagraphStyle(name, parent=base, **kw)

    s_title  = sty("t",  fontSize=20, textColor=teal,  fontName="Helvetica-Bold", spaceAfter=2, leading=24)
    s_sub    = sty("su", fontSize=9,  textColor=muted, spaceAfter=8)
    s_h2     = sty("h2", fontSize=12, textColor=purp,  fontName="Helvetica-Bold", spaceBefore=12, spaceAfter=5)
    s_body   = sty("bd", fontSize=9,  textColor=black, leading=13, spaceAfter=4, alignment=TA_JUSTIFY)
    s_bullet = sty("bl", fontSize=9,  textColor=black, leading=13, leftIndent=10, spaceAfter=3)
    s_foot   = sty("ft", fontSize=7,  textColor=muted, alignment=TA_CENTER)

    story = []

    company = analysis.get("company_name", "Unknown")
    period  = analysis.get("reporting_period", "")
    doctype = analysis.get("document_type", "")
    score   = analysis.get("overall_csrd_readiness", 0)

    story.append(Paragraph("ESG Compliance Report", s_title))
    story.append(Paragraph(
        f"{company}  ·  {period}  ·  Generated {datetime.now().strftime('%d %b %Y')}",
        s_sub))
    story.append(HRFlowable(width="100%", thickness=1.5, color=teal_m, spaceAfter=8))

    meta = [
        ["Company", company,  "Document type", doctype],
        ["Period",  period,   "CSRD readiness", f"{score}%"],
    ]
    mt = Table(meta, colWidths=[30*mm, 65*mm, 40*mm, 30*mm])
    mt.setStyle(TableStyle([
        ("BACKGROUND", (0,0), (0,-1), teal_l),
        ("BACKGROUND", (2,0), (2,-1), teal_l),
        ("FONTNAME",   (0,0), (0,-1), "Helvetica-Bold"),
        ("FONTNAME",   (2,0), (2,-1), "Helvetica-Bold"),
        ("FONTSIZE",   (0,0), (-1,-1), 8.5),
        ("TEXTCOLOR",  (0,0), (-1,-1), black),
        ("GRID",       (0,0), (-1,-1), 0.3, gray_m),
        ("PADDING",    (0,0), (-1,-1), 5),
        ("ROWBACKGROUNDS", (0,0), (-1,-1), [gray_l, colors.white]),
    ]))
    story.append(mt)
    story.append(Spacer(1, 8))

    strengths = analysis.get("key_strengths", [])
    gaps      = analysis.get("critical_gaps", [])
    recs      = analysis.get("recommendations", [])

    # Paragraph styles for table cells — Paragraph wraps correctly, plain strings do not
    s_cell_t = sty("ct", fontSize=8.5, textColor=teal,  leading=13, spaceAfter=0)
    s_cell_c = sty("cc", fontSize=8.5, textColor=coral, leading=13, spaceAfter=0)
    s_cell_h = sty("ch", fontSize=9,   textColor=teal,  fontName="Helvetica-Bold", leading=13)
    s_cell_hc= sty("chc",fontSize=9,   textColor=coral, fontName="Helvetica-Bold", leading=13)

    story.append(Paragraph("Executive summary", s_h2))
    story.append(HRFlowable(width="100%", thickness=0.4, color=purp_l, spaceAfter=5))

    # Build rows with Paragraph objects so text wraps properly inside cells
    rows = [[
        Paragraph("Key strengths", s_cell_h),
        Paragraph("Critical gaps", s_cell_hc),
    ]]
    for i in range(max(len(strengths), len(gaps), 1)):
        s_text = strengths[i] if i < len(strengths) else ""
        g_text = gaps[i]      if i < len(gaps)      else ""
        rows.append([
            Paragraph(f"+ {s_text}" if s_text else "", s_cell_t),
            Paragraph(f"- {g_text}" if g_text else "", s_cell_c),
        ])

    # colWidths must sum to usable page width (A4 - margins = 174mm)
    st_tbl = Table(rows, colWidths=[87*mm, 87*mm], repeatRows=1)
    st_tbl.setStyle(TableStyle([
        ("BACKGROUND",  (0,0), (0,0),  teal_l),
        ("BACKGROUND",  (1,0), (1,0),  coral_l),
        ("GRID",        (0,0), (-1,-1), 0.3, gray_m),
        ("PADDING",     (0,0), (-1,-1), 6),
        ("VALIGN",      (0,0), (-1,-1), "TOP"),
        ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, gray_l]),
    ]))
    story.append(st_tbl)

    if recs:
        story.append(Paragraph("Recommendations", s_h2))
        story.append(HRFlowable(width="100%", thickness=0.4, color=purp_l, spaceAfter=5))
        s_rec = sty("rc", fontSize=9, textColor=black, leading=14, leftIndent=10, spaceAfter=4)
        for i, r in enumerate(recs, 1):
            story.append(Paragraph(f"{i}.  {r}", s_rec))

    story.append(Spacer(1, 6))
    story.append(Paragraph("ESRS findings by topic", s_h2))
    story.append(HRFlowable(width="100%", thickness=0.4, color=purp_l, spaceAfter=6))

    for topic, finding in analysis.get("esrs_findings", {}).items():
        if not isinstance(finding, dict):
            continue

        status = finding.get("status", "absent")
        sc = teal_l if status == "full" else (amber_l if status == "partial" else coral_l)
        tc = teal   if status == "full" else (colors.HexColor("#633806") if status == "partial" else coral)

        hdr = Table(
            [[Paragraph(f"<b>{topic}</b>",
                ParagraphStyle("th", fontSize=9.5, textColor=purp, fontName="Helvetica-Bold")),
              Paragraph(status.upper(),
                ParagraphStyle("ts", fontSize=8, textColor=tc,
                    fontName="Helvetica-Bold", alignment=TA_CENTER))]],
            colWidths=[158*mm, 20*mm])
        hdr.setStyle(TableStyle([
            ("BACKGROUND", (0,0), (0,0), purp_l),
            ("BACKGROUND", (1,0), (1,0), sc),
            ("GRID",       (0,0), (-1,-1), 0.3, gray_m),
            ("PADDING",    (0,0), (-1,-1), 5),
            ("VALIGN",     (0,0), (-1,-1), "MIDDLE"),
        ]))
        story.append(hdr)

        narr = finding.get("narrative_summary", "")
        if narr:
            story.append(Paragraph(narr,
                ParagraphStyle("nr", fontSize=8.5, textColor=muted,
                    leftIndent=5, spaceAfter=3, spaceBefore=3, leading=12)))

        dps = finding.get("data_points", {})
        if dps:
            s_dp_hdr  = ParagraphStyle("dph", fontSize=8, textColor=black,
                fontName="Helvetica-Bold", leading=11)
            s_dp_name = ParagraphStyle("dpn", fontSize=8, textColor=black, leading=11)
            s_dp_val  = ParagraphStyle("dpv", fontSize=8, textColor=black,
                leading=11, alignment=TA_CENTER)
            s_dp_found  = ParagraphStyle("dpf", fontSize=8, textColor=teal,
                fontName="Helvetica-Bold", leading=11, alignment=TA_CENTER)
            s_dp_absent = ParagraphStyle("dpa", fontSize=8, textColor=coral,
                leading=11, alignment=TA_CENTER)
            s_dp_part   = ParagraphStyle("dppa", fontSize=8,
                textColor=colors.HexColor("#633806"), leading=11, alignment=TA_CENTER)

            dp_rows = [[
                Paragraph("Data point", s_dp_hdr),
                Paragraph("Value",      s_dp_hdr),
                Paragraph("Year",       s_dp_hdr),
                Paragraph("Status",     s_dp_hdr),
            ]]
            for dp_name, dp in dps.items():
                if not isinstance(dp, dict):
                    continue
                raw_status = (dp.get("status") or "absent").lower()
                if raw_status == "found":
                    s_stat = s_dp_found
                    stat_label = "Found"
                elif raw_status == "partial":
                    s_stat = s_dp_part
                    stat_label = "Partial"
                else:
                    s_stat = s_dp_absent
                    stat_label = "Absent"

                dp_rows.append([
                    Paragraph(dp_name,                          s_dp_name),
                    Paragraph(str(dp.get("value") or "—"),      s_dp_val),
                    Paragraph(str(dp.get("year")  or "—"),      s_dp_val),
                    Paragraph(stat_label,                       s_stat),
                ])

            # col 0 wider to handle long data point names without overflow
            dp_tbl = Table(dp_rows, colWidths=[85*mm, 48*mm, 20*mm, 21*mm])
            dp_tbl.setStyle(TableStyle([
                ("BACKGROUND",     (0,0), (-1,0), gray_l),
                ("GRID",           (0,0), (-1,-1), 0.3, gray_m),
                ("PADDING",        (0,0), (-1,-1), 4),
                ("VALIGN",         (0,0), (-1,-1), "TOP"),
                ("ROWBACKGROUNDS", (0,1), (-1,-1), [colors.white, gray_l]),
            ]))
            story.append(dp_tbl)

        tgaps = finding.get("gaps", [])
        if tgaps:
            story.append(Paragraph("Gaps: " + "  ·  ".join(tgaps),
                ParagraphStyle("g", fontSize=7.5, textColor=coral,
                    leftIndent=5, spaceAfter=2, spaceBefore=2)))

        story.append(Spacer(1, 7))

    story.append(HRFlowable(width="100%", thickness=0.4, color=gray_m, spaceBefore=8, spaceAfter=4))
    story.append(Paragraph(
        "Generated by ESG Agentic Layer · Powered by Claude AI · "
        "For review purposes — consult a qualified ESG assurance provider before regulatory submission.",
        s_foot))

    doc.build(story)
    return buf.getvalue()


# ── sidebar ───────────────────────────────────────────────────────────────────

def sidebar():
    with st.sidebar:
        st.markdown("## Configuration")

        key_from_secrets = ""
        try:
            key_from_secrets = st.secrets.get("ANTHROPIC_API_KEY", "")
        except Exception:
            pass
        key_from_env = os.environ.get("ANTHROPIC_API_KEY", "")
        default_key  = key_from_secrets or key_from_env

        if default_key:
            st.success("API key loaded ✓")
            api_key = default_key
        else:
            api_key = st.text_input(
                "Anthropic API key",
                type="password",
                placeholder="sk-ant-...",
                help="Get your key at console.anthropic.com",
            )

        st.divider()
        st.markdown("**Frameworks**")
        st.caption("ESRS E1–E5 · S1–S3 · G1")
        st.markdown("**Output**")
        st.caption("Interactive findings + downloadable PDF with audit trail")
        st.divider()
        st.markdown("**How to add your API key**")
        st.caption("Option 1: paste above")
        st.caption("Option 2: add to `.streamlit/secrets.toml`")
        st.code('ANTHROPIC_API_KEY = "sk-ant-..."', language="toml")
        st.caption("Option 3: environment variable")
        st.code("export ANTHROPIC_API_KEY=sk-ant-...", language="bash")

    return api_key


# ── results display ───────────────────────────────────────────────────────────

def show_results(analysis: dict, doc_text: str = ""):
    score    = analysis.get("overall_csrd_readiness", 0)
    findings = analysis.get("esrs_findings", {})

    full_n   = sum(1 for f in findings.values() if isinstance(f,dict) and f.get("status")=="full")
    part_n   = sum(1 for f in findings.values() if isinstance(f,dict) and f.get("status")=="partial")
    absent_n = sum(1 for f in findings.values() if isinstance(f,dict) and f.get("status")=="absent")

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("CSRD readiness",       f"{score}%")
    c2.metric("Topics fully covered", full_n)
    c3.metric("Partial coverage",     part_n)
    c4.metric("Topics absent",        absent_n)
    st.progress(score / 100)

    tab1, tab2, tab3, tab4 = st.tabs([
        "ESRS findings",
        "Source verification",
        "Gaps & recommendations",
        "Raw JSON",
    ])

    # ── Tab 1: ESRS findings ──────────────────────────────────────────────────
    with tab1:
        for topic, finding in findings.items():
            if not isinstance(finding, dict):
                continue
            status = finding.get("status", "absent")
            icon   = "✅" if status=="full" else ("⚠️" if status=="partial" else "❌")
            with st.expander(f"{icon}  **{topic}**  —  {status.upper()}"):
                narr = finding.get("narrative_summary", "")
                if narr:
                    st.caption(narr)

                dps = finding.get("data_points", {})
                if dps:
                    rows = []
                    for name, dp in dps.items():
                        if isinstance(dp, dict):
                            rows.append({
                                "Data point": name,
                                "Value":  dp.get("value") or "—",
                                "Year":   dp.get("year")  or "—",
                                "Status": (dp.get("status") or "absent").capitalize(),
                                "Source quote": (dp.get("source_quote") or "")[:80] + ("…" if len(dp.get("source_quote") or "") > 80 else ""),
                            })
                    if rows:
                        st.dataframe(pd.DataFrame(rows),
                            use_container_width=True, hide_index=True)

                gps = finding.get("gaps", [])
                if gps:
                    st.markdown("**Gaps:**")
                    for g in gps:
                        st.markdown(f"- {g}")

    # ── Tab 2: Source verification ────────────────────────────────────────────
    with tab2:
        st.markdown("#### Verify extracted data against the source document")
        st.caption(
            "Select any data point below to see the exact text Claude used as its source. "
            "The matched passage is highlighted in context so you can confirm the figure is correct."
        )

        # Build a flat list of all data points that have a source quote
        all_dps = []
        for topic, finding in findings.items():
            if not isinstance(finding, dict):
                continue
            for dp_name, dp in finding.get("data_points", {}).items():
                if not isinstance(dp, dict):
                    continue
                if dp.get("status") == "absent" or not dp.get("source_quote"):
                    continue
                all_dps.append({
                    "topic":       topic,
                    "name":        dp_name,
                    "value":       dp.get("value") or "—",
                    "year":        dp.get("year") or "—",
                    "status":      dp.get("status", "absent"),
                    "source_quote":dp.get("source_quote", ""),
                    "source_page": dp.get("source_page"),
                })

        if not all_dps:
            st.info("No source quotes available. Re-run the analysis — source quotes are extracted automatically.")
        else:
            # Summary verification table
            st.markdown(f"**{len(all_dps)} data points with source references**")

            verify_rows = []
            for dp in all_dps:
                result = find_quote_in_text(doc_text, dp["source_quote"])
                located = "✅ Located" if result and result["found"] else "⚠️ Not located"
                verify_rows.append({
                    "ESRS topic":   dp["topic"],
                    "Data point":   dp["name"],
                    "Value":        dp["value"],
                    "In document":  located,
                    "Source page":  f"~p.{dp['source_page']}" if dp.get("source_page") else "—",
                })
            st.dataframe(
                pd.DataFrame(verify_rows),
                use_container_width=True,
                hide_index=True,
            )

            # Located vs not located counts
            located_n   = sum(1 for r in verify_rows if "Located" in r["In document"] and "Not" not in r["In document"])
            unlocated_n = len(verify_rows) - located_n
            st.caption(f"{located_n} of {len(verify_rows)} quotes located in document text · {unlocated_n} could not be matched (may be paraphrased or reformatted by Claude)")

            st.divider()

            # Interactive drill-down: pick a data point to inspect
            st.markdown("#### Inspect a specific data point")

            dp_labels = [f"{dp['topic'].split('—')[0].strip()} — {dp['name']}" for dp in all_dps]
            selected_label = st.selectbox(
                "Choose a data point to verify",
                options=dp_labels,
                index=0,
            )
            selected_idx  = dp_labels.index(selected_label)
            selected_dp   = all_dps[selected_idx]
            quote         = selected_dp["source_quote"]
            result        = find_quote_in_text(doc_text, quote)

            # Show the data point details
            col_a, col_b, col_c = st.columns(3)
            col_a.metric("Extracted value", selected_dp["value"])
            col_b.metric("Reporting year",  selected_dp["year"])
            col_c.metric("Status", selected_dp["status"].capitalize())

            st.markdown("**Source quote from Claude:**")
            st.info(f'"{quote}"')

            if result and result["found"]:
                snippet  = result["snippet"]
                ms       = result["match_start"]
                me       = result["match_end"]
                approx_p = result.get("approx_page", "?")

                before  = snippet[:ms]
                matched = snippet[ms:me]
                after   = snippet[me:]

                st.markdown(f"**Found in document** (approx. page {approx_p}):")
                st.markdown(
                    f"""<div style="
                        background: var(--background-color, #f9f9f9);
                        border: 1px solid #ccc;
                        border-left: 4px solid #1D9E75;
                        border-radius: 6px;
                        padding: 12px 16px;
                        font-family: monospace;
                        font-size: 0.82rem;
                        line-height: 1.7;
                        white-space: pre-wrap;
                        word-break: break-word;
                    ">...{before}<mark style="background:#FAEEDA;padding:1px 3px;border-radius:3px;">{matched}</mark>{after}...</div>""",
                    unsafe_allow_html=True,
                )

                # Confidence indicator
                match_len = me - ms
                confidence = "High" if match_len > 30 else ("Medium" if match_len > 10 else "Low")
                conf_color = {"High": "🟢", "Medium": "🟡", "Low": "🔴"}[confidence]
                st.caption(f"{conf_color} Match confidence: **{confidence}** · {match_len} characters matched · position {result['char_position']:,} in document")

            elif result and not result["found"]:
                st.warning(
                    "Quote not located verbatim in the extracted text. This can happen when:\n"
                    "- Claude paraphrased rather than copied the exact wording\n"
                    "- The figure spans a table or multi-column layout that extracted differently\n"
                    "- The PDF uses a scanned image for this section\n\n"
                    "**Manual check recommended:** search the original PDF for the value shown above."
                )
                if doc_text:
                    # Offer a keyword search fallback
                    value_str = selected_dp["value"].replace(",", "").strip()
                    fallback  = find_quote_in_text(doc_text, value_str, context_chars=200)
                    if fallback and fallback["found"]:
                        st.markdown("**Fallback — value found at this location:**")
                        snip = fallback["snippet"]
                        ms2, me2 = fallback["match_start"], fallback["match_end"]
                        st.markdown(
                            f"""<div style="
                                border: 1px solid #ccc;
                                border-left: 4px solid #EF9F27;
                                border-radius: 6px;
                                padding: 12px 16px;
                                font-family: monospace;
                                font-size: 0.82rem;
                                line-height: 1.7;
                                white-space: pre-wrap;
                                word-break: break-word;
                            ">...{snip[:ms2]}<mark style="background:#FAEEDA;padding:1px 3px;border-radius:3px;">{snip[ms2:me2]}</mark>{snip[me2:]}...</div>""",
                            unsafe_allow_html=True,
                        )
            else:
                st.info("Enter a quote to search the document.")

            # Full document text search box
            st.divider()
            st.markdown("#### Search the full document text")
            search_term = st.text_input(
                "Search term",
                placeholder="e.g.  24,850  or  Scope 1  or  tCO2e",
                help="Search the raw extracted text of the uploaded document",
            )
            if search_term and doc_text:
                hits = []
                lower_doc = doc_text.lower()
                lower_term = search_term.lower()
                pos = 0
                while True:
                    idx = lower_doc.find(lower_term, pos)
                    if idx == -1 or len(hits) >= 10:
                        break
                    hits.append(idx)
                    pos = idx + 1

                if hits:
                    st.success(f"Found **{len(hits)}** occurrence(s){' (showing first 10)' if len(hits)==10 else ''}")
                    for i, hit_pos in enumerate(hits, 1):
                        ctx_start = max(0, hit_pos - 150)
                        ctx_end   = min(len(doc_text), hit_pos + len(search_term) + 150)
                        ctx       = doc_text[ctx_start:ctx_end]
                        ms3 = hit_pos - ctx_start
                        me3 = ms3 + len(search_term)
                        approx_p2 = hit_pos // 3000 + 1
                        with st.expander(f"Match {i} — approx. page {approx_p2}"):
                            st.markdown(
                                f"""<div style="
                                    border-left: 3px solid #1D9E75;
                                    padding: 8px 12px;
                                    font-family: monospace;
                                    font-size: 0.82rem;
                                    line-height: 1.6;
                                    white-space: pre-wrap;
                                    word-break: break-word;
                                ">...{ctx[:ms3]}<mark style="background:#E1F5EE;padding:1px 3px;border-radius:3px;font-weight:600;">{ctx[ms3:me3]}</mark>{ctx[me3:]}...</div>""",
                                unsafe_allow_html=True,
                            )
                else:
                    st.error(f'"{search_term}" not found in the document text.')

    # ── Tab 3: Gaps & recommendations ────────────────────────────────────────
    with tab3:
        col_a, col_b = st.columns(2)
        with col_a:
            st.markdown("#### Key strengths")
            for s in analysis.get("key_strengths", []):
                st.success(s, icon="✅")
        with col_b:
            st.markdown("#### Critical gaps")
            for g in analysis.get("critical_gaps", []):
                st.error(g, icon="❌")

        st.markdown("#### Recommendations")
        for i, r in enumerate(analysis.get("recommendations", []), 1):
            st.info(f"**{i}.** {r}", icon="💡")

        mat = analysis.get("materiality_topics", [])
        if mat:
            st.markdown("#### Most material topics")
            st.write("  ·  ".join(mat))

    # ── Tab 4: Raw JSON ───────────────────────────────────────────────────────
    with tab4:
        st.json(analysis)


# ── main ──────────────────────────────────────────────────────────────────────

def main():
    api_key = sidebar()

    st.title("🌿 ESG Report Generator")
    st.caption(
        "Upload any corporate PDF — annual report, sustainability report, or supplier audit — "
        "and get a CSRD-ready ESG compliance analysis mapped to all ESRS topics."
    )
    st.divider()

    uploaded = st.file_uploader(
        "Upload a PDF document",
        type=["pdf"],
        help="Annual reports, sustainability reports, integrated reports, supplier audits",
    )

    if not uploaded:
        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown("**Environmental (E1–E5)**")
            st.caption("Climate change, pollution, water, biodiversity, circular economy")
        with c2:
            st.markdown("**Social (S1–S3)**")
            st.caption("Own workforce, value chain workers, affected communities")
        with c3:
            st.markdown("**Governance (G1)**")
            st.caption("Anti-corruption, data privacy, board structure")
        return

    if not api_key:
        st.warning("Please enter your Anthropic API key in the sidebar to run the analysis.")
        return

    st.success(f"Loaded: **{uploaded.name}** ({uploaded.size / 1024:.0f} KB)")

    if st.button("Run ESG analysis", type="primary"):
        with st.spinner("Reading PDF..."):
            try:
                raw_bytes = uploaded.read()
                text = extract_pdf_text(raw_bytes)
            except Exception as e:
                st.error(f"Could not read PDF: {e}")
                return

        if len(text.strip()) < 50:
            st.error(
                "No readable text extracted. The PDF may be image-only or password-protected. "
                "Try saving as a text-based PDF."
            )
            return

        st.caption(f"Extracted {len(text.split()):,} words · {len(text):,} characters")

        with st.spinner("Analysing ESG data with Claude — typically 30–60 seconds for a full report..."):
            try:
                analysis = call_claude(text, api_key)
            except anthropic.AuthenticationError:
                st.error("Invalid API key. Check your key at console.anthropic.com → API Keys.")
                return
            except anthropic.RateLimitError:
                st.error("Rate limit reached. Wait 60 seconds and try again.")
                return
            except json.JSONDecodeError as e:
                st.error(f"Claude returned invalid JSON: {e}")
                return
            except Exception as e:
                st.error(f"Analysis error: {e}")
                return

        with st.spinner("Generating PDF report..."):
            try:
                pdf_out = build_pdf(analysis)
            except Exception as e:
                st.warning(f"PDF generation failed ({e}) — results still shown below.")
                pdf_out = None

        st.session_state["analysis"]  = analysis
        st.session_state["pdf_out"]   = pdf_out
        st.session_state["doc_text"]  = text        # store for source verification

    if "analysis" in st.session_state:
        analysis = st.session_state["analysis"]
        pdf_out  = st.session_state.get("pdf_out")
        doc_text = st.session_state.get("doc_text", "")

        company = analysis.get("company_name", "Unknown")
        period  = analysis.get("reporting_period", "")

        st.divider()
        st.subheader(f"Results — {company} {period}")

        if pdf_out:
            st.download_button(
                label="⬇ Download PDF report",
                data=pdf_out,
                file_name=f"ESG_{company.replace(' ','_')}_{datetime.now().strftime('%Y%m%d')}.pdf",
                mime="application/pdf",
                type="primary",
            )

        show_results(analysis, doc_text)


if __name__ == "__main__":
    main()
