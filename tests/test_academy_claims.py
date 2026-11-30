"""Keep Academy game-library claims honest until verified replays exist."""
from pathlib import Path

html = Path("templates/index.html").read_text(encoding="utf-8")
academy_start = html.index('id="academyScreen"')
academy_end = html.index("</section>", academy_start)
academy = html[academy_start:academy_end]

assert "Verified Mouseslip games" in academy
assert "independently reviewed" in academy
assert "featured Game of the Day" not in academy
assert "games with the most or fewest mouseslips" not in academy

print("Academy does not claim to feature unverified or nonexistent notable games.")
