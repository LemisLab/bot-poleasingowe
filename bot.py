import os
import json
import re
import smtplib
from datetime import datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

# ====================== KONFIGURACJA ======================
BASE_URL = "https://poleasingowe.pl"
LIST_URL = "https://poleasingowe.pl/en/auctions/list/pub/all/vehicles/ecr_cartypess"
MAX_PAGES = 8          # ile stron sprawdzać (wystarczy – najbliższe aukcje są na początku)
MAX_DAYS = 5           # aukcje kończące się za maksymalnie 5 dni
SENT_FILE = "wyslane_aukcje.json"
# ==========================================================

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}


def load_sent():
    if os.path.exists(SENT_FILE):
        with open(SENT_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_sent(sent_ids):
    with open(SENT_FILE, "w", encoding="utf-8") as f:
        json.dump(list(sent_ids), f, ensure_ascii=False, indent=2)


def parse_end_time(time_text):
    """
    Przykłady tekstu: "18 hours (22-12-2026 10:00)" lub "1 day (23-12-2026 12:00)"
    Zwraca datetime lub None.
    """
    match = re.search(r"\((\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2})\)", time_text)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), "%d-%m-%Y %H:%M")
    except ValueError:
        return None


def extract_auction_id(url):
    # np. .../mercedes-benz-gle-300-d-4matic-suv/9oo78jv9?source= → 9oo78jv9
    parts = url.rstrip("/").split("/")
    for part in reversed(parts):
        if part and "?" not in part and len(part) > 5:
            return part.split("?")[0]
    return url


def scrape_auctions():
    auctions = []
    now = datetime.now()
    max_end = now + timedelta(days=MAX_DAYS)

    for page in range(1, MAX_PAGES + 1):
        url = LIST_URL if page == 1 else f"{LIST_URL}?page={page}"
        print(f"Pobieram stronę {page}: {url}")

        try:
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
        except Exception as e:
            print(f"Błąd pobierania strony {page}: {e}")
            break

        soup = BeautifulSoup(resp.text, "html.parser")
        cards = soup.select("div.row.h-100")

        if not cards:
            print("Brak kart – kończę.")
            break

        page_has_recent = False

        for card in cards:
            # Tytuł i link
            title_tag = card.select_one("h2.header-small a")
            if not title_tag:
                continue

            title = title_tag.get_text(strip=True)
            link = title_tag.get("href", "")
            if link and not link.startswith("http"):
                link = urljoin(BASE_URL, link)

            # Cena
            price_tag = card.select_one("span.listing-price")
            price = price_tag.get_text(strip=True).replace("\n", " ") if price_tag else "brak ceny"

            # Czas zakończenia
            time_tag = card.select_one("div.otter-card__time")
            time_text = time_tag.get_text(" ", strip=True) if time_tag else ""
            end_dt = parse_end_time(time_text)

            if end_dt is None:
                continue

            # Filtr czasu: kończy się w ciągu MAX_DAYS dni
            if end_dt > max_end:
                continue

            page_has_recent = True
            auction_id = extract_auction_id(link)

            auctions.append({
                "id": auction_id,
                "title": title,
                "price": price,
                "link": link,
                "ends": end_dt.strftime("%d-%m-%Y %H:%M")
            })

        # Jeśli na tej stronie nie było już aukcji ≤ 5 dni – kolejne strony też nie będą (zakładamy sortowanie)
        if not page_has_recent and page > 2:
            print("Brak dalszych aukcji kończących się wkrótce – stop.")
            break

    return auctions


def send_email(new_auctions):
    email_user = os.environ.get("EMAIL_USER")
    email_pass = os.environ.get("EMAIL_PASS")
    email_to = os.environ.get("EMAIL_TO")

    if not all([email_user, email_pass, email_to]):
        print("Brak sekretów EMAIL_USER / EMAIL_PASS / EMAIL_TO")
        return False

    # Budujemy ładny HTML
    rows = ""
    for a in new_auctions:
        rows += f"""
        <tr>
            <td style="padding:12px; border-bottom:1px solid #eee;">
                <strong>{a['title']}</strong><br>
                <span style="color:#c00; font-size:1.1em;">{a['price']}</span><br>
                <small>Kończy się: {a['ends']}</small><br>
                <a href="{a['link']}" style="color:#0066cc;">Zobacz aukcję →</a>
            </td>
        </tr>
        """

    html = f"""
    <html>
    <body style="font-family:Arial,sans-serif; max-width:700px; margin:0 auto;">
        <h2 style="color:#1a1a1a;">Nowe oferty poleasingowe (kończą się ≤ {MAX_DAYS} dni)</h2>
        <p>Znaleziono <strong>{len(new_auctions)}</strong> nowych aukcji:</p>
        <table style="width:100%; border-collapse:collapse;">
            {rows}
        </table>
        <p style="margin-top:30px; color:#888; font-size:0.9em;">
            Bot automatyczny – GitHub Actions<br>
            Strona: poleasingowe.pl
        </p>
    </body>
    </html>
    """

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"Nowe aukcje poleasingowe – {len(new_auctions)} ofert"
    msg["From"] = email_user
    msg["To"] = email_to
    msg.attach(MIMEText(html, "html"))

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(email_user, email_pass)
            server.sendmail(email_user, email_to, msg.as_string())
        print(f"Wysłano mail z {len(new_auctions)} ofertami")
        return True
    except Exception as e:
        print(f"Błąd wysyłania maila: {e}")
        return False


def main():
    print("Start bota –", datetime.now().strftime("%Y-%m-%d %H:%M"))
    sent = load_sent()
    print(f"Już wysłanych wcześniej: {len(sent)}")

    all_auctions = scrape_auctions()
    print(f"Znaleziono łącznie {len(all_auctions)} aukcji kończących się ≤ {MAX_DAYS} dni")

    new_auctions = [a for a in all_auctions if a["id"] not in sent]

    if not new_auctions:
        print("Brak nowych ofert – nie wysyłam maila.")
        return

    print(f"Nowe oferty: {len(new_auctions)}")
    if send_email(new_auctions):
        # Dopiero po udanym wysłaniu zapisujemy ID
        for a in new_auctions:
            sent.add(a["id"])
        save_sent(sent)
        print("Zaktualizowano plik wyslane_aukcje.json")


if __name__ == "__main__":
    main()
