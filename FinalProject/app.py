"""
USAspending Database Explorer - Streamlit Demo
Live PostgreSQL Database: data_store_api (1.55 TB Archive)
"""

import os
import tempfile
import streamlit as st
import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
import altair as alt

# ---------------------------------------------------------
# Page Configuration & Styling
# ---------------------------------------------------------
st.set_page_config(
    page_title="USAspending Federal Database Explorer",
    page_icon="🇺🇸",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
    .metric-box {
        background-color: #1e2129;
        border: 1px solid #343a40;
        border-radius: 10px;
        padding: 15px 18px;
        margin-bottom: 15px;
    }
    .metric-title {
        font-size: 0.82rem;
        color: #888;
        text-transform: uppercase;
        letter-spacing: 0.05em;
    }
    .metric-val {
        font-size: 1.6rem;
        font-weight: 700;
        color: #4da6ff;
        margin-top: 4px;
    }
    .metric-sub {
        font-size: 0.8rem;
        color: #aaa;
    }
    .callout-box {
        background-color: #172a3a;
        border-left: 4px solid #0099ff;
        border-radius: 6px;
        padding: 14px 18px;
        margin-bottom: 18px;
        color: #e0e0e0;
        font-size: 0.92rem;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------
# Database Connection
# ---------------------------------------------------------
def _get_config(key: str, default: str | None = None) -> str | None:
    """Read config from Streamlit Secrets first, then environment variables, then default."""
    try:
        if key in st.secrets:
            val = st.secrets[key]
            return str(val) if val is not None else default
    except Exception:
        pass
    return os.getenv(key, default)


def _write_ssl_root_cert(pem_text: str | None) -> str | None:
    """Persist an optional inline PEM certificate from Secrets so libpq can verify-ca."""
    if not pem_text or not pem_text.strip():
        return None
    cert_path = os.path.join(tempfile.gettempdir(), "usaspending_server_ca.crt")
    with open(cert_path, "w", encoding="utf-8") as fh:
        fh.write(pem_text.strip() + "\n")
    os.chmod(cert_path, 0o600)
    return cert_path


DB_URI = _get_config("DB_URI")
DB_HOST = _get_config("DB_HOST", "192.168.8.232")
DB_PORT = int(_get_config("DB_PORT", "5432") or "5432")
DB_USER = _get_config("DB_USER", "root")
DB_PASSWORD = _get_config("DB_PASSWORD", "password")
DB_NAME = _get_config("DB_NAME", "data_store_api")
DB_SSLMODE = _get_config("DB_SSLMODE", "prefer")
DB_SSLROOTCERT_PEM = _get_config("DB_SSLROOTCERT_PEM")


@st.cache_resource
def get_engine():
    target = DB_URI or URL.create(
        "postgresql+psycopg2",
        username=DB_USER,
        password=DB_PASSWORD,
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
    )
    connect_args: dict[str, object] = {
        "options": "-c statement_timeout=15000",
        "connect_timeout": 10,
    }
    if DB_SSLMODE:
        connect_args["sslmode"] = DB_SSLMODE
    cert_path = _write_ssl_root_cert(DB_SSLROOTCERT_PEM)
    if cert_path:
        connect_args["sslrootcert"] = cert_path

    return create_engine(
        target,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        pool_recycle=1800,
        connect_args=connect_args,
    )


engine = get_engine()


def _table_ready(conn, regclass_name: str) -> bool:
    return conn.execute(text("SELECT to_regclass(:name) IS NOT NULL;"), {"name": regclass_name}).scalar() or False


def _index_ready(conn, index_name: str) -> bool:
    return conn.execute(
        text("SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'rpt' AND c.relname = :idx;"),
        {"idx": index_name},
    ).scalar() is not None


# ---------------------------------------------------------
# Cached Query Functions
# ---------------------------------------------------------
@st.cache_data(ttl=86400)
def load_db_summary():
    with engine.connect() as conn:
        totals_row = conn.execute(
            text("SELECT sum(federal_action_obligation) AS total_obl, sum(counts) AS total_awards FROM rpt.summary_state_view;")
        ).fetchone()
        total_obl = totals_row[0] if totals_row else 0
        total_awards = totals_row[1] if totals_row else 0

        total_agencies = conn.execute(text("SELECT count(*) FROM public.toptier_agency;")).scalar() or 0
        total_recipients = conn.execute(
            text("SELECT reltuples::bigint FROM pg_class WHERE relname = 'recipient_lookup';")
        ).scalar() or 0
        total_tables = conn.execute(
            text("SELECT count(*) FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog', 'information_schema');")
        ).scalar() or 0

    return {
        "total_obligation": float(total_obl or 0),
        "total_awards": int(total_awards or 0),
        "total_agencies": int(total_agencies or 0),
        "total_recipients": int(total_recipients or 0),
        "total_tables": int(total_tables or 0),
    }


@st.cache_data(ttl=86400)
def load_top_agencies():
    with engine.connect() as conn:
        if _table_ready(conn, "rpt.app_agency_stats"):
            query = """
            SELECT agency_name, award_count, total_obligation
            FROM rpt.app_agency_stats
            ORDER BY total_obligation DESC;
            """
            df = pd.read_sql(query, conn)
            df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
            df["award_count"] = pd.to_numeric(df["award_count"], errors="coerce").fillna(0).astype(int)
            return df

        query = """
        WITH latest AS (
            SELECT fiscal_year, max(fiscal_period) AS max_period
            FROM public.reporting_agency_overview
            GROUP BY fiscal_year
        )
        SELECT
            ta.name AS agency_name,
            COALESCE(sum(rao.linked_procurement_awards + rao.linked_assistance_awards), 0) AS award_count,
            COALESCE(sum(rao.total_dollars_obligated_gtas), 0.0) AS total_obligation
        FROM public.reporting_agency_overview rao
        JOIN latest l ON rao.fiscal_year = l.fiscal_year AND rao.fiscal_period = l.max_period
        JOIN public.toptier_agency ta ON rao.toptier_code = ta.toptier_code
        GROUP BY ta.name
        ORDER BY total_obligation DESC;
        """
        df = pd.read_sql(query, conn)
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def _fetch_agency_spending_by_year(fiscal_year: int):
    query = """
    SELECT agency_name, award_count, total_obligation
    FROM rpt.app_agency_fy_spending
    WHERE fiscal_year = :fy
    ORDER BY total_obligation DESC;
    """
    with engine.connect() as conn:
        df = pd.read_sql(text(query), conn, params={"fy": int(fiscal_year)})
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        df["award_count"] = pd.to_numeric(df["award_count"], errors="coerce").fillna(0).astype(int)
        return df


@st.cache_data(ttl=86400)
def load_fiscal_year_trends():
    query = """
    SELECT
        fiscal_year::text AS fiscal_year_str,
        fiscal_year,
        sum(counts) AS award_count,
        sum(federal_action_obligation) AS total_obligation
    FROM rpt.summary_state_view
    WHERE fiscal_year IS NOT NULL AND fiscal_year >= 2013 AND fiscal_year <= 2026
    GROUP BY fiscal_year
    ORDER BY fiscal_year ASC;
    """
    with engine.connect() as conn:
        df = pd.read_sql(query, conn)
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def load_agency_assistance_programs(agency_name: str):
    with engine.connect() as conn:
        if not _table_ready(conn, "rpt.app_agency_cfda"):
            return pd.DataFrame(columns=["cfda_number", "cfda_title", "transaction_count", "total_obligation"])
        df = pd.read_sql(
            text("""
            SELECT cfda_number, cfda_title, transaction_count, total_obligation
            FROM rpt.app_agency_cfda
            WHERE agency_name = :agency
            ORDER BY total_obligation DESC
            LIMIT 25;
            """),
            conn,
            params={"agency": agency_name},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def load_agency_procurement_industries(agency_name: str):
    with engine.connect() as conn:
        if not _table_ready(conn, "rpt.app_agency_naics"):
            return pd.DataFrame(columns=["naics_code", "naics_description", "transaction_count", "total_obligation"])
        df = pd.read_sql(
            text("""
            SELECT naics_code, naics_description, transaction_count, total_obligation
            FROM rpt.app_agency_naics
            WHERE agency_name = :agency
            ORDER BY total_obligation DESC
            LIMIT 25;
            """),
            conn,
            params={"agency": agency_name},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def load_cfda_reference(cfda_number: str):
    if not cfda_number or cfda_number == "UNCLASSIFIED":
        return None
    with engine.connect() as conn:
        try:
            df = pd.read_sql(
                text("""
                SELECT program_number, program_title, popular_name, federal_agency,
                       "authorization" AS auth_law,
                       objectives, types_of_assistance, uses_and_use_restrictions,
                       applicant_eligibility, beneficiary_eligibility, formula_and_matching_requirements,
                       account_identification, obligations, website_address, url
                FROM public.references_cfda
                WHERE program_number = :num
                LIMIT 1;
                """),
                conn,
                params={"num": str(cfda_number).strip()},
            )
            return df.iloc[0].to_dict() if not df.empty else None
        except Exception:
            return None


@st.cache_data(ttl=86400)
def _fetch_cfda_fy(cfda_number: str):
    with engine.connect() as conn:
        df = pd.read_sql(
            text("""
            SELECT fiscal_year::text AS fiscal_year_str, fiscal_year, tx_count, total_obligation
            FROM rpt.app_cfda_by_fy
            WHERE cfda_number = :num
            ORDER BY fiscal_year ASC;
            """),
            conn,
            params={"num": cfda_number},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def _fetch_cfda_states(cfda_number: str):
    with engine.connect() as conn:
        df = pd.read_sql(
            text("""
            SELECT pop_state_code, pop_state_name, tx_count, total_obligation
            FROM rpt.app_cfda_by_state
            WHERE cfda_number = :num
            ORDER BY total_obligation DESC
            LIMIT 20;
            """),
            conn,
            params={"num": cfda_number},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def _fetch_cfda_counties(cfda_number: str):
    with engine.connect() as conn:
        df = pd.read_sql(
            text("""
            SELECT pop_county_name, pop_state_code, tx_count, total_obligation
            FROM rpt.app_cfda_top_counties
            WHERE cfda_number = :num
            ORDER BY total_obligation DESC
            LIMIT 25;
            """),
            conn,
            params={"num": cfda_number},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def _fetch_subtier_fy(subtier_name: str):
    with engine.connect() as conn:
        df = pd.read_sql(
            text("""
            SELECT fiscal_year::text AS fiscal_year_str, fiscal_year, award_count, total_obligation
            FROM rpt.app_subtier_fy_spending
            WHERE subtier_name = :sub
            ORDER BY fiscal_year ASC;
            """),
            conn,
            params={"sub": subtier_name},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=86400)
def _fetch_subtier_recipients(subtier_name: str):
    with engine.connect() as conn:
        df = pd.read_sql(
            text("""
            SELECT recipient_name, award_count, total_obligation
            FROM rpt.app_subtier_top_recipients
            WHERE subtier_name = :sub
            ORDER BY total_obligation DESC
            LIMIT 20;
            """),
            conn,
            params={"sub": subtier_name},
        )
        df["total_obligation"] = pd.to_numeric(df["total_obligation"], errors="coerce").fillna(0.0)
        return df


@st.cache_data(ttl=3600)
def load_subawards_by_award(award_id: int):
    with engine.connect() as conn:
        try:
            df = pd.read_sql(
                text("""
                SELECT subaward_number, sub_awardee_or_recipient_legal AS sub_recipient,
                       subaward_amount, sub_action_date,
                       sub_place_of_perform_city_name AS city,
                       sub_place_of_perform_state_code AS state,
                       subaward_description
                FROM rpt.subaward_search
                WHERE award_id = :aid
                LIMIT 200;
                """),
                conn,
                params={"aid": int(award_id)},
            )
            df["subaward_amount"] = pd.to_numeric(df["subaward_amount"], errors="coerce").fillna(0.0)
            return df.sort_values("subaward_amount", ascending=False).head(100).reset_index(drop=True)
        except Exception:
            return pd.DataFrame()


@st.cache_data(ttl=3600)
def load_subawards_by_cfda(cfda_number: str):
    with engine.connect() as conn:
        try:
            df = pd.read_sql(
                text("""
                SELECT awardee_or_recipient_legal AS prime_recipient,
                       sub_awardee_or_recipient_legal AS sub_recipient,
                       subaward_amount, sub_action_date,
                       sub_place_of_perform_state_code AS state,
                       subaward_description
                FROM rpt.subaward_search
                WHERE cfda_number = :num AND subaward_amount > 0
                LIMIT 200;
                """),
                conn,
                params={"num": cfda_number},
            )
            df["subaward_amount"] = pd.to_numeric(df["subaward_amount"], errors="coerce").fillna(0.0)
            return df.sort_values("subaward_amount", ascending=False).head(25).reset_index(drop=True)
        except Exception:
            return pd.DataFrame()


@st.cache_data(ttl=3600)
def load_subawards_by_subtier(subtier_name: str):
    with engine.connect() as conn:
        try:
            df = pd.read_sql(
                text("""
                SELECT awardee_or_recipient_legal AS prime_recipient,
                       sub_awardee_or_recipient_legal AS sub_recipient,
                       subaward_amount, sub_action_date,
                       sub_place_of_perform_state_code AS state,
                       subaward_description
                FROM rpt.subaward_search
                WHERE awarding_subtier_agency_name = :sub AND subaward_amount > 0
                LIMIT 200;
                """),
                conn,
                params={"sub": subtier_name},
            )
            df["subaward_amount"] = pd.to_numeric(df["subaward_amount"], errors="coerce").fillna(0.0)
            return df.sort_values("subaward_amount", ascending=False).head(25).reset_index(drop=True)
        except Exception:
            return pd.DataFrame()


def load_award_transaction_details(award_id: int):
    with engine.connect() as conn:
        try:
            fabs_df = pd.read_sql(
                text("""
                SELECT
                    transaction_id,
                    modification_number,
                    action_date,
                    federal_action_obligation,
                    cfda_number,
                    REPLACE(cfda_title, '_', ' ') AS cfda_title,
                    pop_county_name,
                    pop_state_name,
                    pop_state_code,
                    pop_city_name,
                    pop_zip5,
                    federal_accounts
                FROM rpt.transaction_search_fabs
                WHERE award_id = :aid
                LIMIT 200;
                """),
                conn,
                params={"aid": int(award_id)},
            )
        except Exception:
            fabs_df = pd.DataFrame()
        try:
            fpds_df = pd.read_sql(
                text("""
                SELECT
                    transaction_id,
                    modification_number,
                    action_date,
                    federal_action_obligation,
                    naics_code,
                    naics_description,
                    product_or_service_code,
                    product_or_service_description,
                    awarding_office_name,
                    type_of_contract_pric_desc,
                    extent_competed,
                    transaction_description
                FROM rpt.transaction_search_fpds
                WHERE award_id = :aid
                LIMIT 200;
                """),
                conn,
                params={"aid": int(award_id)},
            )
        except Exception:
            fpds_df = pd.DataFrame()
        if not fabs_df.empty:
            fabs_df["federal_action_obligation"] = pd.to_numeric(fabs_df["federal_action_obligation"], errors="coerce").fillna(0.0)
            fabs_df = fabs_df.sort_values("action_date", ascending=False)
        if not fpds_df.empty:
            fpds_df["federal_action_obligation"] = pd.to_numeric(fpds_df["federal_action_obligation"], errors="coerce").fillna(0.0)
            fpds_df = fpds_df.sort_values("action_date", ascending=False)
        return fabs_df, fpds_df


@st.cache_data(ttl=600)
def load_all_tables():
    query = """
    SELECT table_schema || '.' || table_name AS full_table_name,
           table_schema,
           table_name
    FROM information_schema.tables
    WHERE table_schema IN ('rpt', 'public', 'raw', 'int')
    ORDER BY table_schema, table_name;
    """
    with engine.connect() as conn:
        return pd.read_sql(query, conn)


# ---------------------------------------------------------
# Navigation & Reusable Inspector Helpers
# ---------------------------------------------------------
NAV_OPTIONS = [
    "📊 Executive Overview",
    "🏛️ Agency Spending",
    "🏢 Recipient & Vendor Intelligence",
    "🔍 Award Search & Line-Item Inspector",
    "🗄️ Database Tables & Schema Browser",
]

defaults = {
    "nav_view": NAV_OPTIONS[0],
    "selected_fy": None,
    "selected_agency": None,
    "selected_subtier": None,
    "selected_cfda": None,
    "selected_cfda_title": None,
    "selected_recipient": None,
    "selected_award_id": None,
    "widget_ver": 0,
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v
if st.session_state["nav_view"] not in NAV_OPTIONS:
    st.session_state["nav_view"] = NAV_OPTIONS[0]

# Apply deferred cross-page updates before sidebar/page widgets instantiate
for pending_key, target_key in [
    ("_pending_nav_view", "nav_view"),
    ("_pending_agency", "selected_agency"),
    ("_pending_subtier", "selected_subtier"),
    ("_pending_cfda", "selected_cfda"),
    ("_pending_cfda_title", "selected_cfda_title"),
    ("_pending_recipient", "selected_recipient"),
    ("_pending_award_id", "selected_award_id"),
]:
    if pending_key in st.session_state:
        st.session_state[target_key] = st.session_state.pop(pending_key)


def _navigate_to(target_view, *, agency=None, subtier=None, cfda=None, cfda_title=None, recipient=None, award_id=None, clear_drill=False):
    st.session_state["_pending_nav_view"] = target_view
    if agency is not None:
        st.session_state["_pending_agency"] = agency
    if clear_drill:
        st.session_state["_pending_subtier"] = subtier
        st.session_state["_pending_cfda"] = cfda
        st.session_state["_pending_cfda_title"] = cfda_title
    else:
        if subtier is not None:
            st.session_state["_pending_subtier"] = subtier
        if cfda is not None:
            st.session_state["_pending_cfda"] = cfda
        if cfda_title is not None:
            st.session_state["_pending_cfda_title"] = cfda_title
    if recipient is not None:
        st.session_state["_pending_recipient"] = recipient
    if award_id is not None:
        st.session_state["_pending_award_id"] = int(award_id)
    st.session_state["widget_ver"] += 1
    st.rerun()


def _clear_agency_drilldowns():
    st.session_state["selected_subtier"] = None
    st.session_state["selected_cfda"] = None
    st.session_state["selected_cfda_title"] = None
    st.session_state["widget_ver"] += 1


def _render_cfda_metadata_card(cfda_num: str):
    """Render official SAM.gov Assistance Listing profile from public.references_cfda."""
    ref = load_cfda_reference(cfda_num)
    if not ref:
        return
    with st.expander(f"📘 Official SAM.gov Assistance Listing: CFDA {ref['program_number']} — {ref['program_title']}", expanded=True):
        m1, m2 = st.columns(2)
        m1.write(f"**Popular Name:** {ref.get('popular_name') or 'N/A'}")
        m1.write(f"**Federal Agency:** {ref.get('federal_agency') or 'N/A'}")
        m2.write(f"**Assistance Types:** {ref.get('types_of_assistance') or 'N/A'}")
        m2.write(f"**Authorization:** {ref.get('auth_law') or 'N/A'}")
        if ref.get("objectives"):
            st.markdown(f"**Program Objectives:** {ref['objectives']}")
        if ref.get("beneficiary_eligibility"):
            st.markdown(f"**Who Receives the Funds (Beneficiary Eligibility):** {ref['beneficiary_eligibility']}")
        if ref.get("applicant_eligibility"):
            st.markdown(f"**Applicant Eligibility:** {ref['applicant_eligibility']}")
        links = []
        if ref.get("url"):
            links.append(f"[SAM.gov Listing]({ref['url']})")
        if ref.get("website_address"):
            links.append(f"[Agency Program Website]({ref['website_address']})")
        if links:
            st.markdown(" &nbsp;|&nbsp; ".join(links))


def _render_award_inspector(selected_row):
    """Render detailed prime metadata, CFDA/Privacy breakdown, FABS/FPDS transactions, and sub-awards."""
    award_db_id = int(selected_row["award_id"])
    fabs_tx, fpds_tx = load_award_transaction_details(award_db_id)
    sub_df = load_subawards_by_award(award_db_id)

    st.markdown(f"### Award: `{selected_row['display_award_id'] or award_db_id}` *(Internal ID: {award_db_id})*")

    c_meta1, c_meta2, c_meta3 = st.columns(3)
    c_meta1.metric("Total Obligation", f"${float(selected_row['total_obligation']):,.2f}")
    c_meta1.write(f"**Agency:** {selected_row['awarding_toptier_agency_name']}")
    if selected_row.get("awarding_subtier_agency_name"):
        c_meta1.write(f"**Sub-Tier Bureau:** {selected_row['awarding_subtier_agency_name']}")
    c_meta1.write(f"**Recipient:** `{selected_row['recipient_name']}`")

    type_desc = selected_row["type_description"]
    if not type_desc and not fabs_tx.empty:
        type_desc = f"Financial Assistance (CFDA {fabs_tx.iloc[0]['cfda_number']})"
    elif not type_desc and not fpds_tx.empty:
        type_desc = "Procurement Contract"

    c_meta2.write(f"**Award Type:** {type_desc or 'Not Specified'}")
    c_meta2.write(f"**Action Date:** {selected_row['action_date']} (FY {selected_row['fiscal_year']})")

    if not fabs_tx.empty:
        first_fabs = fabs_tx.iloc[0]
        c_meta3.write(f"**Assistance Program (CFDA):** `{first_fabs['cfda_number']}` {first_fabs['cfda_title']}")
        place_str = f"{first_fabs['pop_county_name'] or ''}, {first_fabs['pop_state_name'] or ''}".strip(", ")
        c_meta3.write(f"**Place of Performance:** {place_str or 'Multiple / National'}")
    elif not fpds_tx.empty:
        first_fpds = fpds_tx.iloc[0]
        c_meta3.write(f"**Industry (NAICS):** `{first_fpds['naics_code']}` {first_fpds['naics_description']}")
        c_meta3.write(f"**Product/Service:** `{first_fpds['product_or_service_code']}` {first_fpds['product_or_service_description']}")

    desc_text = selected_row["description"]
    if not desc_text or str(desc_text).strip() == "":
        if not fpds_tx.empty and fpds_tx.iloc[0].get("transaction_description"):
            desc_text = f"[From Contract Transaction]: {fpds_tx.iloc[0]['transaction_description']}"
        elif not fabs_tx.empty and fabs_tx.iloc[0].get("cfda_title"):
            desc_text = f"[From Assistance Program]: {fabs_tx.iloc[0]['cfda_title']}"

    st.markdown("**Award Description:**")
    st.info(desc_text if desc_text else "No award description text recorded.")

    if selected_row["recipient_name"] in ("MULTIPLE RECIPIENTS", "REDACTED DUE TO PII"):
        st.markdown(
            """
            <div class="callout-box">
                <strong>🔒 Citizen Privacy Protection (Privacy Act of 1974 / 5 U.S.C. § 552a):</strong><br>
                Individual citizen names and personal banking details are legally anonymized at the source before publication.
                Below, we surface the highest available granularity in the archive: <strong>State & County geographic disbursements</strong>,
                <strong>Treasury Trust Fund codes</strong>, official <strong>CFDA Beneficiary Eligibility</strong>, and any <strong>Sub-Awardees</strong>.
            </div>
            """,
            unsafe_allow_html=True,
        )

    # Show official SAM.gov CFDA metadata when available
    if not fabs_tx.empty and fabs_tx.iloc[0].get("cfda_number"):
        _render_cfda_metadata_card(str(fabs_tx.iloc[0]["cfda_number"]))

    # Downstream Sub-Awards (named sub-recipients!)
    if not sub_df.empty:
        st.markdown(f"#### 🤝 Downstream Sub-Awards & Named Sub-Recipients ({len(sub_df)} records shown)")
        st.dataframe(
            sub_df.style.format({"subaward_amount": "${:,.2f}"}),
            width="stretch",
            hide_index=True,
        )
    elif selected_row["recipient_name"] == "MULTIPLE RECIPIENTS":
        st.caption("ℹ️ No pass-through commercial/organizational sub-awards exist on this award ID (`rpt.subaward_search` is empty for direct citizen benefit payouts).")

    # FABS transactions & geographic breakdown
    if not fabs_tx.empty:
        st.markdown(f"#### 📋 Assistance Program Breakdown & Geographic Distribution ({len(fabs_tx)} FABS records loaded)")
        first_fabs = fabs_tx.iloc[0]
        fed_accs = first_fabs.get("federal_accounts")
        if isinstance(fed_accs, list) and len(fed_accs) > 0:
            acc_info = ", ".join([f"{a.get('account_title', '')} (Code: {a.get('federal_account_code', '')})" for a in fed_accs])
            st.write(f"🏛️ **Treasury Funding Account:** `{acc_info}`")

        # Geographic summary chart if award spans multiple states/counties
        geo_df = fabs_tx.copy()
        geo_df["location"] = (
            geo_df["pop_county_name"].fillna("").astype(str).str.strip()
            + ", "
            + geo_df["pop_state_code"].fillna(geo_df["pop_state_name"].fillna("")).astype(str).str.strip()
        ).str.strip(", ")
        geo_df = geo_df[geo_df["location"] != ""]
        if geo_df["location"].nunique() > 1:
            geo_agg = (
                geo_df.groupby("location", as_index=False)
                .agg(total_obligation=("federal_action_obligation", "sum"), transactions=("transaction_id", "count"))
                .sort_values("total_obligation", ascending=False)
                .head(15)
            )
            geo_chart = (
                alt.Chart(geo_agg)
                .mark_bar(color="#008080")
                .encode(
                    x=alt.X("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                    y=alt.Y("location:N", sort="-x", title="County / State", axis=alt.Axis(labelLimit=300)),
                    tooltip=["location:N", alt.Tooltip("total_obligation:Q", format="$,.2f"), alt.Tooltip("transactions:Q", format=",")],
                )
                .properties(height=max(220, min(420, len(geo_agg) * 28)))
            )
            st.altair_chart(geo_chart, width="stretch")

        st.dataframe(
            fabs_tx[["transaction_id", "modification_number", "action_date", "cfda_number", "cfda_title", "pop_county_name", "pop_state_name", "federal_action_obligation"]].style.format(
                {"federal_action_obligation": "${:,.2f}"}
            ),
            width="stretch",
            hide_index=True,
        )

    # FPDS procurement transactions
    if not fpds_tx.empty:
        st.markdown(f"#### 🏭 Procurement Contract Modifications & Line Items ({len(fpds_tx)} FPDS records loaded)")
        first_fpds = fpds_tx.iloc[0]
        p_c1, p_c2 = st.columns(2)
        p_c1.write(f"🏢 **Awarding Contracting Office:** {first_fpds['awarding_office_name'] or 'N/A'}")
        p_c2.write(f"⚖️ **Pricing & Competition:** {first_fpds['type_of_contract_pric_desc'] or 'N/A'} | Extent: {first_fpds['extent_competed'] or 'N/A'}")

        st.dataframe(
            fpds_tx[["modification_number", "action_date", "federal_action_obligation", "transaction_description", "product_or_service_description"]].style.format(
                {"federal_action_obligation": "${:,.2f}"}
            ),
            width="stretch",
            hide_index=True,
        )


# ---------------------------------------------------------
# Sidebar
# ---------------------------------------------------------
with st.sidebar:
    st.title("🇺🇸 USAspending DB")
    st.caption(f"PostgreSQL Database: `{DB_NAME}`")
    if DB_HOST.startswith(("192.168.", "10.", "127.")) or DB_HOST == "localhost":
        st.success(f"🟢 Connected: {DB_HOST}:{DB_PORT}")
    else:
        st.success("🟢 Connected: PostgreSQL (TLS/SSL)")

    st.markdown("---")
    st.subheader("Navigation")
    view = st.radio(
        "Select Explorer View:",
        NAV_OPTIONS,
        key="nav_view",
    )

    st.markdown("---")
    st.markdown(
        """
        **Database Architecture:**
        - **Source:** `pruned_data_store_api_dump` (1.55 TB)
        - **Engine:** PostgreSQL 16 + pgvector
        - **Data Granularity:**
          - `rpt.award_search`: 185.0M Prime Awards
          - `rpt.transaction_search_fabs`: 132.1M Assistance Tx
          - `rpt.transaction_search_fpds`: 110.8M Procurement Tx
          - `rpt.subaward_search`: 34 GB Downstream Sub-Awards
          - `rpt.recipient_lookup`: 17.8M Entities
        """
    )

# ---------------------------------------------------------
# Header & Global KPI Metrics
# ---------------------------------------------------------
st.title("🇺🇸 USAspending Federal Database Explorer")
st.markdown("Explore federal government spending restored from the official **USAspending.gov PostgreSQL archive**.")

summary = load_db_summary()

kpi1, kpi2, kpi3, kpi4, kpi5 = st.columns(5)
with kpi1:
    st.markdown(
        f"""
        <div class="metric-box">
            <div class="metric-title">Total Obligation</div>
            <div class="metric-val">${summary['total_obligation'] / 1e9:,.2f}B</div>
            <div class="metric-sub">${summary['total_obligation']:,.2f}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with kpi2:
    st.markdown(
        f"""
        <div class="metric-box">
            <div class="metric-title">Total Awards</div>
            <div class="metric-val">{summary['total_awards']:,}</div>
            <div class="metric-sub">Federal Contracts & Grants</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with kpi3:
    st.markdown(
        f"""
        <div class="metric-box">
            <div class="metric-title">Top-Tier Agencies</div>
            <div class="metric-val">{summary['total_agencies']:,}</div>
            <div class="metric-sub">Federal Departments</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with kpi4:
    st.markdown(
        f"""
        <div class="metric-box">
            <div class="metric-title">Recipients Profiled</div>
            <div class="metric-val">{summary['total_recipients'] / 1e6:,.1f}M</div>
            <div class="metric-sub">{summary['total_recipients']:,} entities</div>
        </div>
        """,
        unsafe_allow_html=True,
    )
with kpi5:
    st.markdown(
        f"""
        <div class="metric-box">
            <div class="metric-title">Database Tables</div>
            <div class="metric-val">{summary['total_tables']}</div>
            <div class="metric-sub">Across 4 schemas</div>
        </div>
        """,
        unsafe_allow_html=True,
    )

st.divider()

# =========================================================
# VIEW 1: EXECUTIVE OVERVIEW
# =========================================================
if view == "📊 Executive Overview":
    st.subheader("📈 Multi-Year Spending Trajectory (2013–2026)")
    st.caption("👆 Click any dot on the line chart below to inspect spending by federal agency for that fiscal year.")
    trend_df = load_fiscal_year_trends()
    active_fy = st.session_state.get("selected_fy")

    c1, c2 = st.columns([2, 1])
    with c1:
        fy_select = alt.selection_point(
            name="fy_select",
            fields=["fiscal_year_str"],
            on="click",
            clear=False,
            empty=False,
        )

        line_layer = (
            alt.Chart(trend_df)
            .mark_line(color="#0057b7", strokeWidth=3)
            .encode(
                x=alt.X("fiscal_year_str:N", title="Fiscal Year"),
                y=alt.Y("total_obligation:Q", title="Total Obligated (USD)", axis=alt.Axis(format="$,.0f")),
            )
        )

        if active_fy is not None:
            point_color = alt.condition(alt.datum.fiscal_year == int(active_fy), alt.value("#ffd166"), alt.value("#4da6ff"))
            point_size = alt.condition(alt.datum.fiscal_year == int(active_fy), alt.value(230), alt.value(100))
        else:
            point_color = alt.value("#4da6ff")
            point_size = alt.value(110)

        points_layer = (
            alt.Chart(trend_df)
            .mark_point(filled=True, stroke="#ffffff", strokeWidth=1.2)
            .encode(
                x=alt.X("fiscal_year_str:N", title="Fiscal Year"),
                y=alt.Y("total_obligation:Q", title="Total Obligated (USD)"),
                size=point_size,
                color=point_color,
                tooltip=[
                    alt.Tooltip("fiscal_year_str:N", title="Fiscal Year"),
                    alt.Tooltip("total_obligation:Q", title="Obligation (USD)", format="$,.2f"),
                    alt.Tooltip("award_count:Q", title="Awards Count", format=","),
                ],
            )
            .add_params(fy_select)
        )

        chart_trend = (line_layer + points_layer).properties(height=360)
        line_event = st.altair_chart(
            chart_trend,
            width="stretch",
            on_select="rerun",
            selection_mode=["fy_select"],
            key=f"fy_line_chart_{st.session_state['widget_ver']}",
        )

        selected_pts = line_event.selection.get("fy_select", []) if line_event and hasattr(line_event, "selection") else []
        if selected_pts:
            clicked_fy_str = selected_pts[0].get("fiscal_year_str")
            if clicked_fy_str and str(clicked_fy_str).isdigit():
                clicked_fy = int(clicked_fy_str)
                if clicked_fy != active_fy:
                    st.session_state["selected_fy"] = clicked_fy
                    st.session_state["widget_ver"] += 1
                    st.rerun()

    with c2:
        st.markdown("#### Fiscal Year Summary")
        st.dataframe(
            trend_df[["fiscal_year", "award_count", "total_obligation"]].style.format(
                {"award_count": "{:,}", "total_obligation": "${:,.2f}"}
            ),
            width="stretch",
            hide_index=True,
            height=360,
        )

    st.markdown("---")

    if active_fy is None:
        st.subheader("🥧 Agency Spending Breakdown by Fiscal Year")
        st.info("👆 Click any dot on the Multi-Year Spending Trajectory chart above to populate the agency spending pie chart for that fiscal year.")
    else:
        hdr_col, btn_col = st.columns([5, 1])
        with hdr_col:
            st.subheader(f"🥧 FY {active_fy} Spending by Federal Agency")
        with btn_col:
            if st.button("Clear Year", key="clear_fy_btn"):
                st.session_state["selected_fy"] = None
                st.session_state["widget_ver"] += 1
                st.rerun()

        with engine.connect() as conn:
            fy_ready = _table_ready(conn, "rpt.app_agency_fy_spending")

        if not fy_ready:
            st.warning("⏳ Annual agency summary table (`rpt.app_agency_fy_spending`) is still building in PostgreSQL. Please refresh in a few minutes.")
        else:
            year_df = _fetch_agency_spending_by_year(active_fy)
            pos_df = year_df[year_df["total_obligation"] > 0].copy().reset_index(drop=True)

            if pos_df.empty:
                st.warning(f"No positive agency obligations recorded for FY {active_fy}.")
            else:
                total_year_obl = float(pos_df["total_obligation"].sum())
                total_year_awards = int(pos_df["award_count"].sum())
                pos_df["share_pct"] = (pos_df["total_obligation"] / total_year_obl) * 100.0

                top_n = 10
                if len(pos_df) > top_n:
                    top_slices = pos_df.head(top_n).copy()
                    rest_df = pos_df.iloc[top_n:]
                    other_row = pd.DataFrame(
                        [
                            {
                                "agency_name": f"Other Agencies ({len(rest_df)} departments)",
                                "award_count": int(rest_df["award_count"].sum()),
                                "total_obligation": float(rest_df["total_obligation"].sum()),
                                "share_pct": float(rest_df["share_pct"].sum()),
                            }
                        ]
                    )
                    pie_df = pd.concat([top_slices, other_row], ignore_index=True)
                else:
                    pie_df = pos_df.copy()

                st.caption(
                    f"FY {active_fy} Total: **${total_year_obl / 1e9:,.2f}B** across **{len(pos_df)}** agencies "
                    f"({total_year_awards:,} awards) — **Click any agency slice or row below to open its Agency Spending page.**"
                )

                col_pie, col_tbl = st.columns([3, 2])
                valid_agencies = set(load_top_agencies()["agency_name"].tolist())

                with col_pie:
                    agency_select = alt.selection_point(
                        name="agency_select",
                        fields=["agency_name"],
                        on="click",
                        clear=False,
                        empty=False,
                    )
                    pie_chart = (
                        alt.Chart(pie_df)
                        .mark_arc(innerRadius=55, outerRadius=160, stroke="#0e1117", strokeWidth=1.5)
                        .encode(
                            theta=alt.Theta("total_obligation:Q", stack=True),
                            color=alt.Color(
                                "agency_name:N",
                                sort=alt.EncodingSortField(field="total_obligation", op="sum", order="descending"),
                                legend=alt.Legend(title="Federal Agency", orient="right", labelLimit=240),
                            ),
                            tooltip=[
                                alt.Tooltip("agency_name:N", title="Agency"),
                                alt.Tooltip("total_obligation:Q", title="Obligation (USD)", format="$,.2f"),
                                alt.Tooltip("share_pct:Q", title="Share (%)", format=".1f"),
                                alt.Tooltip("award_count:Q", title="Awards", format=","),
                            ],
                        )
                        .add_params(agency_select)
                        .properties(height=390)
                    )
                    pie_event = st.altair_chart(
                        pie_chart,
                        width="stretch",
                        on_select="rerun",
                        selection_mode=["agency_select"],
                        key=f"agency_pie_{st.session_state['widget_ver']}",
                    )

                    clicked_slices = pie_event.selection.get("agency_select", []) if pie_event and hasattr(pie_event, "selection") else []
                    if clicked_slices:
                        clicked_agency = clicked_slices[0].get("agency_name")
                        if clicked_agency in valid_agencies:
                            _navigate_to("🏛️ Agency Spending", agency=clicked_agency, clear_drill=True)
                        elif clicked_agency:
                            st.info("You clicked the grouped **Other Agencies** slice — click any individual agency row in the table on the right to open its Agency Spending page.")

                with col_tbl:
                    st.markdown(f"#### All Agencies in FY {active_fy}")
                    tbl_event = st.dataframe(
                        pos_df[["agency_name", "total_obligation", "share_pct", "award_count"]].style.format(
                            {"total_obligation": "${:,.2f}", "share_pct": "{:.1f}%", "award_count": "{:,}"}
                        ),
                        width="stretch",
                        hide_index=True,
                        height=390,
                        on_select="rerun",
                        selection_mode="single-row",
                        key=f"agency_tbl_{st.session_state['widget_ver']}",
                    )
                    selected_rows = tbl_event.selection.get("rows", []) if tbl_event and hasattr(tbl_event, "selection") else []
                    if selected_rows:
                        row_agency = pos_df.iloc[selected_rows[0]]["agency_name"]
                        if row_agency in valid_agencies:
                            _navigate_to("🏛️ Agency Spending", agency=row_agency, clear_drill=True)

# =========================================================
# VIEW 2: AGENCY SPENDING (WITH SUB-TIER & CFDA DRILL-DOWNS)
# =========================================================
elif view == "🏛️ Agency Spending":
    all_agencies = load_top_agencies()["agency_name"].tolist()
    if all_agencies and st.session_state.get("selected_agency") not in all_agencies:
        st.session_state["selected_agency"] = all_agencies[0]

    # Top Agency selector always stays accessible
    selected_agency = st.selectbox(
        "Select Top-Tier Agency:",
        all_agencies,
        key="selected_agency",
        on_change=_clear_agency_drilldowns,
    )

    active_subtier = st.session_state.get("selected_subtier")
    active_cfda = st.session_state.get("selected_cfda")

    # ---------------------------------------------------------
    # SUB-VIEW 2A: SUB-TIER BUREAU SPENDING PAGE
    # ---------------------------------------------------------
    if active_subtier:
        top_b1, top_b2 = st.columns([1, 5])
        with top_b1:
            if st.button("⬅ Back to Agency", key="back_from_subtier"):
                _clear_agency_drilldowns()
                st.rerun()
        with top_b2:
            st.subheader(f"🏢 Sub-Tier Bureau Spending: {active_subtier}")

        st.caption(f"Parent Top-Tier Department: **{selected_agency}**")

        with engine.connect() as conn:
            sub_stats = conn.execute(
                text("SELECT awards, obligation FROM rpt.app_agency_subtiers WHERE agency_name = :ag AND subtier = :sub LIMIT 1;"),
                {"ag": selected_agency, "sub": active_subtier},
            ).fetchone() or (0, 0)
            fy_ready = _table_ready(conn, "rpt.app_subtier_fy_spending")
            recip_ready = _table_ready(conn, "rpt.app_subtier_top_recipients")
            idx_sub_ready = _index_ready(conn, "idx_app_as_subtier_obl")

        sk1, sk2 = st.columns(2)
        sk1.metric("Sub-Tier Total Obligated", f"${float(sub_stats[1] or 0):,.2f}")
        sk2.metric("Sub-Tier Total Awards", f"{int(sub_stats[0] or 0):,}")

        st.markdown("---")
        st.markdown("#### 📈 Annual Spending Trajectory (2013–2026)")
        if fy_ready:
            sub_fy_df = _fetch_subtier_fy(active_subtier)
            if not sub_fy_df.empty:
                fy_bar = (
                    alt.Chart(sub_fy_df)
                    .mark_bar(color="#4da6ff")
                    .encode(
                        x=alt.X("fiscal_year_str:N", title="Fiscal Year"),
                        y=alt.Y("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                        tooltip=["fiscal_year_str:N", alt.Tooltip("total_obligation:Q", format="$,.2f"), alt.Tooltip("award_count:Q", format=",")],
                    )
                    .properties(height=280)
                )
                st.altair_chart(fy_bar, width="stretch")
            else:
                st.info("No annual trajectory records between FY 2013–2026.")
        else:
            st.info("⏳ Sub-tier annual spending cache (`rpt.app_subtier_fy_spending`) is currently building in the background.")

        st.markdown("#### 🏢 Top Recipients Funded by This Sub-Tier *(Click any recipient to open its profile)*")
        if recip_ready:
            sub_rec_df = _fetch_subtier_recipients(active_subtier).reset_index(drop=True)
            if not sub_rec_df.empty:
                r_col1, r_col2 = st.columns([3, 2])
                with r_col1:
                    sub_rec_chart = (
                        alt.Chart(sub_rec_df.head(12))
                        .mark_bar(color="#008080")
                        .encode(
                            x=alt.X("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                            y=alt.Y("recipient_name:N", sort="-x", title="", axis=alt.Axis(labelLimit=420)),
                            tooltip=["recipient_name:N", alt.Tooltip("total_obligation:Q", format="$,.2f"), alt.Tooltip("award_count:Q", format=",")],
                        )
                        .properties(height=max(260, min(420, len(sub_rec_df.head(12)) * 30)))
                    )
                    st.altair_chart(sub_rec_chart, width="stretch")
                with r_col2:
                    sub_rec_evt = st.dataframe(
                        sub_rec_df[["recipient_name", "total_obligation", "award_count"]].style.format(
                            {"total_obligation": "${:,.2f}", "award_count": "{:,}"}
                        ),
                        width="stretch",
                        hide_index=True,
                        height=340,
                        on_select="rerun",
                        selection_mode="single-row",
                        key=f"subtier_rec_tbl_{st.session_state['widget_ver']}",
                    )
                    sel_r = sub_rec_evt.selection.get("rows", []) if sub_rec_evt and hasattr(sub_rec_evt, "selection") else []
                    if sel_r:
                        chosen_recip = sub_rec_df.iloc[sel_r[0]]["recipient_name"]
                        _navigate_to("🏢 Recipient & Vendor Intelligence", recipient=chosen_recip)
        else:
            st.info("⏳ Sub-tier top recipients cache (`rpt.app_subtier_top_recipients`) is building in the background.")

        st.markdown("#### 📄 Top Prime Awards in This Sub-Tier *(Click any row to inspect line items)*")
        if idx_sub_ready:
            with engine.connect() as conn:
                sub_aw_df = pd.read_sql(
                    text("""
                    SELECT award_id, display_award_id, recipient_name, total_obligation, fiscal_year, type_description, description
                    FROM rpt.award_search
                    WHERE awarding_subtier_agency_name = :sub AND total_obligation > 0
                    ORDER BY total_obligation DESC
                    LIMIT 25;
                    """),
                    conn,
                    params={"sub": active_subtier},
                ).reset_index(drop=True)
            if not sub_aw_df.empty:
                sub_aw_evt = st.dataframe(
                    sub_aw_df[["display_award_id", "recipient_name", "total_obligation", "fiscal_year", "type_description", "description"]].style.format(
                        {"total_obligation": "${:,.2f}"}
                    ),
                    width="stretch",
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="single-row",
                    key=f"subtier_aw_tbl_{st.session_state['widget_ver']}",
                )
                sel_a = sub_aw_evt.selection.get("rows", []) if sub_aw_evt and hasattr(sub_aw_evt, "selection") else []
                if sel_a:
                    _navigate_to("🔍 Award Search & Line-Item Inspector", award_id=int(sub_aw_df.iloc[sel_a[0]]["award_id"]))
        else:
            st.info("⏳ Sub-tier award index (`idx_app_as_subtier_obl`) is building in the background (~15 min). Top awards will load in <5 ms once complete.")

        sub_subaw = load_subawards_by_subtier(active_subtier)
        if not sub_subaw.empty:
            st.markdown("#### 🤝 Top Downstream Sub-Awards in This Sub-Tier")
            st.dataframe(
                sub_subaw.style.format({"subaward_amount": "${:,.2f}"}),
                width="stretch",
                hide_index=True,
            )

    # ---------------------------------------------------------
    # SUB-VIEW 2B: CFDA ASSISTANCE PROGRAM DEEP-DIVE PAGE
    # ---------------------------------------------------------
    elif active_cfda:
        top_b1, top_b2 = st.columns([1, 5])
        with top_b1:
            if st.button("⬅ Back to Agency", key="back_from_cfda"):
                _clear_agency_drilldowns()
                st.rerun()
        with top_b2:
            cfda_title_lbl = st.session_state.get("selected_cfda_title") or ""
            st.subheader(f"📋 CFDA Assistance Listing {active_cfda}: {cfda_title_lbl}")

        st.caption(f"Awarding Agency Context: **{selected_agency}**")

        # 1. Official SAM.gov Metadata (live immediately via public.references_cfda!)
        _render_cfda_metadata_card(active_cfda)

        with engine.connect() as conn:
            cfda_fy_ready = _table_ready(conn, "rpt.app_cfda_by_fy")
            cfda_state_ready = _table_ready(conn, "rpt.app_cfda_by_state")
            cfda_county_ready = _table_ready(conn, "rpt.app_cfda_top_counties")

        if cfda_fy_ready and cfda_state_ready:
            c_left, c_right = st.columns(2)
            with c_left:
                st.markdown("#### 📈 Annual Program Funding (FY 2013–2026)")
                cfda_fy_df = _fetch_cfda_fy(active_cfda)
                if not cfda_fy_df.empty:
                    st.altair_chart(
                        alt.Chart(cfda_fy_df)
                        .mark_bar(color="#008080")
                        .encode(
                            x=alt.X("fiscal_year_str:N", title="Fiscal Year"),
                            y=alt.Y("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                            tooltip=["fiscal_year_str:N", alt.Tooltip("total_obligation:Q", format="$,.2f"), alt.Tooltip("tx_count:Q", format=",")],
                        )
                        .properties(height=320),
                        width="stretch",
                    )
                else:
                    st.info("No FY 2013–2026 FABS records for this CFDA number.")

            with c_right:
                st.markdown("#### 🗺️ Top 20 States Receiving Funds")
                cfda_st_df = _fetch_cfda_states(active_cfda)
                if not cfda_st_df.empty:
                    st.altair_chart(
                        alt.Chart(cfda_st_df)
                        .mark_bar(color="#4da6ff")
                        .encode(
                            x=alt.X("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                            y=alt.Y("pop_state_name:N", sort="-x", title="", axis=alt.Axis(labelLimit=260)),
                            tooltip=["pop_state_name:N", "pop_state_code:N", alt.Tooltip("total_obligation:Q", format="$,.2f"), alt.Tooltip("tx_count:Q", format=",")],
                        )
                        .properties(height=320),
                        width="stretch",
                    )
                else:
                    st.info("No state-level geographic records for this CFDA number.")
        else:
            st.info("⏳ CFDA state & annual breakdown tables (`rpt.app_cfda_by_fy`, `rpt.app_cfda_by_state`) are building from the 221 GB FABS archive (~8–9 min). SAM.gov metadata & sub-awards below are already live!")

        if cfda_county_ready:
            cfda_cnty_df = _fetch_cfda_counties(active_cfda)
            if not cfda_cnty_df.empty:
                st.markdown("#### 📍 Top 25 Counties by Program Disbursement")
                st.dataframe(
                    cfda_cnty_df.style.format({"total_obligation": "${:,.2f}", "tx_count": "{:,}"}),
                    width="stretch",
                    hide_index=True,
                )

        # Live indexed sub-awards lookup for this CFDA!
        sub_cfda_df = load_subawards_by_cfda(active_cfda)
        st.markdown(f"#### 🤝 Downstream Named Sub-Recipients under CFDA `{active_cfda}` (`rpt.subaward_search`)")
        if not sub_cfda_df.empty:
            st.dataframe(
                sub_cfda_df.style.format({"subaward_amount": "${:,.2f}"}),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("ℹ️ No downstream pass-through organizational sub-awards recorded under this CFDA code (typical for direct payments to citizens like Social Security).")

    # ---------------------------------------------------------
    # MAIN VIEW 2: AGENCY DEEP-DIVE TABS
    # ---------------------------------------------------------
    else:
        st.subheader(f"🏛️ {selected_agency} — Deep-Dive & Program Granularity")

        with engine.connect() as conn:
            if _table_ready(conn, "rpt.app_agency_stats"):
                stats = conn.execute(
                    text("SELECT award_count, total_obligation, unique_recipients, subtiers FROM rpt.app_agency_stats WHERE agency_name = :agency;"),
                    {"agency": selected_agency},
                ).fetchone() or (0, 0, 0, 0)
            else:
                stats = (0, 0, 0, 0)

            if _table_ready(conn, "rpt.app_agency_subtiers"):
                subtier_df = pd.read_sql(
                    text("SELECT subtier, awards, obligation FROM rpt.app_agency_subtiers WHERE agency_name = :agency ORDER BY obligation DESC LIMIT 20;"),
                    conn,
                    params={"agency": selected_agency},
                ).reset_index(drop=True)
                subtier_df["obligation"] = pd.to_numeric(subtier_df["obligation"], errors="coerce").fillna(0.0)
            else:
                subtier_df = pd.DataFrame(columns=["subtier", "awards", "obligation"])

            if _table_ready(conn, "rpt.app_agency_top_recipients"):
                recip_df = pd.read_sql(
                    text("SELECT recipient_name, awards, obligation FROM rpt.app_agency_top_recipients WHERE agency_name = :agency ORDER BY obligation DESC LIMIT 20;"),
                    conn,
                    params={"agency": selected_agency},
                ).reset_index(drop=True)
                recip_df["obligation"] = pd.to_numeric(recip_df["obligation"], errors="coerce").fillna(0.0)
            else:
                recip_df = pd.DataFrame(columns=["recipient_name", "awards", "obligation"])

        ac1, ac2, ac3, ac4 = st.columns(4)
        ac1.metric("Total Obligated", f"${float(stats[1] or 0):,.2f}")
        ac2.metric("Total Awards", f"{(stats[0] or 0):,}")
        ac3.metric("Unique Vendors / Recipients", f"{(stats[2] or 0):,}")
        ac4.metric("Sub-Tier Bureaus / Commands", f"{(stats[3] or 0):,}")

        if selected_agency == "Social Security Administration":
            st.markdown(
                """
                <div class="callout-box">
                    <strong>💡 Why SSA Spending Appears as "MULTIPLE RECIPIENTS" with Tens of Millions:</strong><br>
                    The Social Security Administration predominantly pays <strong>Direct Benefit Entitlements</strong> (Retirement, Disability, Survivors, and SSI) directly to individual citizens rather than commercial vendors.
                    Under the <strong>Privacy Act of 1974 (5 U.S.C. § 552a)</strong>, federal law strictly forbids publishing private citizen names or personal banking information.
                    Click into the <strong>Assistance & Benefit Programs (CFDA)</strong> tab below to explore exact Trust Funds and state/county distributions!
                </div>
                """,
                unsafe_allow_html=True,
            )

        tab_bureau, tab_cfda, tab_naics = st.tabs(
            [
                "🏛️ Bureaus & Top Recipients",
                "📋 Assistance & Benefit Programs (CFDA)",
                "🏭 Procurement Goods & Services (NAICS Industries)",
            ]
        )

        # TAB 1: FULL-WIDTH SUB-TIER BARS (CLICKABLE) + TOP RECIPIENTS (CLICKABLE)
        with tab_bureau:
            st.markdown(f"#### Top Sub-Tier Bureaus in {selected_agency}")
            st.caption("👆 Click any bureau bar (or table row) below to open its dedicated **Sub-Tier Agency Spending** page.")

            if not subtier_df.empty:
                subtier_sel = alt.selection_point(name="subtier_sel", fields=["subtier"], on="click", clear=False, empty=False)
                chart_height = max(240, len(subtier_df) * 34)
                chart_sub = (
                    alt.Chart(subtier_df)
                    .mark_bar(color="#4da6ff", cornerRadiusEnd=4)
                    .encode(
                        x=alt.X("obligation:Q", title="Obligated Funding (USD)", axis=alt.Axis(format="$,.0f")),
                        y=alt.Y("subtier:N", sort="-x", title="", axis=alt.Axis(labelLimit=550, labelPadding=8)),
                        tooltip=["subtier:N", alt.Tooltip("obligation:Q", format="$,.2f"), alt.Tooltip("awards:Q", format=",")],
                    )
                    .add_params(subtier_sel)
                    .properties(height=chart_height)
                )
                sub_evt = st.altair_chart(
                    chart_sub,
                    width="stretch",
                    on_select="rerun",
                    selection_mode=["subtier_sel"],
                    key=f"subtier_bar_{st.session_state['widget_ver']}",
                )
                clicked_sub = sub_evt.selection.get("subtier_sel", []) if sub_evt and hasattr(sub_evt, "selection") else []
                if clicked_sub:
                    _navigate_to("🏛️ Agency Spending", agency=selected_agency, subtier=clicked_sub[0].get("subtier"))

                with st.expander("📋 View / Click Sub-Tier Bureaus Table", expanded=False):
                    sub_tbl_evt = st.dataframe(
                        subtier_df.style.format({"obligation": "${:,.2f}", "awards": "{:,}"}),
                        width="stretch",
                        hide_index=True,
                        on_select="rerun",
                        selection_mode="single-row",
                        key=f"subtier_tbl_{st.session_state['widget_ver']}",
                    )
                    sel_st = sub_tbl_evt.selection.get("rows", []) if sub_tbl_evt and hasattr(sub_tbl_evt, "selection") else []
                    if sel_st:
                        _navigate_to("🏛️ Agency Spending", agency=selected_agency, subtier=subtier_df.iloc[sel_st[0]]["subtier"])
            else:
                st.info("No sub-tier breakdown available for this agency.")

            st.markdown("---")
            st.markdown(f"#### Top Recipients Funded by {selected_agency} *(Click any bar or row to open Recipient Intelligence)*")
            if not recip_df.empty:
                rc1, rc2 = st.columns([3, 2])
                with rc1:
                    rec_sel = alt.selection_point(name="ag_rec_sel", fields=["recipient_name"], on="click", clear=False, empty=False)
                    rec_bar = (
                        alt.Chart(recip_df.head(12))
                        .mark_bar(color="#00a896")
                        .encode(
                            x=alt.X("obligation:Q", title="Obligated Funding (USD)", axis=alt.Axis(format="$,.0f")),
                            y=alt.Y("recipient_name:N", sort="-x", title="", axis=alt.Axis(labelLimit=420)),
                            tooltip=["recipient_name:N", alt.Tooltip("obligation:Q", format="$,.2f"), alt.Tooltip("awards:Q", format=",")],
                        )
                        .add_params(rec_sel)
                        .properties(height=max(260, len(recip_df.head(12)) * 30))
                    )
                    rec_bar_evt = st.altair_chart(
                        rec_bar,
                        width="stretch",
                        on_select="rerun",
                        selection_mode=["ag_rec_sel"],
                        key=f"ag_rec_bar_{st.session_state['widget_ver']}",
                    )
                    clicked_r = rec_bar_evt.selection.get("ag_rec_sel", []) if rec_bar_evt and hasattr(rec_bar_evt, "selection") else []
                    if clicked_r:
                        _navigate_to("🏢 Recipient & Vendor Intelligence", recipient=clicked_r[0].get("recipient_name"))

                with rc2:
                    rec_tbl_evt = st.dataframe(
                        recip_df.style.format({"obligation": "${:,.2f}", "awards": "{:,}"}),
                        width="stretch",
                        hide_index=True,
                        height=360,
                        on_select="rerun",
                        selection_mode="single-row",
                        key=f"ag_rec_tbl_{st.session_state['widget_ver']}",
                    )
                    sel_rt = rec_tbl_evt.selection.get("rows", []) if rec_tbl_evt and hasattr(rec_tbl_evt, "selection") else []
                    if sel_rt:
                        _navigate_to("🏢 Recipient & Vendor Intelligence", recipient=recip_df.iloc[sel_rt[0]]["recipient_name"])

        # TAB 2: CLICKABLE CFDA ASSISTANCE PROGRAMS
        with tab_cfda:
            st.markdown(f"#### 📋 Assistance Listings & Benefit Programs (FABS) for {selected_agency}")
            st.caption("👆 Click any CFDA bar or table row to view **SAM.gov Objectives, Beneficiary Eligibility, State/County Map Breakdown & Sub-Awards**.")
            cfda_df = load_agency_assistance_programs(selected_agency).reset_index(drop=True)

            if not cfda_df.empty:
                cfda_df["cfda_label"] = cfda_df["cfda_number"].astype(str) + " — " + cfda_df["cfda_title"].astype(str)
                cfda_sel = alt.selection_point(name="cfda_sel", fields=["cfda_number"], on="click", clear=False, empty=False)
                cfda_chart = (
                    alt.Chart(cfda_df.head(12))
                    .mark_bar(color="#008080")
                    .encode(
                        x=alt.X("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                        y=alt.Y("cfda_label:N", sort="-x", title="", axis=alt.Axis(labelLimit=550)),
                        tooltip=[
                            "cfda_number:N",
                            "cfda_title:N",
                            alt.Tooltip("total_obligation:Q", format="$,.2f"),
                            alt.Tooltip("transaction_count:Q", format=","),
                        ],
                    )
                    .add_params(cfda_sel)
                    .properties(height=max(260, len(cfda_df.head(12)) * 32))
                )
                cfda_bar_evt = st.altair_chart(
                    cfda_chart,
                    width="stretch",
                    on_select="rerun",
                    selection_mode=["cfda_sel"],
                    key=f"cfda_bar_{st.session_state['widget_ver']}",
                )
                clicked_cfda = cfda_bar_evt.selection.get("cfda_sel", []) if cfda_bar_evt and hasattr(cfda_bar_evt, "selection") else []
                if clicked_cfda:
                    cnum = clicked_cfda[0].get("cfda_number")
                    match = cfda_df[cfda_df["cfda_number"] == cnum]
                    ctitle = match.iloc[0]["cfda_title"] if not match.empty else ""
                    _navigate_to("🏛️ Agency Spending", agency=selected_agency, cfda=cnum, cfda_title=ctitle)

                st.markdown("#### Click any CFDA Program Row to Drill Into Details:")
                cfda_tbl_evt = st.dataframe(
                    cfda_df[["cfda_number", "cfda_title", "transaction_count", "total_obligation"]].style.format(
                        {"total_obligation": "${:,.2f}", "transaction_count": "{:,}"}
                    ),
                    width="stretch",
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="single-row",
                    key=f"cfda_tbl_{st.session_state['widget_ver']}",
                )
                sel_c = cfda_tbl_evt.selection.get("rows", []) if cfda_tbl_evt and hasattr(cfda_tbl_evt, "selection") else []
                if sel_c:
                    crow = cfda_df.iloc[sel_c[0]]
                    _navigate_to("🏛️ Agency Spending", agency=selected_agency, cfda=crow["cfda_number"], cfda_title=crow["cfda_title"])
            else:
                st.info(f"{selected_agency} has no financial assistance / entitlement records in the database.")

        # TAB 3: NAICS PROCUREMENT INDUSTRIES
        with tab_naics:
            st.markdown(f"#### 🏭 Procurement Contracts by Industry (FPDS NAICS) for {selected_agency}")
            st.caption("Granular commercial contracts: Defense systems, software engineering, medical consulting, equipment.")
            naics_df = load_agency_procurement_industries(selected_agency)

            if not naics_df.empty:
                naics_chart = (
                    alt.Chart(naics_df.head(12))
                    .mark_bar(color="#e69500")
                    .encode(
                        x=alt.X("total_obligation:Q", title="Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                        y=alt.Y("naics_description:N", sort="-x", title="", axis=alt.Axis(labelLimit=550)),
                        tooltip=[
                            "naics_code:N",
                            "naics_description:N",
                            alt.Tooltip("total_obligation:Q", format="$,.2f"),
                            alt.Tooltip("transaction_count:Q", format=","),
                        ],
                    )
                    .properties(height=max(260, len(naics_df.head(12)) * 32))
                )
                st.altair_chart(naics_chart, width="stretch")

                st.dataframe(
                    naics_df.style.format({"total_obligation": "${:,.2f}", "transaction_count": "{:,}"}),
                    width="stretch",
                    hide_index=True,
                )
            else:
                st.info(f"{selected_agency} has no procurement contract records in the database.")

# =========================================================
# VIEW 3: RECIPIENT & VENDOR INTELLIGENCE (VISUAL + CLICKABLE)
# =========================================================
elif view == "🏢 Recipient & Vendor Intelligence":
    st.subheader("🏢 Contractor, Vendor & Grantee Visual Intelligence")

    # Search & filter controls across 18.3M recipient profiles
    f_c1, f_c2 = st.columns([2, 1])
    with f_c1:
        recip_search = st.text_input(
            "🔍 Search Any Recipient Across 18.3M Profiles (e.g. LOCKHEED, BOEING, HARVARD, CALIFORNIA):",
            "",
        )
    with f_c2:
        st.write("")
        exclude_privacy = st.checkbox("Exclude Privacy-Aggregated Buckets (MULTIPLE RECIPIENTS)", value=True)

    with engine.connect() as conn:
        sql_parts = [
            """
            SELECT recipient_name,
                   last_12_months_count AS awards,
                   last_12_months AS total_obligation,
                   COALESCE(last_12_contracts, 0) AS contracts,
                   COALESCE(last_12_grants, 0) AS grants,
                   COALESCE(last_12_direct_payments, 0) AS direct_payments,
                   COALESCE(last_12_loans, 0) AS loans,
                   COALESCE(last_12_other, 0) AS other
            FROM rpt.recipient_profile
            WHERE last_12_months > 0
            """
        ]
        r_params = {}
        if exclude_privacy and not recip_search.strip():
            sql_parts.append("AND recipient_name NOT IN ('MULTIPLE RECIPIENTS', 'REDACTED DUE TO PII', 'MISCELLANEOUS FOREIGN AWARDEES')")
        if recip_search.strip():
            sql_parts.append("AND recipient_name ILIKE :q")
            r_params["q"] = f"%{recip_search.strip()}%"
        sql_parts.append("ORDER BY last_12_months DESC LIMIT 25;")

        top_recip_df = pd.read_sql(text(" ".join(sql_parts)), conn, params=r_params)

    for col in ["total_obligation", "contracts", "grants", "direct_payments", "loans", "other"]:
        top_recip_df[col] = pd.to_numeric(top_recip_df[col], errors="coerce").fillna(0.0)

    if not top_recip_df.empty:
        st.markdown("#### 📊 Top Recipients by 12-Month Funding Mix *(Click any bar to inspect below)*")
        chart_df = top_recip_df.head(15).copy()
        melt_df = chart_df.melt(
            id_vars=["recipient_name", "total_obligation"],
            value_vars=["contracts", "grants", "direct_payments", "loans", "other"],
            var_name="Funding Type",
            value_name="Amount",
        )
        melt_df = melt_df[melt_df["Amount"] > 0]
        melt_df["Funding Type"] = melt_df["Funding Type"].replace(
            {
                "contracts": "Contracts",
                "grants": "Grants",
                "direct_payments": "Direct Payments",
                "loans": "Loans",
                "other": "Other",
            }
        )

        rec_vis_sel = alt.selection_point(name="rec_vis_sel", fields=["recipient_name"], on="click", clear=False, empty=False)
        vis_chart = (
            alt.Chart(melt_df)
            .mark_bar()
            .encode(
                x=alt.X("sum(Amount):Q", title="12-Month Obligation (USD)", axis=alt.Axis(format="$,.0f")),
                y=alt.Y("recipient_name:N", sort=alt.EncodingSortField(field="total_obligation", order="descending"), title="", axis=alt.Axis(labelLimit=450)),
                color=alt.Color("Funding Type:N", legend=alt.Legend(orient="top")),
                tooltip=[
                    "recipient_name:N",
                    "Funding Type:N",
                    alt.Tooltip("sum(Amount):Q", title="Category Amount", format="$,.2f"),
                ],
            )
            .add_params(rec_vis_sel)
            .properties(height=max(280, len(chart_df) * 28))
        )
        vis_evt = st.altair_chart(
            vis_chart,
            width="stretch",
            on_select="rerun",
            selection_mode=["rec_vis_sel"],
            key=f"recip_vis_{st.session_state['widget_ver']}",
        )
        clicked_v = vis_evt.selection.get("rec_vis_sel", []) if vis_evt and hasattr(vis_evt, "selection") else []
        if clicked_v:
            chosen_from_bar = clicked_v[0].get("recipient_name")
            if chosen_from_bar and chosen_from_bar != st.session_state.get("selected_recipient"):
                st.session_state["selected_recipient"] = chosen_from_bar
                st.session_state["widget_ver"] += 1
                st.rerun()

    recip_list = top_recip_df["recipient_name"].tolist()
    if st.session_state.get("selected_recipient") and st.session_state["selected_recipient"] not in recip_list:
        recip_list = [st.session_state["selected_recipient"]] + recip_list

    if not recip_list:
        st.warning("No recipients matched your search.")
    else:
        if not st.session_state.get("selected_recipient"):
            st.session_state["selected_recipient"] = recip_list[0]

        search_recip = st.selectbox("Active Recipient Profile (or click any bar above):", recip_list, key="selected_recipient")

        st.markdown("---")
        if search_recip == "MULTIPLE RECIPIENTS":
            st.markdown(
                """
                <div class="callout-box">
                    <strong>🔒 Why is "MULTIPLE RECIPIENTS" the Largest Entity?</strong><br>
                    Under the <strong>Privacy Act of 1974 (5 U.S.C. § 552a)</strong>, individual citizens receiving direct government entitlements (Social Security, Medicare, veterans' pensions, farm/disaster relief) cannot have their names published.
                    Click any <strong>Award row</strong> below to inspect the exact <strong>County/State disbursements</strong>, <strong>CFDA Beneficiary Eligibility</strong>, and any <strong>Sub-Awards</strong>!
                </div>
                """,
                unsafe_allow_html=True,
            )

            with engine.connect() as conn:
                if _table_ready(conn, "rpt.app_multiple_recipients_agencies"):
                    mult_agencies = pd.read_sql(
                        "SELECT agency, awards, obligation FROM rpt.app_multiple_recipients_agencies ORDER BY obligation DESC;",
                        conn,
                    ).reset_index(drop=True)
                else:
                    mult_agencies = pd.DataFrame(columns=["agency", "awards", "obligation"])
            if not mult_agencies.empty:
                st.markdown("#### Federal Agencies Disbursing Through `MULTIPLE RECIPIENTS` *(Click row to inspect agency)*")
                ma_evt = st.dataframe(
                    mult_agencies.style.format({"obligation": "${:,.2f}", "awards": "{:,}"}),
                    width="stretch",
                    hide_index=True,
                    on_select="rerun",
                    selection_mode="single-row",
                    key=f"mult_ag_tbl_{st.session_state['widget_ver']}",
                )
                sel_ma = ma_evt.selection.get("rows", []) if ma_evt and hasattr(ma_evt, "selection") else []
                if sel_ma:
                    _navigate_to("🏛️ Agency Spending", agency=mult_agencies.iloc[sel_ma[0]]["agency"], clear_drill=True)

        with engine.connect() as conn:
            try:
                recip_awards = pd.read_sql(
                    text("""
                    SELECT award_id, display_award_id, type_description,
                           awarding_toptier_agency_name AS agency, fiscal_year, action_date,
                           total_obligation, description
                    FROM rpt.award_search
                    WHERE recipient_name = :recip
                    ORDER BY total_obligation DESC
                    LIMIT 100;
                    """),
                    conn,
                    params={"recip": search_recip},
                ).reset_index(drop=True)
            except Exception:
                recip_awards = pd.DataFrame(
                    columns=["award_id", "display_award_id", "type_description", "agency", "fiscal_year", "action_date", "total_obligation", "description"]
                )

            profile = pd.read_sql(
                text("""
                SELECT legal_business_name, uei, duns, address_line_1, city, state, zip5, business_types_codes
                FROM rpt.recipient_lookup
                WHERE legal_business_name = :recip
                LIMIT 1;
                """),
                conn,
                params={"recip": search_recip},
            )

        r1, r2, r3 = st.columns(3)
        r_total = float(recip_awards["total_obligation"].sum()) if not recip_awards.empty else 0.0
        r1.metric("Top-100 Displayed Awards Sum", f"${r_total:,.2f}")
        r2.metric("Awards Displayed", f"{len(recip_awards):,}")
        r3.metric("Top Awarding Agency", recip_awards["agency"].mode()[0] if not recip_awards.empty else "N/A")

        if not profile.empty and search_recip != "MULTIPLE RECIPIENTS":
            with st.expander("📌 Legal Entity & Address Metadata", expanded=True):
                p_row = profile.iloc[0]
                st.write(f"**Legal Name:** {p_row['legal_business_name']}")
                st.write(f"**UEI:** `{p_row['uei']}` &nbsp;|&nbsp; **DUNS:** `{p_row['duns']}`")
                st.write(f"**Address:** {p_row['address_line_1']}, {p_row['city']}, {p_row['state']} {p_row['zip5']}")

        st.markdown("#### Award Line Items for Recipient *(👆 Click any award row to inspect transactions, geography & sub-awards)*")
        if not recip_awards.empty:
            raw_evt = st.dataframe(
                recip_awards[["display_award_id", "type_description", "agency", "fiscal_year", "action_date", "total_obligation", "description"]].style.format(
                    {"total_obligation": "${:,.2f}"}
                ),
                width="stretch",
                hide_index=True,
                on_select="rerun",
                selection_mode="single-row",
                key=f"recip_awards_tbl_{st.session_state['widget_ver']}",
            )
            sel_aw = raw_evt.selection.get("rows", []) if raw_evt and hasattr(raw_evt, "selection") else []
            if sel_aw:
                chosen_award_id = int(recip_awards.iloc[sel_aw[0]]["award_id"])
                _navigate_to("🔍 Award Search & Line-Item Inspector", award_id=chosen_award_id)
        else:
            st.info("No awards loaded for this recipient.")

# =========================================================
# VIEW 4: AWARD SEARCH & LINE-ITEM INSPECTOR
# =========================================================
elif view == "🔍 Award Search & Line-Item Inspector":
    st.subheader("🔍 Detailed Federal Award Search & Granular Inspector")

    linked_award_id = st.session_state.get("selected_award_id")

    if linked_award_id is not None:
        banner_c1, banner_c2 = st.columns([5, 1])
        with banner_c1:
            st.success(f"📌 Viewing Linked Award ID: **`{linked_award_id}`** (clicked from Recipient / Sub-Tier page)")
        with banner_c2:
            if st.button("Back to Search", key="clear_linked_award"):
                st.session_state["selected_award_id"] = None
                st.session_state["widget_ver"] += 1
                st.rerun()

        with engine.connect() as conn:
            linked_df = pd.read_sql(
                text("""
                SELECT award_id, display_award_id, type_description, awarding_toptier_agency_name,
                       awarding_subtier_agency_name, recipient_name, total_obligation, action_date, fiscal_year, description
                FROM rpt.award_search
                WHERE award_id = :aid;
                """),
                conn,
                params={"aid": int(linked_award_id)},
            )
        if not linked_df.empty:
            _render_award_inspector(linked_df.iloc[0])
        else:
            st.warning(f"Award ID {linked_award_id} was not found in `rpt.award_search`.")
    else:
        col_f1, col_f2, col_f3, col_f4 = st.columns(4)
        with col_f1:
            fy_list = ["All Fiscal Years"] + [str(y) for y in range(2026, 2012, -1)]
            chosen_fy = st.selectbox("Filter Fiscal Year:", fy_list, index=1)
        with col_f2:
            top_agencies_list = ["All Agencies"] + load_top_agencies()["agency_name"].tolist()
            chosen_agency = st.selectbox("Filter Awarding Agency:", top_agencies_list, index=0)
        with col_f3:
            min_amount = st.number_input("Minimum Award Amount (USD):", min_value=0, value=1000000, step=500000)
        with col_f4:
            search_term = st.text_input("Search Keyword (Description / Recipient / Award ID):", "")

        query_parts = [
            "SELECT award_id, display_award_id, type_description, awarding_toptier_agency_name, awarding_subtier_agency_name, recipient_name, total_obligation, action_date, fiscal_year, description FROM rpt.award_search WHERE total_obligation >= :min_amt"
        ]
        params = {"min_amt": min_amount}

        if chosen_fy != "All Fiscal Years":
            query_parts.append("AND fiscal_year = :fy")
            params["fy"] = int(chosen_fy)

        if chosen_agency != "All Agencies":
            query_parts.append("AND awarding_toptier_agency_name = :agency")
            params["agency"] = chosen_agency

        if search_term:
            query_parts.append("AND (description ILIKE :term OR recipient_name ILIKE :term OR display_award_id ILIKE :term)")
            params["term"] = f"%{search_term}%"

        query_parts.append("ORDER BY total_obligation DESC LIMIT 100;")
        final_sql = " ".join(query_parts)

        with engine.connect() as conn:
            try:
                awards_df = pd.read_sql(text(final_sql), conn, params=params).reset_index(drop=True)
            except Exception:
                awards_df = pd.DataFrame(
                    columns=["award_id", "display_award_id", "type_description", "awarding_toptier_agency_name", "awarding_subtier_agency_name", "recipient_name", "total_obligation", "action_date", "fiscal_year", "description"]
                )
                st.warning("⏳ Broad wildcard keyword searches across 185M descriptions exceeded the 15s guardrail. Try filtering by Agency/Fiscal Year or searching via Recipient Intelligence.")

        st.write(f"Showing top **{len(awards_df)}** matching awards (sorted by obligation) — click any row or select below:")

        if not awards_df.empty:
            st.dataframe(
                awards_df[["display_award_id", "awarding_toptier_agency_name", "recipient_name", "total_obligation", "type_description", "fiscal_year", "action_date"]].style.format(
                    {"total_obligation": "${:,.2f}"}
                ),
                width="stretch",
                hide_index=True,
            )

            st.markdown("---")
            st.subheader("📋 Award Details & Sub-Transaction Granular Inspector")

            awards_df["dropdown_label"] = awards_df.apply(
                lambda r: f"{r['display_award_id'] or 'N/A'} | {str(r['recipient_name'])[:35]} (${float(r['total_obligation']):,.0f}) [ID: {r['award_id']}]",
                axis=1,
            )
            inspect_label = st.selectbox(
                "Select an award to view full contract/grant profile, geography, sub-awards & sub-transactions:",
                awards_df["dropdown_label"].tolist(),
            )
            selected_row = awards_df[awards_df["dropdown_label"] == inspect_label].iloc[0]
            _render_award_inspector(selected_row)
        else:
            st.warning("No awards found matching the criteria.")

# =========================================================
# VIEW 5: DATABASE TABLES & SCHEMA BROWSER
# =========================================================
else:
    st.subheader("🗄️ Database Tables & Schema Browser")
    st.markdown("Directly explore and inspect the restored PostgreSQL database tables.")

    tables_df = load_all_tables()
    table_list = tables_df["full_table_name"].tolist()

    selected_tbl = st.selectbox(
        "Select Database Table to Inspect:",
        table_list,
        index=table_list.index("rpt.award_search") if "rpt.award_search" in table_list else 0,
    )
    schema_part, table_part = selected_tbl.split(".")

    with engine.connect() as conn:
        row_count = conn.execute(
            text("SELECT GREATEST(reltuples::bigint, 0) FROM pg_class WHERE oid = to_regclass(:tbl);"),
            {"tbl": selected_tbl},
        ).scalar() or 0
        cols_df = pd.read_sql(
            text("SELECT column_name, data_type, is_nullable FROM information_schema.columns WHERE table_schema = :s AND table_name = :t ORDER BY ordinal_position;"),
            conn,
            params={"s": schema_part, "t": table_part},
        )
        sample_df = pd.read_sql(text(f"SELECT * FROM {selected_tbl} LIMIT 50;"), conn)

    t_c1, t_c2 = st.columns(2)
    t_c1.metric("Total Records in Table", f"{row_count:,}")
    t_c2.metric("Total Columns", f"{len(cols_df)}")

    tab_data, tab_schema = st.tabs(["📊 Data Sample (First 50 Rows)", "📐 Schema Definitions"])

    with tab_data:
        st.dataframe(sample_df, width="stretch")
        csv_data = sample_df.to_csv(index=False).encode("utf-8")
        st.download_button(
            label=f"📥 Download 50-row CSV sample of {selected_tbl}",
            data=csv_data,
            file_name=f"{selected_tbl}_sample.csv",
            mime="text/csv",
        )

    with tab_schema:
        st.dataframe(cols_df, width="stretch", hide_index=True)

# ---------------------------------------------------------
# Footer
# ---------------------------------------------------------
st.markdown("---")
st.caption("🇺🇸 USAspending Federal Database Explorer | Powered by PostgreSQL 16 + pgvector | Streamlit Demo")
