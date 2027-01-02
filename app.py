
from datetime import datetime, timedelta, timezone
from flask import Flask, Response, redirect, render_template_string, request
import scraper

app = Flask(__name__)

def when(s, fallback=None):
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError: return fallback

def status(e):
    if e["current_status"] == "cancelled": return "cancelled"
    t, start = datetime.now(timezone.utc), when(e["start_at"])
    if not start: return "unverified"
    end = when(e["end_at"], start + timedelta(hours=3))
    return "upcoming" if t < start else "ongoing" if t <= end else "passed"

PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><title>EventScout Dashboard</title><style>
:root{--bg:#f3f5f9;--card:#fff;--ink:#172033;--line:#dde2ea;box-sizing:border-box;padding-top:env(safe-area-inset-top,0px);padding-bottom:env(safe-area-inset-bottom,0px)}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif;display:flex;min-height:100vh}
nav{width:190px;flex:none;background:#14213d;color:#fff;padding:20px}nav a{display:block;color:#fff;text-decoration:none;margin:12px 0}
main{flex:1;min-width:0;padding:20px}h1{margin:0 0 12px}h2{font-size:1.05rem;margin:0 0 10px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:14px;margin-bottom:14px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:14px}.grid .card{margin:0}
.num{font-size:2rem;font-weight:700}.bar{height:10px;background:#3567e0;border-radius:5px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:9px;border-bottom:1px solid var(--line)}
input,select,button{font:inherit;padding:7px;margin:0 4px 8px 0}
a{
    color:#14213d;
    font-weight:600;
    text-decoration:none;
}
a:hover{
    color:#3567e0;
    text-decoration:underline;
}
button{
    background:#14213d;
    color:white;
    border:0;
    border-radius:6px;
    cursor:pointer;
}
button:hover{
    background:#3567e0;
}
@media(max-width:600px){body{display:block}nav a{display:inline-block;margin-right:12px}nav{width:auto}}
</style></head><body><nav><h2>EventScout</h2><a href="/">Home</a><a href="#top">Overview</a><a href="#events">Events</a><a href="#changes">Changes</a></nav><main id="top"><h1>Dashboard</h1>
<form method=post action=/refresh><button>Refresh events</button></form>
{% for s in sources %}<small>{{s.source_id}}: checked {{s.last_checked}} {{'(fresh)' if s.fresh else '(stale or failed)'}}</small><br>{% endfor %}
<div class=grid><div class=card>Total events<div class=num>{{events|length}}</div></div>
{% for s in ['upcoming','ongoing','cancelled'] %}<div class=card>{{s|title}}<div class=num>{{events|selectattr('status','equalto',s)|list|length}}</div></div>{% endfor %}</div>
<div class=grid>{% for key,label in [('category','Events by topic'),('city','Events by city')] %}<div class=card><h2>{{label}}</h2>
{% for name,items in events|groupby(key) %}{{name}}: {{items|list|length}}<div class=bar style="width:{{100*(items|list|length)/(events|length)}}%"></div>{% endfor %}</div>{% endfor %}</div>
<div class=card id=events><h2>Events</h2>
<form><input name=q placeholder="Search" value="{{a.q}}"><select name=category><option value="">All topics</option>{% for x in cats %}<option {{'selected' if a.category==x}}>{{x}}</option>{% endfor %}</select>
<select name=city><option value="">All cities</option>{% for x in cities %}<option {{'selected' if a.city==x}}>{{x}}</option>{% endfor %}</select>
<label>Register by <input type=date name=due value="{{a.due}}"></label><button>Filter</button></form>
<div class=scroll><table><tr><th>Date<th>Event<th>City<th>Mode<th>Status<th>Timezone<th>Register by<th>Source<th>Links</tr>
{% for e in events %}<tr><td>{{e.start_at[:16]|replace('T',' ')}}<td>{{e.title}}<br><small>{{e.organizer}}</small><td>{{e.city}}<td>{{e.mode}}<td>{{e.status}}{% if e.clash %}<br><small>Same-day clash</small>{% endif %}<td>{{e.timezone}}<td>{{e.registration_due[:10]}}<td>{{e.source_id}}
<td>{% if e.registration_url %}<a href="{{e.registration_url}}">Register</a>{% endif %}</tr>
{% else %}<tr><td colspan=9>No events. Press Refresh events or clear filters.</tr>{% endfor %}</table></div></div><div class="card" id="calendar">
<h2>Event Calendar</h2>
{% for day, items in events|groupby('start_at') %}
<p><b>{{day[:10]}}</b></p>
{% for e in items %}
<p>📅 {{e.title}}</p>
{% endfor %}
{% endfor %}
</div>
<div class=card id=changes><h2>Recent changes</h2>{% for c in changes %}<p><b>{{c.change_type}}</b>: {{c.detail}} <small>{{c.at}}</small></p>{% endfor %}</div></main></body></html>"""

@app.get("/")
def home():
    return """<!doctype html><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><title>EventScout</title>
<body style="font-family:system-ui;text-align:center;padding:80px 16px;background:#14213d;color:#fff">
<h1>Welcome to EventScout</h1><p>Workshops, hackathons and tech events in one place.</p>
<p><a href="/dashboard" style="display:inline-block;background:#ffc43d;color:#14213d;padding:12px 24px;border-radius:8px;font-weight:bold;text-decoration:none">Open dashboard</a></p></body>"""

@app.get("/dashboard")
def dashboard():
    c, a = scraper.connect(), request.args
    rows = [dict(r) for r in c.execute("SELECT * FROM events ORDER BY start_at")]
    events = [dict(r, status=status(r)) for r in rows
              if a.get("q", "").lower() in f"{r['title']} {r['organizer']} {r['city']}".lower()
              and a.get("category", "") in ("", r["category"])
              and (not a.get("due") or "" < r["registration_due"][:10] <= a["due"])]
    if a.get("city"): events = [e for e in events if e["city"] == a["city"]]
    days = [e["start_at"][:10] for e in events if e["status"] != "cancelled"]
    for e in events: e["clash"] = e["status"] != "cancelled" and days.count(e["start_at"][:10]) > 1
    limit = datetime.now(timezone.utc) - timedelta(hours=24)
    sources = [dict(s, fresh=s["ok"] and when(s["last_checked"]) > limit) for s in c.execute("SELECT * FROM sources")]
    return render_template_string(PAGE, events=events, a=a, sources=sources,
        cities=sorted({r["city"] for r in rows}),
        cats=sorted({r["category"] for r in rows}),
        changes=c.execute("SELECT * FROM changes ORDER BY id DESC LIMIT 10").fetchall())

@app.post("/refresh")
def refresh():
    scraper.run(); return redirect("/dashboard")

@app.get("/ics/<eid>")
def ics(eid):
    e = scraper.connect().execute("SELECT * FROM events WHERE event_id=?", (eid,)).fetchone()
    if not e: return "Not found", 404
    def stamp(s):
        d = when(s)
        if not d: return None
        return d.strftime("%Y%m%dT%H%M%S") if e["timezone"] == "unverified" else d.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    def esc(s): return s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", " ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//EventScout//EN", "BEGIN:VEVENT",
             f"UID:{eid}@eventscout", f"DTSTAMP:{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}",
             f"DTSTART:{stamp(e['start_at'])}", f"SUMMARY:{esc(e['title'])}", f"LOCATION:{esc(e['venue'] + ' ' + e['city'])}"]
    if e["end_at"] and stamp(e["end_at"]): lines.append(f"DTEND:{stamp(e['end_at'])}")
    if e["current_status"] == "cancelled": lines.append("STATUS:CANCELLED")
    return Response("\r\n".join(lines + ["END:VEVENT", "END:VCALENDAR", ""]), mimetype="text/calendar",
                    headers={"Content-Disposition": "attachment; filename=event.ics"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
