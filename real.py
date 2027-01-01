"""Real source: an official calendar (ICS) feed, plus scraping of each event page."""
import logging, re
from bs4 import BeautifulSoup
from icalendar import Calendar

CITIES = ["Bengaluru", "Bangalore", "Chennai", "Coimbatore", "Vellore", "Hyderabad", "Mumbai",
          "Pune", "Delhi", "Kochi", "Kolkata", "Mangalore", "Mysore", "Lucknow"]
TOPICS = {"Hackathon": r"hack", "AI": r"\b(ai|ml|llm)\b", "Python": r"python",
          "Hardware": r"hardware|arduino|rtos", "Meetup": r"meet", "Workshop": r"workshop"}

def describe(url, fetch):
    """Scrape the event page's description. A failure is logged, not fatal."""
    try:
        tag = BeautifulSoup(fetch(url), "html.parser").find("meta", attrs={"name": "description"})
        return tag.get("content", "") if tag else ""
    except Exception as ex:
        logging.warning("page %s: %s", url, ex); return ""

def read(source, fetch):
    cal = Calendar.from_ical(fetch(source["url"]))
    for item in cal.walk("VEVENT"):
        try:
            title, start = str(item["SUMMARY"]), item.decoded("DTSTART")
            end = item.decoded("DTEND").isoformat() if "DTEND" in item else ""
            link = str(item.get("URL", ""))
            link = link if link.startswith("https://") else ""
            place = str(item.get("LOCATION", ""))
            text = f"{title} {item.get('DESCRIPTION', '')} {describe(link, fetch) if link else ''}"
            offset = start.strftime("%z") if hasattr(start, "hour") else ""
            online = re.search(r"online|jitsi|meet\.google|zoom", place, re.I)
            city = next((c for c in CITIES if c.lower() in f"{place} {title}".lower()), "Other")
            e = dict(title=title.strip(), organizer=source["organizer"], start_at=start.isoformat(), end_at=end,
                     timezone=offset or "unverified", city="Bengaluru" if city == "Bangalore" else city,
                     mode="online" if online else "offline" if place else "unknown", venue=place,
                     registration_due="", registration_url=link,
                     category=next((k for k, p in TOPICS.items() if re.search(p, text, re.I)), "General"))
            yield str(item.get("UID") or link or title), e, str(item.get("STATUS", "")) == "CANCELLED"
        except Exception as ex:
            logging.error("skipped one event: %s", ex)