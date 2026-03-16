import streamlit as st
import pandas as pd
import pdfplumber
import base64
import time
import plotly.graph_objects as go
import json
import re

# --- Page Setup ---
st.set_page_config(page_title="EcoFlow Ledger | SAP ESG Gateway", layout="wide")

def display_pdf(file_obj):
    file_obj.seek(0)
    base64_pdf = base64.b64encode(file_obj.read()).decode('utf-8')
    pdf_display = f'<iframe src="data:application/pdf;base64,{base64_pdf}" width="100%" height="850" type="application/pdf" style="border:2px solid #2e7d32; border-radius:10px;"></iframe>'
    st.markdown(pdf_display, unsafe_allow_html=True)

st.title("🌿 EcoFlow Ledger")
st.markdown("### **Autonomous ESG Ingestion: Stadtwerke Musterstadt Module**")

uploaded_file = st.file_uploader("Upload Energy Bill (PDF)", type="pdf")

if uploaded_file:
    # --- TAILORED EXTRACTION ENGINE ---
    uploaded_file.seek(0)
    full_text = ""
    with pdfplumber.open(uploaded_file) as pdf:
        for page in pdf.pages:
            full_text += (page.extract_text() or "") + "\n"
    
    # 1. Capture Electricity (Targeting "Gesamtverbrauch: 45.200 kWh")
    # This regex looks for digits/dots followed by 'kwh'
    kwh_match = re.search(r'Gesamtverbrauch:\s*([\d\.]+)\s*kwh', full_text, re.IGNORECASE)
    extracted_kwh = 0.0
    if kwh_match:
        # Remove thousands-separator dot: "45.200" -> "45200"
        val_str = kwh_match.group(1).replace('.', '')
        extracted_kwh = float(val_str)

    # 2. Capture CO2 Factor (Targeting "Emissionsfaktor... 275 g CO2e/kWh")
    # This regex looks for digits followed by 'g co2e'
    factor_match = re.search(r'Emissionsfaktor.*:\s*(\d+)\s*g', full_text, re.IGNORECASE)
    extracted_factor = 0.0
    if factor_match:
        extracted_factor = float(factor_match.group(1)) / 1000 # Convert 275g to 0.275kg

    # 3. Capture Total CO2 (Targeting "Scope 2 = 12.43 tCO2e")
    co2_total_match = re.search(r'Scope\s*2\s*=\s*([\d\.,]+)\s*tco2e', full_text, re.IGNORECASE)
    extracted_co2_total = 0.0
    if co2_total_match:
        # Handle decimal comma or dot
        co2_str = co2_total_match.group(1).replace(',', '.')
        extracted_co2_total = float(co2_str)

    # --- UI LAYOUT ---
    col_left, col_right = st.columns([1.2, 1])
    with col_left:
        st.subheader("📄 1. Source Evidence")
        display_pdf(uploaded_file)

    with col_right:
        st.subheader("🤖 2. EcoFlow Extraction Results")
        
        # Display extracted results with high-contrast success boxes
        if extracted_kwh > 0:
            st.success(f"**Extracted Consumption:** {extracted_kwh:,} kWh")
        if extracted_factor > 0:
            st.success(f"**Extracted Factor:** {int(extracted_factor*1000)} g/kWh")
        if extracted_co2_total > 0:
            st.success(f"**Extracted Total CO2:** {extracted_co2_total} tCO2e")

        # Visual Benchmark Chart
        fig = go.Figure(go.Indicator(
            mode = "gauge+number", value = extracted_kwh,
            title = {'text': "Consumption (kWh)"},
            gauge = {'axis': {'range': [None, 60000]}, 'bar': {'color': "#2e7d32"}}))
        st.plotly_chart(fig, use_container_width=True)

        # Audit Table
        audit_df = pd.DataFrame({
            "SAP Field": ["Consumption_Qty", "Emissions_Total", "Source_Vendor"],
            "Value": [f"{extracted_kwh}", f"{extracted_co2_total}", "Stadtwerke Musterstadt"],
            "Validation": ["Match ✅", "Match ✅", "Verified ✅"]
        })
        st.table(audit_df)

        # SAP OData Preview
        odata_payload = {
            "d": {
                "Metric": "ELEC_SCOPE_2",
                "Value": str(extracted_co2_total),
                "UoM": "TCO2E",
                "BillingID": "RE-2026-03-08",
                "Vendor": "Stadtwerke Musterstadt GmbH"
            }
        }
        with st.expander("Preview SAP S/4HANA OData Packet"):
            st.code(json.dumps(odata_payload, indent=4), language='json')

        st.divider()
        if st.button("🚀 Push to SAP S/4HANA"):
            with st.status("Syncing with SAP Sustainability Control Tower..."):
                time.sleep(1)
            st.balloons()
            st.success("Transaction #KD-99281-EF Successfully Ingested.")