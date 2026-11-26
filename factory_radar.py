import os
import re
import time
import requests
import dns.resolver
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
from ddgs import DDGS
from dotenv import load_dotenv

load_dotenv()

WEBHOOK_URL = os.getenv("GOOGLE_SHEET_WEBHOOK_URL", "").strip()
DAILY_LIMIT = 100

# যেসব ডিরেক্টরি বা জব পোর্টাল বাদ দিতে হবে (শুধু আসল ফ্যাক্টরি ওয়েবসাইট নেওয়া হবে)
EXCLUDED_DOMAINS = (
    "panoramafirm.pl", "pkt.pl", "aleo.com", "gowork.pl", "pracuj.pl",
    "olx.pl", "allegro.pl", "facebook.com", "linkedin.com", "instagram.com",
    "youtube.com", "wikipedia.org", "oferteo.pl", "biznesfinder.pl", "cylex-polska.pl"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36"
}

def has_valid_mx(domain: str) -> bool:
    try:
        records = dns.resolver.resolve(domain, "MX")
        return len(records) > 0
    except Exception:
        return False

def extract_polish_phones(text: str) -> list:
    # পোলিশ ফোন নম্বর (+48 বা 9-ডিজিট নম্বর) যাচাই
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
        # ডোমেইন ম্যাচ বা অফিসিয়াল বিজনেস ইমেইল অগ্রাধিকার
        if domain in em_lower or em_lower.startswith(("biuro@", "kontakt@", "info@", "sekretariat@", "sprzedaz@")):
            valid.append(em_lower)
    return list(dict.fromkeys(valid))

def inspect_factory_site(url: str):
    parsed = urlparse(url)
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    domain = parsed.netloc.replace("www.", "").lower()

    if any(bad in domain for bad in EXCLUDED_DOMAINS):
        return None
    if not has_valid_mx(domain):
        print(f"  [SKIP] {domain} -> No active MX mail server")
        return None

    pages_to_check = [base_url, urljoin(base_url, "/kontakt"), urljoin(base_url, "/kontakt.html"), urljoin(base_url, "/o-nas")]
    found_emails = []
    found_phones = []
    company_title = domain
    snippet = ""

    for page in pages_to_check:
        try:
            resp = requests.get(page, headers=HEADERS, timeout=10)
            if resp.status_code != 200:
                continue
            soup = BeautifulSoup(resp.text, "html.parser")
            if page == base_url and soup.title and soup.title.string:
                company_title = soup.title.string.strip()[:80]
                meta_desc = soup.find("meta", attrs={"name": "description"})
                if meta_desc and meta_desc.get("content"):
                    snippet = meta_desc["content"].strip()[:220]

            text_content = soup.get_text(" ", strip=True)
            found_emails.extend(extract_verified_emails(resp.text, domain))
            found_phones.extend(extract_polish_phones(text_content))

            if found_emails and found_phones:
                break
        except Exception:
            continue

    found_emails = list(dict.fromkeys(found_emails))
    found_phones = list(dict.fromkeys(found_phones))

    # ১০০% ভেরিফাই: আসল ইমেইল এবং আসল ফোন নম্বর দুটোই থাকতে হবে
    if not found_emails or not found_phones:
        print(f"  [SKIP] {domain} -> Missing verified email or phone")
        return None

    return {
        "company_name": company_title,
        "domain": domain,
        "website": base_url,
        "email": found_emails[0],
        "phone": ", ".join(found_phones),
        "snippet": snippet or "Verified Polish manufacturing / factory website."
    }

def run_city_factory_scan(city: str):
    print(f"\n=== BEright Automation Factory Radar | Target City: {city} ===")
    queries = [
        f'zakład produkcyjny "{city}" kontakt email',
        f'producent fabryka "{city}" biuro@',
        f'produkcja obróbka metali drewna "{city}" kontakt',
        f'firma produkcyjna "{city}" telefon email'
    ]

    verified_count = 0
    seen_domains = set()

    with DDGS() as ddgs:
        for q in queries:
            if verified_count >= DAILY_LIMIT:
                break
            print(f"\n[SEARCH] Query: {q}")
            try:
                results = ddgs.text(q, region="pl-pl", max_results=15)
                for r in results:
                    if verified_count >= DAILY_LIMIT:
                        break
                    href = r.get("href", "")
                    if not href.startswith("http"):
                        continue
                    domain = urlparse(href).netloc.replace("www.", "").lower()
                    if domain in seen_domains:
                        continue
                    seen_domains.add(domain)

                    print(f"[CHECK] Inspecting {domain}...")
                    data = inspect_factory_site(href)
                    if data:
                        verified_count += 1
                        print(f"  [VERIFIED #{verified_count}] {data['company_name']} | {data['email']} | {data['phone']}")
                        if WEBHOOK_URL:
                            payload = {
                                "action": "add_lead",
                                "companyName": data["company_name"],
                                "domain": data["domain"],
                                "hrEmail": data["email"],
                                "city": f"{city} (Tel: {data['phone']})",
                                "jobUrl": data["website"],
                                "pageSnippet": f"Phone: {data['phone']} | {data['snippet']}"
                            }
                            try:
                                res = requests.post(WEBHOOK_URL, json=payload, timeout=15)
                                print(f"  [SHEET SYNC] Status: {res.status_code}")
                            except Exception as e:
                                print(f"  [SHEET ERROR] {e}")
                    time.sleep(1.5)
            except Exception as e:
                print(f"[SEARCH ERROR] {e}")

    print(f"\n=== Completed {city}: {verified_count}/{DAILY_LIMIT} 100% Verified Factories Saved ===")

if __name__ == "__main__":
    target_city = input("Enter Polish City Name (e.g., Łowicz, Skierniewice, Sochaczew): ").strip() or "Łowicz"
    run_city_factory_scan(target_city)