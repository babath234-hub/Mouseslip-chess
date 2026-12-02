# Third-party notices

## chess-review

Mouseslip Chess adapts the review-label thresholds and win-chance evaluation approach from
[chess-review](https://github.com/imrajyavardhan12/chess-review).

The upstream project is licensed under **GNU General Public License v3.0 or later (GPL-3.0-or-later)**.
The upstream repository's GPL licence text is included in this repository's `LICENSE` file.
Mouseslip-specific game rules and review handling have been adapted for this project.

Stockfish and Stockfish.js retain their own upstream copyright and licence notices. See the
upstream chess-review README and bundled engine distribution for those notices.

## Opening reference data

The opening-position reference in `static/openings-review.json` is derived from the Lichess opening database, which is dedicated to the public domain under CC0-1.0. It is used for opening-name recognition and Book labels. Position matching ignores castling and en-passant fields because Mouseslip replay records do not currently retain those rights.
