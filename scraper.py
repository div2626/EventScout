
import hashlib
import json
import logging
import re
import sqlite3
import sys
import time
import uuid
import xml.etree.ElementTree as ET

from datetime import datetime, timezone,timedelta
from difflib import SequenceMatcher
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup


DB = "events.db"
AGENT = "EventScoutStudentBot/1.0"

FIELDS = [
    "title", "organizer", "start_at", "end_at", "timezone",
    "city", "mode", "venue", "registration_due",
    "registration_url", "category"
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("scraper.log")
    ]
)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path=None):
    c = sqlite3.connect(path or DB)
    c.row_factory = sqlite3.Row

    c.executescript(f"""
    CREATE TABLE IF NOT EXISTS events(
        event_id TEXT PRIMARY KEY,
        source_id TEXT NOT NULL,
        {",".join(f + " TEXT" for f in FIELDS)},
        content_hash TEXT,
        observed_at TEXT,
        current_status TEXT
    );

    CREATE TABLE IF NOT EXISTS links(
        source_id TEXT,
        url TEXT,
        event_id TEXT REFERENCES events,
        cancelled INTEGER,
        PRIMARY KEY(source_id, url)
    );

    CREATE TABLE IF NOT EXISTS changes(
        id INTEGER PRIMARY KEY,
        event_id TEXT,
        change_type TEXT,
        detail TEXT,
        at TEXT,
        notification_state TEXT DEFAULT 'pending',
        sent_at TEXT
    );

    CREATE TABLE IF NOT EXISTS sources(
        source_id TEXT PRIMARY KEY,
        last_checked TEXT,
        ok INTEGER
    );
    """)

    return c


def fetch(url, tries=3):
    if not url.startswith(("http://", "https://")):
        return Path(url).read_text(encoding="utf-8")

    p = urlparse(url)

    robots_url = f"{p.scheme}://{p.netloc}/robots.txt"

    response = requests.get(
        robots_url,
        headers={"User-Agent": AGENT},
        timeout=10
    )

    if response.status_code in (401, 403) or response.status_code >= 500:
        raise PermissionError("robots.txt unavailable or forbidden")

    robots = RobotFileParser()
    robots.parse(response.text.splitlines() if response.ok else [])

    if not robots.can_fetch(AGENT, url):
        raise PermissionError("Blocked by robots.txt")

    for attempt in range(tries):
        time.sleep(max(2, robots.crawl_delay(AGENT) or 0) * (attempt + 1))

        try:
            res = requests.get(
                url,
                headers={"User-Agent": AGENT},
                timeout=15
            )
            res.raise_for_status()
            return res.text

        except requests.RequestException:
            if attempt == tries - 1:
                raise


def first(value):
    if isinstance(value, list):
        return value[0] if value else {}

    return value if isinstance(value, dict) else {}


def find_events(node):
    if isinstance(node, list):
        for item in node:
            yield from find_events(item)

    elif isinstance(node, dict):
        types = node.get("@type", [])

        if isinstance(types, str):
            types = [types]

        if any(str(t).endswith(("Event", "Hackathon")) for t in types):
            yield node

        for value in node.values():
            if isinstance(value, (dict, list)):
                yield from find_events(value)


def parse(html, page_url=""):
    soup = BeautifulSoup(html, "html.parser")

    # --------------------------------
    # 1. JSON-LD EVENT EXTRACTION
    # --------------------------------

    scripts = soup.find_all(
        "script",
        type="application/ld+json"
    )

    for tag in scripts:
        try:
            data = json.loads(tag.string or tag.get_text())
        except (json.JSONDecodeError, TypeError):
            continue

        found = next(find_events(data), None)

        if not found or not found.get("name") or not found.get("startDate"):
            continue

        loc = first(found.get("location"))
        offer = first(found.get("offers"))
        org = first(found.get("organizer"))

        address = loc.get("address", {})

        if isinstance(address, dict):
            city = address.get("addressLocality", "")
        else:
            city = str(address)

        start = str(found["startDate"])

        aware = re.search(
            r"T.*(Z|[+-]\d\d:?\d\d)$",
            start
        )

        attendance = str(
            found.get("eventAttendanceMode", "")
        )

        registration_url = offer.get("url", "")

        if not str(registration_url).startswith(("http://", "https://")):
            registration_url = ""

        event = {
            "title": str(found["name"]).strip(),
            "organizer": org.get("name", "Unknown"),
            "start_at": start,
            "end_at": str(found.get("endDate", "")),
            "timezone": aware.group(1) if aware else "unverified",
            "city": str(city).strip().title(),
            "mode": (
                "online" if "Online" in attendance
                else "hybrid" if "Mixed" in attendance
                else "offline" if "Offline" in attendance
                else "unknown"
            ),
            "venue": str(loc.get("name", "")),
            "registration_due": str(offer.get("validThrough", "")),
            "registration_url": registration_url,
            "category": str(found.get("keywords", "General"))
        }

        cancelled = "cancelled" in str(
            found.get("eventStatus", "")
        ).lower()

        return event, cancelled

    # --------------------------------
    # 2. FOSS UNITED PAGE EXTRACTION
    # --------------------------------

    title_tag = soup.find("h1")

    title = (
        title_tag.get_text(" ", strip=True)
        if title_tag else ""
    )

    description_tag = soup.find(
        "meta",
        property="og:description"
    )

    description = (
        description_tag.get("content", "")
        if description_tag else ""
    )

    date_match = re.search(
        r"\b(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b",
        description
    )

    # Extract city from URL
    parts = urlparse(page_url).path.strip("/").split("/")

    city = ""

    if len(parts) >= 3 and parts[0] == "c":
        city = parts[1].replace("-", " ").title()

    # Extract venue
    page_text = soup.get_text(" ", strip=True)

    venue = ""

    venue_match = re.search(
        r"\d{1,2}\s*-\s*\d{1,2}\s+[A-Za-z]+\s+\d{4}"
        r".*?(?:AM|PM)\s+(.+?)\s+"
        r"(?:Buy Ticket|TALK PROPOSALS)",
        page_text,
        re.IGNORECASE
    )

    if venue_match:
        venue = venue_match.group(1).strip()

    # Extract registration URL
    registration_url = ""

    for link in soup.find_all("a", href=True):
        link_text = link.get_text(" ", strip=True).lower()
        href = link["href"]

        if (
            "buy ticket" in link_text
            or "register" in link_text
            or "buy-tickets" in href.lower()
            or "/rsvp" in href.lower()
        ):
            registration_url = urljoin(
                "https://fossunited.org",
                href
            )
            break

    if title and date_match:
        event = {
            "title": title,
            "organizer": "FOSS United",
            "start_at": date_match.group(1),
            "end_at": "",
            "timezone": "unverified",
            "city": city,
            "mode": "offline",
            "venue": venue,
            "registration_due": "",
            "registration_url": registration_url,
            "category": "General"
        }

        return event, False

    raise ValueError("No valid Event data found on page")


def norm(value):
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def duplicate(c, event, source):
    for row in c.execute(
        "SELECT * FROM events WHERE source_id != ?",
        (source,)
    ):
        same_date = (
            str(row["start_at"])[:10]
            == str(event["start_at"])[:10]
        )

        same_organizer = (
            norm(row["organizer"]) == norm(event["organizer"])
        )

        similar_title = (
            SequenceMatcher(
                None,
                norm(row["title"]),
                norm(event["title"])
            ).ratio() > 0.85
        )

        if same_date and same_organizer and similar_title:
            return row["event_id"]

    return None


def log_change(c, event_id, kind, detail):
    c.execute(
        """
        INSERT INTO changes(event_id, change_type, detail, at)
        VALUES (?, ?, ?, ?)
        """,
        (event_id, kind, detail, now())
    )


def save(c, source, url, event, cancelled):
    link = c.execute(
        "SELECT event_id FROM links WHERE source_id=? AND url=?",
        (source, url)
    ).fetchone()

    event_id = (
        link["event_id"]
        if link
        else duplicate(c, event, source) or uuid.uuid4().hex
    )

    c.execute(
        "INSERT OR REPLACE INTO links VALUES (?, ?, ?, ?)",
        (source, url, event_id, int(cancelled))
    )

    old = c.execute(
        "SELECT * FROM events WHERE event_id=?",
        (event_id,)
    ).fetchone()

    status_row = c.execute(
        "SELECT MAX(cancelled) FROM links WHERE event_id=?",
        (event_id,)
    ).fetchone()

    status = "cancelled" if status_row[0] else "scheduled"

    digest = hashlib.sha256(
        json.dumps(event, sort_keys=True).encode()
    ).hexdigest()

    if not old:
        c.execute(
            f"INSERT INTO events VALUES ({','.join('?' for _ in range(16))})",
            (
                event_id,
                source,
                *[event[field] for field in FIELDS],
                digest,
                now(),
                status
            )
        )

        log_change(c, event_id, "new", event["title"])
        return

    if status != old["current_status"]:
        log_change(c, event_id, status, event["title"])

    if old["source_id"] == source:
        differences = [
            f"{field}: {old[field]} -> {event[field]}"
            for field in FIELDS
            if old[field] != event[field]
        ]

        if differences:
            log_change(
                c,
                event_id,
                "updated",
                "; ".join(differences)
            )

        c.execute(
            f"""
            UPDATE events
            SET {','.join(field + '=?' for field in FIELDS)},
                content_hash=?
            WHERE event_id=?
            """,
            (*[event[field] for field in FIELDS], digest, event_id)
        )

    c.execute(
        """
        UPDATE events
        SET current_status=?, observed_at=?
        WHERE event_id=?
        """,
        (status, now(), event_id)
    )


# --------------------------------
# RSS AND ATOM FEED LINKS
# --------------------------------


def feed_links(xml_text, base_url):
    root = ET.fromstring(xml_text)
    links = []

    for item in root.iter():
        tag = item.tag.split("}")[-1].lower()

        if tag == "item":
            for child in item:
                child_tag = child.tag.split("}")[-1].lower()

                if child_tag == "link" and child.text:
                    links.append(urljoin(base_url, child.text.strip()))

        elif tag == "entry":
            for child in item:
                child_tag = child.tag.split("}")[-1].lower()

                if child_tag == "link":
                    href = child.attrib.get("href")

                    if href:
                        links.append(urljoin(base_url, href))

    allowed = []

    for link in links:
        parsed = urlparse(link)

        if parsed.scheme in ("http", "https") and parsed.hostname:
            allowed.append(link)

    return list(dict.fromkeys(allowed))

def parse_atom_events(xml_text):
    root = ET.fromstring(xml_text)
    events = []

    for entry in root.iter():
        if entry.tag.split("}")[-1].lower() != "entry":
            continue

        title = ""
        url = ""
        organizer = "Unknown"
        category = "General"
        content = ""

        for child in entry:
            tag = child.tag.split("}")[-1].lower()

            if tag == "title":
                title = child.text or ""

            elif tag == "link" and child.attrib.get("rel") == "alternate":
                url = child.attrib.get("href", "")

            elif tag == "author":
                name = child.find("{*}name")
                if name is not None:
                    organizer = name.text or "Unknown"

            elif tag == "category":
                category = child.attrib.get("term", "General")

            elif tag == "content":
                content = child.text or ""

        soup = BeautifulSoup(content, "html.parser")
        details = soup.get_text(" ", strip=True)

        def get_value(label, next_label):
            match = re.search(
                rf"{label}:\s*(.*?)\s*(?={next_label}:|$)",
                details,
                re.IGNORECASE
            )
            return match.group(1).strip() if match else ""

        start = get_value("Start", "End")
        end = get_value("End", "Must Attend")
        location = get_value("Location", "Start")

        def convert_date(value):
            if not value:
                return ""
            try:
                return datetime.strptime(
                    value, "%d %B %Y, %I:%M %p"
                ).replace(tzinfo=timezone(timedelta(hours=5, minutes=30))).isoformat()
            except ValueError:
                return ""

        event = {
            "title": title.strip(),
            "organizer": organizer,
            "start_at": convert_date(start),
            "end_at": convert_date(end),
            "timezone": "+05:30",
            "city": location,
            "mode": "online" if location.lower() == "online" else "offline",
            "venue": location,
            "registration_due": "",
            "registration_url": url,
            "category": category
        }

        if event["title"] and event["start_at"]:
            events.append((url, event, False))

    return events



def run(config="sources.json"):
    c = connect()

    try:
        sources = json.loads(Path(config).read_text(encoding="utf-8"))

        for source in sources:
            source_id = source["id"]
            ok = True

            try:
                source_type = source.get("type", "").lower()

                # ICS calendar support
                if source_type == "ics":
                    import real

                    found = list(real.read(source, fetch))
                    ok = bool(found)

                    for key, event, cancelled in found:
                        with c:
                            save(c, source_id, key, event, cancelled)

                # RSS / ATOM support
                elif source_type in ("rss", "atom"):
                    feed = fetch(source["url"])
                    found = list(parse_atom_events(feed))
                    ok = bool(found)

                    for url, event, cancelled in found:
                        try:
                            with c:
                                save(c, source_id, url, event, cancelled)

                            logging.info("Processed: %s", event["title"])

                        except Exception as ex:
                            ok = False
                            logging.error("%s: %s", url, ex)

                else:
                    ok = False
                    logging.warning(
                        "%s: unsupported source type %s",
                        source_id,
                        source_type
                    )

            except Exception as ex:
                ok = False
                logging.error(
                    "%s failed: %s",
                    source_id,
                    ex
                )

            with c:
                c.execute(
                    """
                    INSERT OR REPLACE INTO sources
                    VALUES (?, ?, ?)
                    """,
                    (source_id, now(), int(ok))
                )

        # Log pending alerts
        with c:
            pending = c.execute(
                """
                SELECT * FROM changes
                WHERE notification_state='pending'
                """
            ).fetchall()

            for record in pending:
                logging.info(
                    "ALERT %s: %s",
                    record["change_type"],
                    record["detail"]
                )

                c.execute(
                    """
                    UPDATE changes
                    SET notification_state='logged', sent_at=?
                    WHERE id=?
                    """,
                    (now(), record["id"])
                )

    finally:
        c.close()


if __name__ == "__main__":
    while True:
        run()

        if "--every" not in sys.argv:
            break

        interval = int(sys.argv[sys.argv.index("--every") + 1])
        time.sleep(60 * max(1, interval))
