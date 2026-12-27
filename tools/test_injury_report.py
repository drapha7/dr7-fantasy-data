"""Offline check of the injury report reader: python tools/test_injury_report.py (needs reportlab)."""
import io, json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pull
from datetime import datetime
from reportlab.pdfgen import canvas
P1 = "289,533:Injury|356,533:Report:|438,533:12/27/26|540,533:05:00|602,533:PM|399,50:Page|420,50:1|23,480:Game|53,480:Date|120,480:Game|149,480:Time|200,480:Matchup|264,480:Team|425,480:Player|457,480:Name|586,480:Current|624,480:Status|666,480:Reason|24,459:12/27/2026|121,459:03:30|146,459:(ET)|201,459:OKC@HOU|265,459:Oklahoma|309,459:City|327,459:Thunder|426,459:Caruso,|459,459:Alex|587,459:Out|667,459:Injury/Illness|722,459:-|727,459:Left|745,459:Ankle;|772,459:Soreness|426,437:Gilgeous-|467,437:Alexander,|513,437:Shai|587,437:Questionable|667,437:Injury/Illness|722,437:-|727,437:Right|750,437:Ankle;|778,437:Sprain|426,386:Holmgren,|472,386:Chet|587,386:Out|667,393:Injury/Illness|722,393:-|727,393:Right|750,393:Knee;|775,393:Injury|667,379:Recovery|426,350:Mitchell,|464,350:Ajay|587,350:Probable|667,357:Injury/Illness|722,357:-|727,357:Left|745,357:Knee;|667,343:Contusion|265,321:Houston|302,321:Rockets|400,321:NOT"
P2 = "289,533:Injury|356,533:Report:|399,50:Page|426,505:Traore,|458,505:Nolan|587,505:Doubtful|667,505:Injury/Illness|722,505:-|727,505:Right|750,505:Hamstring;|795,505:Strain|24,482:12/28/2026|201,482:NYK@ORL|265,482:New|286,482:York|307,482:Knicks|426,482:Diawara,|464,482:Mohamed|587,482:Out|667,482:G|676,482:League|707,482:-|712,482:Two-Way|426,460:McBride,|466,460:Miles|587,460:Questionable|667,460:Injury/Illness|722,460:-|727,460:Illness;|758,460:Illness"
b = io.BytesIO(); c = canvas.Canvas(b, pagesize=(841.95, 595.35))
for page in (P1, P2):
    c.setFont("Helvetica", 9)
    for it in page.split("|"):
        xy, t = it.split(":", 1); x, y = map(int, xy.split(",")); c.drawString(x, y, t)
    c.showPage()
c.save(); pdf = b.getvalue(); asked = []
class R:
    def __init__(s, ok): s.status_code, s.content = (200, pdf) if ok else (403, b"no")
def get(u, timeout=0): asked.append(u); return R(len(asked) == 3)
pull.requests.get = get; pull.time.sleep = lambda s: None; pull.DATA = tempfile.mkdtemp(); pull.eastern_now = lambda: datetime(2026, 12, 27, 17, 40)
log = [{"date": f"2026-12-{d:02d}", "min": 34} for d in (20, 18, 16, 14, 12, 10, 8, 6, 4)]
mates = {f"m{i}": {"team": "OKC", "log": [{"date": f"2026-12-{d:02d}", "min": 20} for d in (26, 24, 22, 20, 18, 16, 14, 12, 10, 8)]} for i in range(6)}
json.dump({"players": {"shaigilgeousalexander": {"team": "OKC", "log": log}, **mates}}, open(os.path.join(pull.DATA, "logs.json"), "w"))
assert pull.build_injury_report()
j = json.load(open(os.path.join(pull.DATA, "injury_report.json"), encoding="utf-8")); r = {x["k"]: x for x in j["rows"]}
assert asked[0].endswith("2026-12-27_05_30PM.pdf") and asked[2].endswith("_05_00PM.pdf"), asked
assert j["report"] == "2026-12-27 05:00 PM ET", j["report"]
print(json.dumps(j["rows"], indent=0))
assert set(r) == {"alexcaruso", "shaigilgeousalexander", "chetholmgren", "ajaymitchell", "nolantraore", "milesmcbride"}, "two-way players are skipped"
assert r["chetholmgren"]["why"] == "Right Knee; Injury Recovery" and r["ajaymitchell"]["why"] == "Left Knee; Contusion", "wrapped reasons"
assert r["nolantraore"]["d"] == "2026-12-27" and r["milesmcbride"]["d"] == "2026-12-28" and r["milesmcbride"]["t"] == "NYK"
assert r["chetholmgren"]["p"] == 0 and r["ajaymitchell"]["p"] == .97 and r["milesmcbride"]["p"] == .55
assert .65 < r["shaigilgeousalexander"]["p"] < .8, "missed 3 games, big minutes: more likely than not"
assert pull.play_chance("Questionable", "- Left Shoulder; Soreness", "x", "ORL", log, ["2026-12-20"], "2026-12-27") < .45, "played last game, bad shoulder"
print("injury report ok")
