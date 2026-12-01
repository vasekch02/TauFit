"""Vloží původní ruční revizi do TESS Studia. Revize si ponechá svou databázi."""
from pathlib import Path
import re
import sys

import revize_pm_kompaktni as review


def main():
    if len(sys.argv) < 4 or not re.fullmatch(r"http://127\.0\.0\.1:[1-9]\d{0,4}", sys.argv[1]):
        raise ValueError("Chybí místní adresa aplikace.")
    parent, mode, target_file, *args = sys.argv[1:]
    if mode not in {"manual", "auto"}:
        raise ValueError("Neznámý režim revize.")

    targets = None if target_file == "-" else {
        "TIC_" + line for line in Path(target_file).read_text(encoding="ascii").splitlines() if line}
    if targets:
        catalog = review.Review.catalog
        page = review.HTML
        def visible(self):
            data = catalog(self)
            data["items"] = [row for row in data["items"] if row["tic"] in targets]
            if not any(r["id"] == data["last"] for r in data["items"]):
                data["last"] = ""
            return data
        review.Review.catalog = visible
        review.HTML = page.replace(
            '<p id="msg" role="status"',
            '<p class="quiet">Zobrazeny jsou jen zvolené TIC. Export CSV obsahuje celou uloženou revizi.</p><p id="msg" role="status"')

    class EmbeddedHandler(review.Handler):
        def send_header(self, keyword, value):
            if keyword.lower() == "content-security-policy":
                value = value.replace("frame-ancestors 'none'", "frame-ancestors " + parent)
            super().send_header(keyword, value)

    review.Handler = EmbeddedHandler
    if mode == "auto":
        import trideni_pm_kompaktni as triage
        triage.STUDIO_TARGETS = targets
        return triage.main(args)
    return review.main(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError) as exc:
        sys.exit("Chyba revize: " + str(exc))
