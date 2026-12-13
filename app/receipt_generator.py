from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

NAVY = "#0F172A"
KLEIN = "#002FA7"
DEEP = "#1E3A8A"
MIST = "#F8FAFC"
SILVER = "#E2E8F0"
ICE = "#E0F2FE"
SLATE = "#334155"
WHITE = "#FFFFFF"
LOGO = Path(__file__).resolve().parent.parent / "ParFlow Logo.png"


class Receipt:
    def __init__(self, title, subtitle, width, height, font_path=""):
        self.width = width
        self.image = Image.new("RGB", (width, height), MIST)
        self.draw = ImageDraw.Draw(self.image)
        self.fonts = {}
        self.font_path = font_path
        self.draw.rectangle((0, 0, width, 144), fill=WHITE)
        self.draw.rectangle((0, 140, width, 145), fill=KLEIN)
        with Image.open(LOGO) as logo:
            badge = logo.convert("RGB").resize((98, 98), Image.Resampling.LANCZOS)
            self.image.paste(badge, (24, 22))
        self.text(133, 38, title, size=39, max_width=width - 170)
        self.text(134, 93, subtitle, color=SLATE, max_width=width - 170)

    def text(self, x, y, value, *, size=22, color=NAVY, max_width=None, anchor="lm"):
        if size not in self.fonts:
            self.fonts[size] = ImageFont.truetype(self.font_path, size) if self.font_path else ImageFont.load_default(size)
        font = self.fonts[size]
        value = str(value)
        if max_width and font.getlength(value) > max_width:
            while value and font.getlength(value + "…") > max_width:
                value = value[:-1]
            value += "…"
        self.draw.text((x, y), value, fill=color, font=font, anchor=anchor)

    def band(self, y, height, *, fill=WHITE):
        self.draw.rectangle((24, y, self.width - 25, y + height - 1), fill=fill)
        self.draw.line((24, y + height, self.width - 25, y + height), fill=SILVER)

    def save(self, name):
        output = BytesIO()
        self.image.save(output, format="PNG", optimize=True)
        output.seek(0)
        output.name = name
        return output


def subtitle(result):
    return "  ·  ".join(filter(None, (result["title"], result["date"], result["course"])))


def scorecard_png(result, font_path=""):
    width, row_h = 1510, 43
    card = result["scorecard"]
    teams = {code: [row for row in card if row.get("team") == code] for code in ("A", "B", "NONE")}
    has_teams = bool(teams["A"] and teams["B"])
    sections = {code: rows for code, rows in teams.items() if rows} if has_teams else {"NONE": card}
    extra_rows = 1 + len(sections) if has_teams else 0
    image = Receipt("Official stroke scorecard", subtitle(result), width,
                    277 + row_h * (len(card) + extra_rows), font_path)
    start = 164
    left = 349
    image.band(start, row_h, fill=DEEP)
    for x, label, anchor in [(42, "Player", "lm"), (306, "Team" if has_teams else "Flight", "mm"), (1375, "Gross", "mm"), (1455, "± Par", "mm")]:
        image.text(x, start + 22, label, color=WHITE, size=19, anchor=anchor)
    for number in range(18):
        image.text(left + number * 54 + 27, start + 22, number + 1, color=WHITE, size=19, anchor="mm")
    start += row_h
    image.band(start, row_h, fill=SILVER)
    image.text(42, start + 22, "Par")
    for i, par in enumerate(result["pars"]):
        image.text(left + i * 54 + 27, start + 22, par, anchor="mm")
    image.text(1375, start + 22, sum(result["pars"]), anchor="mm")
    start += row_h
    bests = {code: list(map(min, zip(*(row["strokes"] for row in teams[code]), strict=True)))
             for code in ("A", "B")} if has_teams else {}
    if has_teams:
        image.band(start, row_h, fill=WHITE)
        image.text(42, start + 22, "Best ball", color=DEEP, size=19)
        for i, (best_a, best_b) in enumerate(zip(bests["A"], bests["B"], strict=True)):
            code, fill, ink = (("A", DEEP, WHITE) if best_a < best_b else
                               ("B", SLATE, WHITE) if best_b < best_a else ("=", MIST, NAVY))
            x = left + i * 54
            image.draw.rounded_rectangle((x + 7, start + 7, x + 47, start + 37), radius=6, fill=fill)
            image.text(x + 27, start + 22, code, color=ink, anchor="mm", size=19)
        start += row_h

    for code, members in sections.items():
        if has_teams:
            background = DEEP if code == "A" else SILVER if code == "B" else MIST
            image.band(start, row_h, fill=background)
            heading = f"Team {code} · Best strokes highlighted" if code in bests else "Unassigned"
            image.text(42, start + 22, heading, color=WHITE if code == "A" else NAVY, size=19)
            start += row_h
        for position, row in enumerate(members, 1):
            y = start
            image.band(y, row_h, fill=WHITE if position % 2 else MIST)
            image.text(42, y + 22, row["name"] if has_teams else f"{position}. {row['name']}", max_width=227)
            image.text(306, y + 22, ("—" if code == "NONE" else code) if has_teams else row["flight"], anchor="mm")
            for i, (strokes, par) in enumerate(zip(row["strokes"], result["pars"], strict=True)):
                x = left + i * 54
                best = code in bests and strokes == bests[code][i]
                color = KLEIN if strokes < par else SLATE
                if best or strokes != par:
                    if best:
                        fill, color = (KLEIN, WHITE) if code == "A" else (SLATE, WHITE)
                    else:
                        fill = ICE if strokes < par else SILVER
                    image.draw.rounded_rectangle((x + 7, y + 7, x + 47, y + 37), radius=6, fill=fill)
                image.text(x + 27, y + 22, strokes, color=color, anchor="mm", size=20)
            image.text(1375, y + 22, row["gross"], anchor="mm")
            image.text(1455, y + 22, "E" if not row["relative"] else f"{row['relative']:+d}", anchor="mm")
            start += row_h
    return image.save("parflow-scorecard.png")


def signed(amount):
    amount = int(amount)
    return f"{amount:+,}" if amount else "0"


def settlement_png(result, font_path=""):
    width, row_h = 1480, 42
    players, transfers = result["players"], result["transfers"]
    image = Receipt("Master net settlement", subtitle(result), width,
                    360 + row_h * (len(players) + max(1, len(transfers))), font_path)
    names = {row["player_id"]: row["name"] for row in players}
    duplicates = {name for name in names.values() if list(names.values()).count(name) > 1}
    names = {player: f"{name} (#{player})" if name in duplicates else name for player, name in names.items()}
    start = 165
    columns = [(640, "Prop Net", "prop_net"), (885, "Team Net", "team_net"),
               (1130, "PvP Net", "pvp_net"), (1430, "Total Net", "total_net")]
    image.band(start, row_h, fill=DEEP)
    image.text(42, start + 22, "Player · MMK", color=WHITE)
    for x, label, _ in columns:
        image.text(x, start + 22, label, color=WHITE, anchor="rm")
    for offset, row in enumerate(players, 1):
        y = start + offset * row_h
        image.band(y, row_h, fill=WHITE if offset % 2 else MIST)
        image.text(42, y + 21, names[row["player_id"]], max_width=325)
        for x, _, key in columns:
            image.text(x, y + 21, signed(row[key]), color=KLEIN if int(row[key]) > 0 else NAVY,
                       size=20, anchor="rm")
    start += (len(players) + 1) * row_h + 26
    image.text(42, start + 20, "Who pays whom", color=DEEP, size=29)
    start += 50
    image.band(start, row_h, fill=DEEP)
    for x, label in [(42, "From"), (540, "To"), (1075, "Amount · MMK")]:
        image.text(x, start + 22, label, color=WHITE)
    if not transfers:
        image.text(42, start + row_h + 23, "No payments are due.")
    for offset, row in enumerate(transfers, 1):
        y = start + offset * row_h
        image.band(y, row_h, fill=WHITE if offset % 2 else MIST)
        image.text(42, y + 21, names[row["from_player"]], max_width=460)
        image.text(540, y + 21, names[row["to_player"]], max_width=465)
        image.text(1075, y + 21, f"{int(row['amount_mmk']):,}", color=KLEIN)
    return image.save("parflow-settlement.png")
