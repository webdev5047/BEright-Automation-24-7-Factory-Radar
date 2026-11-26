import os
import re
import time
import json
import random
import threading
import requests
import dns.resolver
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from ddgs import DDGS
from google import genai
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

load_dotenv()

app = FastAPI()
WEBHOOK_URL = os.getenv("GOOGLE_SHEET_WEBHOOK_URL", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

MODEL_CHAIN = [
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-pro"
]

EXCLUDED_DOMAINS = (
    "panoramafirm.pl", "pkt.pl", "aleo.com", "gowork.pl", "pracuj.pl",
    "olx.pl", "allegro.pl", "facebook.com", "linkedin.com", "instagram.com",
    "youtube.com", "wikipedia.org", "oferteo.pl", "biznesfinder.pl", "cylex-polska.pl"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
}

scanner_state = {
    "running": False,
    "city": "",
    "verified_today": 0,
    "daily_limit": 100,
    "current_status": "Idle — Select a Polish city and click Start",
    "logs": []
}

def add_log(msg: str):
    timestamp = time.strftime("%H:%M:%S")
    entry = f"[{timestamp}] {msg}"
    print(entry)
    scanner_state["logs"].insert(0, entry)
    scanner_state["logs"] = scanner_state["logs"][:50]

def has_valid_mx(domain: str) -> bool:
    try:
        records = dns.resolver.resolve(domain, "MX")
        return len(records) > 0
    except Exception:
        return False

def extract_polish_phones(text: str) -> list:
    pattern = r"(?:\+48[\s\-]?)?(?:\(?\d{2,3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}|\d{3}[\s\-]?\d{3}[\s\-]?\d{3})"
    matches = re.findall(pattern, text)
    cleaned = []
    for m in matches:
        digits = re.sub(r"\D", "", m)
        if len(digits) in (9, 11):
            formatted = f"+48 {digits[-9:-6]} {digits[-6:-3]} {digits[-3:]}"
            if formatted not in cleaned:
                cleaned.append(formatted)
    return cleaned[:2]

def extract_verified_emails(html_text: str, domain: str) -> list:
    emails = set(re.findall(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}", html_text))
    valid = []
    for em in emails:
        em_lower = em.lower()
        if any(ext in em_lower for ext in (".png", ".jpg", ".svg", ".webp", "sentry", "example")):
            continue
        if domain in em_lower or em_lower.startswith(("biuro@", "kontakt@", "info@", "sekretariat@", "sprzedaz@")):
            valid.append(em_lower)
    return list(dict.fromkeys(valid))

def screen_website_gaps(html_lower: str, soup: BeautifulSoup, base_url: str) -> dict:
    has_english = any(k in html_lower for k in ('href="/en', 'lang="en"', '/en/', 'english'))
    has_quote_form = any(k in html_lower for k in ('wycena', 'zapytanie ofertowe', 'formularz', 'quote', 'kalkulator'))
    has_chatbot = any(k in html_lower for k in ('tawk.to', 'tidio', 'livechat', 'intercom', 'chat-widget', 'czat', 'asystent'))
    has_client_portal = any(k in html_lower for k in ('strefa klienta', 'logowanie', 'panel klienta', 'b2b', 'sklep'))
    has_https = base_url.startswith("https://")

    missing = []
    offer_pl = []
    offer_en = []

    if not has_chatbot:
        missing.append("No 24/7 AI Sales Assistant / Live Chat")
        offer_pl.append("Asystent sprzedaży AI 24/7 na stronę (automatyczne odpowiadanie na zapytania klientów)")
        offer_en.append("24/7 AI Sales Assistant on website (automated customer inquiry handling & lead capture)")
    if not has_quote_form:
        missing.append("No Online Quotation / Inquiry Workflow")
        offer_pl.append("System szybkiej wyceny online i automatyczny CRM w Google Sheets")
        offer_en.append("Quick online quotation system and automated Google Sheets Sales CRM")
    if not has_english:
        missing.append("No English Language Version for Export/B2B")
        offer_pl.append("Nowoczesna wielojęzyczna strona WWW (PL/EN) dla klientów zagranicznych")
        offer_en.append("Modern bilingual website (PL/EN) ready for international B2B export clients")
    if not has_client_portal:
        missing.append("No B2B Order / Production Status Portal")
        offer_pl.append("Panel śledzenia zamówień i raportowania produkcji w czasie rzeczywistym")
        offer_en.append("Real-time order tracking and production reporting dashboard")
    if not has_https:
        missing.append("No SSL / Modern Mobile Optimization")
        offer_pl.append("Modernizacja strony WWW z certyfikatem bezpieczeństwa i pełną wersją mobilną")
        offer_en.append("Website modernization with SSL security and full mobile optimization")

    if not missing:
        missing.append("Internal Workflow & Quotation Follow-up Automation")
        offer_pl.append("Automatyzacja obiegu ofert i przypomnień w Google Sheets / Apps Script")
        offer_en.append("Quotation follow-up and reporting workflow automation in Google Sheets / Apps Script")

    return {
        "missing_summary": "; ".join(missing[:3]),
        "offer_pl": offer_pl[0],
        "offer_en": offer_en[0]
    }

def generate_bilingual_offer_drafts(company_name: str, city: str, snippet: str, audit: dict) -> tuple:
    fb_subj_pl = f"Współpraca i automatyzacja procesów dla {company_name} — BEright Automation"
    fb_subj_en = f"Workflow Automation & Digital Solutions for {company_name} — BEright Automation"

    fb_body_pl = (
        f"Dzień dobry,\n\n"
        f"Przeglądając stronę internetową firmy {company_name} ({city}), zwróciłem uwagę na Państwa działalność. "
        f"Zauważyłem, że na stronie brakuje obecnie rozwiązania takiego jak: {audit['missing_summary']}.\n\n"
        f"W BEright Automation pomagamy polskim firmom wdrażać praktyczne i przystępne cenowo narzędzia: "
        f"{audit['offer_pl']}, systemy CRM w Google Sheets oraz panele śledzenia zamówień.\n\n"
        f"Chętnie przygotuję bezpłatną, krótką wersję demonstracyjną dopasowaną do Państwa firmy. "
        f"Czy mogę przesłać krótki przykład działania?\n\n"
        f"Z poważaniem,\nSubrata Mondal\nBEright Automation | Łowicz\nTel: +48 510 820 441\n"
        f"Portfolio: https://webdev5047.github.io/potfolieo/"
    )

    fb_body_en = (
        f"Hello,\n\n"
        f"While reviewing the website of {company_name} ({city}), I noticed your manufacturing/business operations. "
        f"I observed that your public website currently does not feature: {audit['missing_summary']}.\n\n"
        f"At BEright Automation, we help Polish companies implement practical, affordable solutions: "
        f"{audit['offer_en']}, Google Sheets CRM systems, and production tracking dashboards.\n\n"
        f"I would be happy to prepare a free, short demo tailored to your company. "
        f"May I send over a brief example of how it works?\n\n"
        f"Best regards,\nSubrata Mondal\nBEright Automation | Łowicz\nTel: +48 510 820 441\n"
        f"Portfolio: https://webdev5047.github.io/potfolieo/"
    )

    if client:
        prompt = f"""
You are BEright Automation AI Business Development Manager.
Write a concise, polite, professional B2B outreach email in BOTH POLISH and ENGLISH (exact translation of each other) for a Polish company.

Company Name: {company_name}
City: {city}
Website Summary: {snippet}
Verified Observation (Missing on public site): {audit['missing_summary']}
Recommended BEright Automation Solution (PL): {audit['offer_pl']}
Recommended BEright Automation Solution (EN): {audit['offer_en']}

Rules:
- Introduce BEright Automation (affordable, medium-priced websites, Google Sheets CRM, production dashboards, and AI sales assistants, starting with a small pilot project).
- Mention ONLY the verified observation above politely without criticizing them.
- Offer a free short demo tailored to their business.
- Sign off as: Subrata Mondal, BEright Automation (Łowicz, Polska), Tel: +48 510 820 441, Portfolio: https://webdev5047.github.io/potfolieo/
- Return ONLY valid JSON with exact keys: "subject_pl", "body_pl", "subject_en", "body_en".
"""
        for model_name in MODEL_CHAIN:
            try:
                response = client.models.generate_content(model=model_name, contents=prompt)
                raw = response.text.strip()
                raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.MULTILINE).strip()
                parsed = json.loads(raw)
                fb_subj_pl = parsed.get("subject_pl", fb_subj_pl)
                fb_body_pl = parsed.get("body_pl", fb_body_pl)
                fb_subj_en = parsed.get("subject_en", fb_subj_en)
                fb_body_en = parsed.get("body_en", fb_body_en)
                time.sleep(2.5)
                break
            except Exception as e:
                add_log(f"Gemini {model_name} retry: {e}")
                time.sleep(2)

    combined_subject = f"[PL] {fb_subj_pl} || [EN] {fb_subj_en}"
    combined_draft = f"=== POLISH (PL) ===\n{fb_body_pl}\n\n=== ENGLISH (EN) ===\n{fb_body_en}"
    return combined_subject, combined_draft

def inspect_and_audit_site(url: str, city: str):
    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    domain = parsed.netloc.replace("www.", "").lower()

    if any(bad in domain for bad in EXCLUDED_DOMAINS):
        return None
    if not has_valid_mx(domain):
        return None

    pages = [base_url, urljoin(base_url, "/kontakt"), urljoin(base_url, "/kontakt.html"), urljoin(base_url, "/o-nas")]
    found_emails, found_phones = [], []
    company_title, snippet = domain, ""
    home_html, home_soup = "", None

    for page in pages:
        if not scanner_state["running"]:
            return None
        try:
            resp = requests.get(page, headers=HEADERS, timeout=10)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            if page == base_url:
                home_html = resp.text.lower()
                home_soup = soup
                if soup.title and soup.title.string:
                    company_title = soup.title.string.strip()[:80]
                meta_desc = soup.find("meta", attrs={"name": "description"})
                if meta_desc and meta_desc.get("content"):
                    snippet = meta_desc["content"].strip()[:220]

            found_emails.extend(extract_verified_emails(resp.text, domain))
            found_phones.extend(extract_polish_phones(soup.get_text(" ", strip=True)))
            if found_emails and found_phones and home_html:
                break
            time.sleep(1.5)
        except Exception:
            continue

    found_emails = list(dict.fromkeys(found_emails))
    found_phones = list(dict.fromkeys(found_phones))

    if not found_emails or not found_phones or not home_soup:
        return None

    audit = screen_website_gaps(home_html, home_soup, base_url)
    subject, draft_body = generate_bilingual_offer_drafts(company_title, city, snippet, audit)

    return {
        "company_name": company_title,
        "domain": domain,
        "website": base_url,
        "email": found_emails[0],
        "phone": ", ".join(found_phones),
        "snippet": f"Tel: {found_phones[0]} | Audit: {audit['missing_summary']} | {snippet}",
        "subject": subject,
        "draft": draft_body
    }

def slow_city_worker(city: str, limit: int):
    scanner_state["running"] = True
    scanner_state["city"] = city
    scanner_state["verified_today"] = 0
    scanner_state["daily_limit"] = limit
    add_log(f"Started SLOW Bilingual Screening & Draft Agent for: {city} (Limit: {limit})")

    queries = [
        f'zakład produkcyjny "{city}" kontakt email',
        f'producent fabryka "{city}" biuro@',
        f'obróbka metali drewna "{city}" kontakt telefon',
        f'firma produkcyjna "{city}" oferta kontakt',
        f'konstrukcje stalowe maszyny "{city}" biuro@',
        f'stolarnia meble produkcja "{city}" kontakt',
        f'drukarnia opakowania produkcja "{city}" kontakt',
        f'hurtownia magazyn produkcja "{city}" kontakt'
    ]

    seen_domains = set()

    while scanner_state["running"] and scanner_state["verified_today"] < limit:
        for q in queries:
            if not scanner_state["running"] or scanner_state["verified_today"] >= limit:
                break
            scanner_state["current_status"] = f"Searching {city}: {q}"
            add_log(f"Searching: {q}")
            try:
                with DDGS() as ddgs:
                    results = list(ddgs.text(q, region="pl-pl", max_results=25))
                for r in results:
                    if not scanner_state["running"] or scanner_state["verified_today"] >= limit:
                        break
                    href = r.get("href", "")
                    if not href.startswith("http"):
                        continue
                    domain = urlparse(href).netloc.replace("www.", "").lower()
                    if domain in seen_domains:
                        continue
                    seen_domains.add(domain)

                    scanner_state["current_status"] = f"Verifying & Screening {domain}..."
                    data = inspect_and_audit_site(href, city)
                    if data:
                        scanner_state["verified_today"] += 1
                        add_log(f"AUDITED & DRAFTED (PL+EN) #{scanner_state['verified_today']}: {data['company_name']}")
                        if WEBHOOK_URL:
                            payload = {
                                "action": "add_lead",
                                "companyName": data["company_name"],
                                "domain": data["domain"],
                                "hrEmail": data["email"],
                                "city": f"{city} (Tel: {data['phone']})",
                                "jobUrl": data["website"],
                                "pageSnippet": data["snippet"],
                                "emailSubject": data["subject"],
                                "coverLetterDraft": data["draft"]
                            }
                            try:
                                requests.post(WEBHOOK_URL, json=payload, timeout=15)
                                add_log(f"Saved PL+EN Draft to Sheet: {data['domain']}")
                            except Exception as e:
                                add_log(f"Sheet sync retry needed: {e}")

                    time.sleep(random.uniform(9.0, 15.0))
            except Exception as e:
                add_log(f"Cooldown 20s: {e}")
                time.sleep(20)

        if scanner_state["running"] and scanner_state["verified_today"] < limit:
            add_log(f"Completed pass for {city}. Resting 45s...")
            time.sleep(45)

    scanner_state["running"] = False
    scanner_state["current_status"] = f"Completed ({scanner_state['verified_today']} drafted in {city})"
    add_log(scanner_state["current_status"])

class ScanRequest(BaseModel):
    city: str
    limit: int = 100

class DraftUpdateRequest(BaseModel):
    rowNumber: int
    domain: str
    hrEmail: str
    emailSubject: str
    coverLetterDraft: str

@app.post("/api/start")
def start_scan(req: ScanRequest):
    if scanner_state["running"]:
        return {"ok": False, "message": "Scanner is already running!"}
    t = threading.Thread(target=slow_city_worker, args=(req.city, req.limit), daemon=True)
    t.start()
    return {"ok": True, "message": f"Started Bilingual Auto-Screening Agent for {req.city}"}

@app.post("/api/stop")
def stop_scan():
    scanner_state["running"] = False
    scanner_state["current_status"] = "Stopping safely..."
    add_log("Stop requested by user.")
    return {"ok": True}

@app.get("/api/status")
def get_status():
    return scanner_state

@app.get("/api/sheet-leads")
def get_sheet_leads():
    if not WEBHOOK_URL:
        return {"ok": False, "leads": []}
    try:
        res = requests.get(WEBHOOK_URL, timeout=15)
        return res.json()
    except Exception as e:
        return {"ok": False, "error": str(e), "leads": []}

@app.post("/api/update-draft")
def update_draft(req: DraftUpdateRequest):
    if not WEBHOOK_URL:
        return {"ok": False}
    try:
        payload = {
            "action": "update_draft",
            "rowNumber": req.rowNumber,
            "domain": req.domain,
            "hrEmail": req.hrEmail,
            "emailSubject": req.emailSubject,
            "coverLetterDraft": req.coverLetterDraft
        }
        res = requests.post(WEBHOOK_URL, json=payload, timeout=15)
        return res.json()
    except Exception as e:
        return {"ok": False, "error": str(e)}

@app.get("/", response_class=HTMLResponse)
def serve_dashboard():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()